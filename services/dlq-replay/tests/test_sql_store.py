"""Parity + durability tests for ``SQLAlchemyDlqStore``.

Runs the store against a SQLite database whose schema was created by
this service's Alembic migration, mirroring
``northbound-webhooks/tests/test_sql_store.py``. Skipped when the
``[sql]`` extra isn't installed.
"""

from __future__ import annotations

import importlib.util
import tempfile
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from conftest import make_request, make_result  # type: ignore[import-not-found]

from dlq_replay import DLQEntry, DLQStatus, make_entry_id

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("sqlalchemy") is None
    or importlib.util.find_spec("aiosqlite") is None
    or importlib.util.find_spec("alembic") is None,
    reason="dlq-replay[sql] extra not installed",
)


def _entry(*, run_id: str = "run-1", attempt: int = 3) -> DLQEntry:
    req = make_request(run_id=run_id, attempt=attempt)
    res = make_result(req)
    return DLQEntry(
        id=make_entry_id(req),
        tenant=req.tenant,
        connector=req.connector,
        capability=req.capability,
        request=req,
        result=res,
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
    from dlq_replay.db.session import build_engine, build_sessionmaker
    from dlq_replay.db.store import SQLAlchemyDlqStore

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / f"dlq-{uuid.uuid4().hex}.db"
        url = f"sqlite+aiosqlite:///{db_path}"
        _upgrade_head(url)

        engine = build_engine(url)
        sm = build_sessionmaker(engine)
        try:
            yield SQLAlchemyDlqStore(sm)
        finally:
            await engine.dispose()


class TestSQLDlqStore:
    @pytest.mark.asyncio
    async def test_put_and_get(self, sql_store: Any) -> None:
        entry = _entry()
        await sql_store.put(entry)
        got = await sql_store.get(entry.id)
        assert got is not None
        assert got.id == entry.id
        assert got.status is DLQStatus.PENDING
        assert got.request.attempt == 3
        assert await sql_store.size() == 1

    @pytest.mark.asyncio
    async def test_put_duplicate_id_refreshes_payload(self, sql_store: Any) -> None:
        entry = _entry(attempt=3)
        await sql_store.put(entry)
        # Same id, higher attempt count — must refresh, not duplicate.
        dup = _entry(attempt=7)
        await sql_store.put(dup)
        assert await sql_store.size() == 1
        got = await sql_store.get(entry.id)
        assert got is not None
        assert got.request.attempt == 7

    @pytest.mark.asyncio
    async def test_list_filters(self, sql_store: Any) -> None:
        await sql_store.put(_entry())
        assert len(await sql_store.list(status=DLQStatus.PENDING)) == 1
        assert await sql_store.list(status=DLQStatus.REPLAYED) == []
        assert len(await sql_store.list(tenant="acme")) == 1
        assert await sql_store.list(tenant="other") == []
        assert len(await sql_store.list(connector="salesforce-orders")) == 1
        assert await sql_store.list(connector="postgres-cdc") == []

    @pytest.mark.asyncio
    async def test_list_respects_limit(self, sql_store: Any) -> None:
        for i in range(5):
            await sql_store.put(_entry(run_id=f"run-{i}"))
        assert len(await sql_store.list(limit=3)) == 3
        assert await sql_store.list(limit=0) == []

    @pytest.mark.asyncio
    async def test_update_persists_lifecycle(self, sql_store: Any) -> None:
        entry = _entry()
        await sql_store.put(entry)
        # Simulate a replay mutation (what app.py does).
        entry.status = DLQStatus.REPLAYED
        entry.replay_count += 1
        entry.replay_run_id = "run-replay-1"
        entry.replayed_at = datetime.now(UTC)
        await sql_store.update(entry)

        got = await sql_store.get(entry.id)
        assert got is not None
        assert got.status is DLQStatus.REPLAYED
        assert got.replay_count == 1
        assert got.replay_run_id == "run-replay-1"
        assert got.replayed_at is not None
        # Filter now finds it under REPLAYED, not PENDING.
        assert await sql_store.list(status=DLQStatus.PENDING) == []
        assert len(await sql_store.list(status=DLQStatus.REPLAYED)) == 1


class TestDurability:
    @pytest.mark.asyncio
    async def test_replayed_entry_survives_reopen(self) -> None:
        """B.M3 acceptance: replay an entry, "restart", it stays replayed.

        Dispose the engine (simulating a restart), rebuild against the
        same DB file, and confirm the entry is still present with
        ``status=replayed`` and ``replayed_at`` set.
        """

        from dlq_replay.db.session import build_engine, build_sessionmaker
        from dlq_replay.db.store import SQLAlchemyDlqStore

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / f"dlq-{uuid.uuid4().hex}.db"
            url = f"sqlite+aiosqlite:///{db_path}"
            _upgrade_head(url)

            entry = _entry()

            engine = build_engine(url)
            store = SQLAlchemyDlqStore(build_sessionmaker(engine))
            await store.put(entry)
            entry.status = DLQStatus.REPLAYED
            entry.replay_count = 1
            entry.replay_run_id = "run-replay-9"
            entry.replayed_at = datetime.now(UTC)
            await store.update(entry)
            await engine.dispose()

            # Fresh engine == fresh process, same file.
            engine2 = build_engine(url)
            store2 = SQLAlchemyDlqStore(build_sessionmaker(engine2))
            try:
                got = await store2.get(entry.id)
                assert got is not None
                assert got.status is DLQStatus.REPLAYED
                assert got.replayed_at is not None
                assert got.replay_run_id == "run-replay-9"
                # Still listed (not evicted).
                assert len(await store2.list(limit=100)) == 1
            finally:
                await engine2.dispose()
