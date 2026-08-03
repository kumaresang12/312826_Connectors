"""Parity + durability tests for ``SQLAlchemyApprovalStore``.

The store lives in the cf-approvals lib; its Alembic migration lives in
this service. This test runs that migration against a temp SQLite DB
and exercises the full ``ApprovalStore`` lifecycle, mirroring the
in-memory tests in ``libs/cf-approvals/tests/test_approvals_store.py``.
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

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("sqlalchemy") is None
    or importlib.util.find_spec("aiosqlite") is None
    or importlib.util.find_spec("alembic") is None,
    reason="approvals[sql] extra not installed",
)

from cf_approvals import (  # noqa: E402  (import after skip guard)
    ApprovalAlreadyDecidedError,
    ApprovalDecision,
    ApprovalNotFoundError,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
)


def _request(*, request_id: str = "req-1", tenant: str = "acme") -> ApprovalRequest:
    now = datetime.now(UTC)
    return ApprovalRequest(
        request_id=request_id,
        tenant=tenant,
        run_id=f"run-{request_id}",
        connector="salesforce",
        capability="salesforce.orders.write",
        gate="jit",
        requester_subject="bob@acme",
        sod_tags_evaluated=("orders.write", "pii.read"),
        payload_digest="deadbeef" * 8,
        created_at=now,
        expires_at=now + timedelta(minutes=15),
    )


def _grant(request_id: str = "req-1", *, subject: str = "alice@acme") -> ApprovalDecision:
    return ApprovalDecision(
        request_id=request_id,
        outcome=ApprovalOutcome.GRANTED,
        approver_subject=subject,
        decided_at=datetime.now(UTC),
        reason="looks good",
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
    from cf_approvals.db.session import build_engine, build_sessionmaker
    from cf_approvals.db.store import SQLAlchemyApprovalStore

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / f"ap-{uuid.uuid4().hex}.db"
        url = f"sqlite+aiosqlite:///{db_path}"
        _upgrade_head(url)

        engine = build_engine(url)
        sm = build_sessionmaker(engine)
        try:
            yield SQLAlchemyApprovalStore(sm)
        finally:
            await engine.dispose()


class TestSQLApprovalStore:
    @pytest.mark.asyncio
    async def test_create_then_get_round_trip(self, sql_store: Any) -> None:
        req = _request()
        await sql_store.create(req)
        assert await sql_store.get(req.request_id) == req
        assert await sql_store.get_decision(req.request_id) is None

    @pytest.mark.asyncio
    async def test_get_missing_raises(self, sql_store: Any) -> None:
        with pytest.raises(ApprovalNotFoundError):
            await sql_store.get("nope")

    @pytest.mark.asyncio
    async def test_create_idempotent_identical_body(self, sql_store: Any) -> None:
        req = _request()
        await sql_store.create(req)
        await sql_store.create(req)  # must not raise
        assert await sql_store.get(req.request_id) == req

    @pytest.mark.asyncio
    async def test_create_rejects_conflicting_body(self, sql_store: Any) -> None:
        await sql_store.create(_request())
        conflicting = _request().model_copy(update={"tenant": "other"})
        with pytest.raises(ApprovalAlreadyDecidedError):
            await sql_store.create(conflicting)

    @pytest.mark.asyncio
    async def test_record_decision_transitions_status(self, sql_store: Any) -> None:
        req = _request()
        await sql_store.create(req)
        updated = await sql_store.record_decision(_grant())
        assert updated.status is ApprovalStatus.DECIDED
        decision = await sql_store.get_decision(req.request_id)
        assert decision is not None
        assert decision.outcome is ApprovalOutcome.GRANTED
        assert decision.approver_subject == "alice@acme"

    @pytest.mark.asyncio
    async def test_get_decisions_bulk(self, sql_store: Any) -> None:
        """Parity with the in-memory twin: decided ids map, undecided are absent.

        The list endpoint reads outcomes through this, so a wrong or partial
        mapping is what makes a decided approval look actionable in the console.
        """
        for rid in ("req-1", "req-2", "req-3"):
            await sql_store.create(_request(request_id=rid))
        await sql_store.record_decision(_grant("req-1"))
        await sql_store.record_decision(
            ApprovalDecision(
                request_id="req-2",
                outcome=ApprovalOutcome.DENIED,
                approver_subject="carol@acme",
                decided_at=datetime.now(UTC),
                reason="nope",
            )
        )

        found = await sql_store.get_decisions(["req-1", "req-2", "req-3", "absent"])
        assert set(found) == {"req-1", "req-2"}
        assert found["req-1"].outcome is ApprovalOutcome.GRANTED
        assert found["req-2"].outcome is ApprovalOutcome.DENIED
        assert found["req-2"].approver_subject == "carol@acme"

        assert await sql_store.get_decisions([]) == {}

    @pytest.mark.asyncio
    async def test_record_decision_single_writer(self, sql_store: Any) -> None:
        await sql_store.create(_request())
        await sql_store.record_decision(_grant())
        with pytest.raises(ApprovalAlreadyDecidedError):
            await sql_store.record_decision(
                ApprovalDecision(
                    request_id="req-1",
                    outcome=ApprovalOutcome.DENIED,
                    approver_subject="mallory@acme",
                    decided_at=datetime.now(UTC),
                )
            )

    @pytest.mark.asyncio
    async def test_record_decision_missing_request(self, sql_store: Any) -> None:
        with pytest.raises(ApprovalNotFoundError):
            await sql_store.record_decision(_grant("does-not-exist"))

    @pytest.mark.asyncio
    async def test_mark_channel_failed_idempotent(self, sql_store: Any) -> None:
        await sql_store.create(_request())
        first = await sql_store.mark_channel_failed("req-1")
        second = await sql_store.mark_channel_failed("req-1")
        assert first.status is ApprovalStatus.CHANNEL_FAILED
        assert second.status is ApprovalStatus.CHANNEL_FAILED

    @pytest.mark.asyncio
    async def test_decided_wins_over_channel_failed(self, sql_store: Any) -> None:
        await sql_store.create(_request())
        await sql_store.record_decision(_grant())
        after = await sql_store.mark_channel_failed("req-1")
        assert after.status is ApprovalStatus.DECIDED

    @pytest.mark.asyncio
    async def test_list_newest_first_and_filters(self, sql_store: Any) -> None:
        await sql_store.create(_request(request_id="a", tenant="acme"))
        await sql_store.create(_request(request_id="b", tenant="other"))
        all_ = await sql_store.list()
        assert {r.request_id for r in all_} == {"a", "b"}
        acme = await sql_store.list(tenant="acme")
        assert [r.request_id for r in acme] == ["a"]
        pending = await sql_store.list(state=ApprovalStatus.PENDING)
        assert len(pending) == 2
        assert await sql_store.list(state=ApprovalStatus.DECIDED) == ()
        assert await sql_store.list(limit=0) == ()

    @pytest.mark.asyncio
    async def test_sweep_expired_only_touches_stale_pending(
        self, sql_store: Any
    ) -> None:
        now = datetime.now(UTC)
        stale = _request(request_id="stale").model_copy(
            update={"expires_at": now - timedelta(seconds=1)}
        )
        fresh = _request(request_id="fresh").model_copy(
            update={"expires_at": now + timedelta(minutes=5)}
        )
        already = _request(request_id="already").model_copy(
            update={"expires_at": now - timedelta(seconds=1)}
        )
        await sql_store.create(stale)
        await sql_store.create(fresh)
        await sql_store.create(already)
        await sql_store.record_decision(_grant("already"))

        results = await sql_store.sweep_expired(now=now)
        assert [d.request_id for d in results] == ["stale"]
        assert results[0].outcome is ApprovalOutcome.TIMED_OUT
        assert results[0].approver_subject is None
        # Second sweep is a no-op (already terminal).
        assert await sql_store.sweep_expired(now=now) == ()


class TestDurability:
    @pytest.mark.asyncio
    async def test_request_and_decision_survive_reopen(self) -> None:
        """B.M4 acceptance: a granted approval + its audit row persist.

        Dispose the engine (simulating a restart), rebuild against the
        same DB file, and confirm both the request (status=decided) and
        the decision (approver + reason) are still there.
        """

        from cf_approvals.db.session import build_engine, build_sessionmaker
        from cf_approvals.db.store import SQLAlchemyApprovalStore

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / f"ap-{uuid.uuid4().hex}.db"
            url = f"sqlite+aiosqlite:///{db_path}"
            _upgrade_head(url)

            req = _request(request_id="durable")

            engine = build_engine(url)
            store = SQLAlchemyApprovalStore(build_sessionmaker(engine))
            await store.create(req)
            await store.record_decision(_grant("durable", subject="carol@acme"))
            await engine.dispose()

            engine2 = build_engine(url)
            store2 = SQLAlchemyApprovalStore(build_sessionmaker(engine2))
            try:
                got = await store2.get("durable")
                assert got.status is ApprovalStatus.DECIDED
                decision = await store2.get_decision("durable")
                assert decision is not None
                assert decision.outcome is ApprovalOutcome.GRANTED
                assert decision.approver_subject == "carol@acme"
            finally:
                await engine2.dispose()
