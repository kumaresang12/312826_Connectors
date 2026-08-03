"""Parity + durability tests for ``SQLAlchemyRetryStore``.

Runs the store against a SQLite database whose schema was created by this
service's Alembic migration (mirrors ``dlq-replay/tests/test_sql_store.py``).
Skipped when the ``[sql]`` extra isn't installed.
"""

from __future__ import annotations

import importlib.util
import tempfile
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from conftest import make_request  # type: ignore[import-not-found]
from retry_orchestrator.store import STATUS_DISPATCHED, STATUS_RETRY_PENDING

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("sqlalchemy") is None
    or importlib.util.find_spec("aiosqlite") is None
    or importlib.util.find_spec("alembic") is None,
    reason="retry-orchestrator[sql] extra not installed",
)


def _upgrade_head(url: str) -> None:
    from alembic import command
    from alembic.config import Config

    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")


@pytest_asyncio.fixture
async def sql_store() -> AsyncIterator[Any]:
    from retry_orchestrator.db.session import build_engine, build_sessionmaker
    from retry_orchestrator.db.store import SQLAlchemyRetryStore

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / f"retry-{uuid.uuid4().hex}.db"
        url = f"sqlite+aiosqlite:///{db_path}"
        _upgrade_head(url)

        engine = build_engine(url)
        sm = build_sessionmaker(engine)
        try:
            yield SQLAlchemyRetryStore(sm)
        finally:
            await engine.dispose()


class TestSQLRetryStore:
    @pytest.mark.asyncio
    async def test_remember_and_get(self, sql_store: Any) -> None:
        req = make_request(attempt=1)
        await sql_store.remember(req)
        got = await sql_store.get(req.run_id)
        assert got is not None
        assert got.run_id == req.run_id
        assert got.status == STATUS_DISPATCHED
        assert got.attempt == 1
        assert got.request.secret_refs == req.secret_refs
        assert await sql_store.size() == 1

    @pytest.mark.asyncio
    async def test_remember_duplicate_refreshes_not_duplicates(self, sql_store: Any) -> None:
        await sql_store.remember(make_request(attempt=1))
        await sql_store.remember(make_request(attempt=2))
        assert await sql_store.size() == 1
        got = await sql_store.get("run-1")
        assert got is not None
        assert got.attempt == 2

    @pytest.mark.asyncio
    async def test_schedule_retry_and_claim_due(self, sql_store: Any) -> None:
        req = make_request(attempt=1)
        await sql_store.remember(req)
        next_req = req.model_copy(update={"attempt": 2})
        due_at = datetime.now(UTC) - timedelta(seconds=1)
        await sql_store.schedule_retry(
            req.run_id,
            request=next_req,
            attempt=2,
            next_attempt_at=due_at,
            error_type="RateLimitedError",
            error_message="429",
        )
        row = await sql_store.get(req.run_id)
        assert row is not None
        assert row.status == STATUS_RETRY_PENDING
        assert row.attempt == 2

        claimed = await sql_store.claim_due(datetime.now(UTC), limit=10)
        assert len(claimed) == 1
        assert claimed[0].request.attempt == 2
        # Claimed rows flip to dispatched, so a second claim is empty.
        assert await sql_store.claim_due(datetime.now(UTC), limit=10) == []

    @pytest.mark.asyncio
    async def test_claim_due_ignores_future_retries(self, sql_store: Any) -> None:
        req = make_request()
        await sql_store.remember(req)
        future = datetime.now(UTC) + timedelta(hours=1)
        await sql_store.schedule_retry(
            req.run_id,
            request=req,
            attempt=2,
            next_attempt_at=future,
            error_type=None,
            error_message=None,
        )
        assert await sql_store.claim_due(datetime.now(UTC), limit=10) == []

    @pytest.mark.asyncio
    async def test_forget_deletes(self, sql_store: Any) -> None:
        req = make_request()
        await sql_store.remember(req)
        await sql_store.forget(req.run_id)
        assert await sql_store.get(req.run_id) is None
        assert await sql_store.size() == 0

    @pytest.mark.asyncio
    async def test_sweep_orphans(self, sql_store: Any) -> None:
        req = make_request()
        await sql_store.remember(req)
        # Nothing older than one hour ago yet.
        cutoff = datetime.now(UTC) - timedelta(hours=1)
        assert await sql_store.sweep_orphans(cutoff) == 0
        # Everything older than "now + 1s" counts.
        cutoff2 = datetime.now(UTC) + timedelta(seconds=1)
        assert await sql_store.sweep_orphans(cutoff2) == 1
        assert await sql_store.size() == 0


class TestDurability:
    @pytest.mark.asyncio
    async def test_pending_retry_survives_reopen(self) -> None:
        """A-P2 acceptance: a scheduled retry survives a restart.

        Schedule a retry, dispose the engine (simulate a restart), rebuild
        against the same DB file, and confirm the pending retry is still
        claimable — the whole point of the durable side-store over an
        in-memory ``asyncio.sleep``.
        """
        from retry_orchestrator.db.session import build_engine, build_sessionmaker
        from retry_orchestrator.db.store import SQLAlchemyRetryStore

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / f"retry-{uuid.uuid4().hex}.db"
            url = f"sqlite+aiosqlite:///{db_path}"
            _upgrade_head(url)

            req = make_request(attempt=1)
            due_at = datetime.now(UTC) - timedelta(seconds=1)

            engine = build_engine(url)
            store = SQLAlchemyRetryStore(build_sessionmaker(engine))
            await store.remember(req)
            await store.schedule_retry(
                req.run_id,
                request=req.model_copy(update={"attempt": 2}),
                attempt=2,
                next_attempt_at=due_at,
                error_type="RateLimitedError",
                error_message="429",
            )
            await engine.dispose()

            # Fresh engine == fresh process, same file.
            engine2 = build_engine(url)
            store2 = SQLAlchemyRetryStore(build_sessionmaker(engine2))
            try:
                claimed = await store2.claim_due(datetime.now(UTC), limit=10)
                assert len(claimed) == 1
                assert claimed[0].request.attempt == 2
            finally:
                await engine2.dispose()
