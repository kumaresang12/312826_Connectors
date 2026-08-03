"""Unit tests for :mod:`cf_approvals.store` and the model contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cf_approvals import (
    ApprovalAlreadyDecidedError,
    ApprovalDecision,
    ApprovalNotFoundError,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
    InMemoryApprovalStore,
)


def _sample_request(*, request_id: str = "req-1") -> ApprovalRequest:
    now = datetime.now(UTC)
    return ApprovalRequest(
        request_id=request_id,
        tenant="acme",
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


class TestModelContracts:
    def test_frozen_extras_forbidden(self) -> None:
        req = _sample_request()
        with pytest.raises(Exception):  # ValidationError or dataclass-frozen
            req.tenant = "other"  # type: ignore[misc]

    def test_extra_field_rejected(self) -> None:
        with pytest.raises(Exception):
            ApprovalRequest.model_validate(
                {**_sample_request().model_dump(mode="json"), "smuggle": True}
            )

    def test_timed_out_decision_allows_no_approver(self) -> None:
        # ``approver_subject`` is optional exactly to encode "no human".
        dec = ApprovalDecision(
            request_id="req-x",
            outcome=ApprovalOutcome.TIMED_OUT,
            approver_subject=None,
            decided_at=datetime.now(UTC),
        )
        assert dec.approver_subject is None


class TestInMemoryStoreLifecycle:
    async def test_create_then_get_round_trip(self) -> None:
        store = InMemoryApprovalStore()
        req = _sample_request()
        await store.create(req)
        assert await store.get(req.request_id) == req
        assert await store.get_decision(req.request_id) is None

    async def test_get_missing_raises(self) -> None:
        store = InMemoryApprovalStore()
        with pytest.raises(ApprovalNotFoundError):
            await store.get("nope")

    async def test_create_is_idempotent_on_identical_body(self) -> None:
        store = InMemoryApprovalStore()
        req = _sample_request()
        await store.create(req)
        await store.create(req)  # must not raise
        assert await store.get(req.request_id) == req

    async def test_create_rejects_conflicting_body(self) -> None:
        store = InMemoryApprovalStore()
        await store.create(_sample_request())
        conflicting = _sample_request().model_copy(update={"tenant": "other"})
        with pytest.raises(ApprovalAlreadyDecidedError):
            await store.create(conflicting)

    async def test_record_decision_transitions_status(self) -> None:
        store = InMemoryApprovalStore()
        req = _sample_request()
        await store.create(req)
        updated = await store.record_decision(_grant())
        assert updated.status is ApprovalStatus.DECIDED
        decision = await store.get_decision(req.request_id)
        assert decision is not None
        assert decision.outcome is ApprovalOutcome.GRANTED

    async def test_record_decision_is_single_writer(self) -> None:
        store = InMemoryApprovalStore()
        await store.create(_sample_request())
        await store.record_decision(_grant())
        with pytest.raises(ApprovalAlreadyDecidedError):
            await store.record_decision(
                ApprovalDecision(
                    request_id="req-1",
                    outcome=ApprovalOutcome.DENIED,
                    approver_subject="mallory@acme",
                    decided_at=datetime.now(UTC),
                )
            )

    async def test_record_decision_missing_request(self) -> None:
        store = InMemoryApprovalStore()
        with pytest.raises(ApprovalNotFoundError):
            await store.record_decision(_grant("does-not-exist"))


class TestChannelFailureAndSweep:
    async def test_mark_channel_failed_is_idempotent(self) -> None:
        store = InMemoryApprovalStore()
        await store.create(_sample_request())
        first = await store.mark_channel_failed("req-1")
        second = await store.mark_channel_failed("req-1")
        assert first.status is ApprovalStatus.CHANNEL_FAILED
        assert second.status is ApprovalStatus.CHANNEL_FAILED

    async def test_decided_wins_over_channel_failed(self) -> None:
        store = InMemoryApprovalStore()
        await store.create(_sample_request())
        await store.record_decision(_grant())
        after = await store.mark_channel_failed("req-1")
        assert after.status is ApprovalStatus.DECIDED

    async def test_sweep_expired_only_touches_stale_pending(self) -> None:
        store = InMemoryApprovalStore()
        now = datetime.now(UTC)
        stale = _sample_request(request_id="stale").model_copy(
            update={"expires_at": now - timedelta(seconds=1)}
        )
        fresh = _sample_request(request_id="fresh").model_copy(
            update={"expires_at": now + timedelta(minutes=5)}
        )
        already = _sample_request(request_id="already").model_copy(
            update={"expires_at": now - timedelta(seconds=1)}
        )
        await store.create(stale)
        await store.create(fresh)
        await store.create(already)
        await store.record_decision(_grant("already"))

        results = await store.sweep_expired(now=now)

        # Only ``stale`` should be swept -- ``fresh`` isn't due,
        # ``already`` was decided in-band.
        assert [d.request_id for d in results] == ["stale"]
        assert results[0].outcome is ApprovalOutcome.TIMED_OUT
        assert results[0].approver_subject is None

        # Second sweep is a no-op (already terminal).
        assert await store.sweep_expired(now=now) == ()
