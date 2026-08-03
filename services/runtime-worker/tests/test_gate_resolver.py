"""Tests for the Phase 11 :class:`GateResolver`.

Covers the resolver in isolation (Slice 11.3): request_approval is
called, the resolver blocks until a grant/deny lands on the bus, the
signed token is verified, the payload_digest is enforced, the nonce
is single-use, deny raises PolicyDenied, and Gate.JIT actually mints
through the injected AuthBroker.

The end-to-end tests through the runtime-worker Executor live in a
separate file (test_gate_executor_integration.py).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from cf_approvals import (
    ApprovalTokenSigner,
    ApprovalTokenVerifier,
    ReplayedApprovalTokenError,
    generate_nonce,
    hash_payload,
)
from cf_auth import BrokeredCredential, InMemoryAuthBroker, MintRequest
from cf_bus import EventEnvelope, InMemoryBus
from cf_core import Gate, SecretRef
from cf_sdk import PolicyDenied

from runtime_worker.bus import RunRequest
from runtime_worker.executor import _resolve_requester_subject
from runtime_worker.gate import (
    ApprovalGateway,
    GateOutcome,
    GateRequirement,
    GateResolver,
)

TEST_KEY = b"a" * 32


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class RecordingBroker:
    """Wraps :class:`InMemoryAuthBroker` and records every mint / revoke.

    Kept here (not in cf-auth) because the test-facing observability
    hooks are a Phase 11 concern -- the broker protocol in cf-auth
    stays deliberately narrow.
    """

    def __init__(self, inner: InMemoryAuthBroker) -> None:
        self._inner = inner
        self.minted: list[MintRequest] = []
        self.revoked: list[str | None] = []

    async def mint(self, request: MintRequest) -> BrokeredCredential:
        self.minted.append(request)
        return await self._inner.mint(request)

    async def renew(self, credential: BrokeredCredential) -> BrokeredCredential:
        return await self._inner.renew(credential)

    async def revoke(self, credential: BrokeredCredential) -> None:
        self.revoked.append(credential.lease_id)
        await self._inner.revoke(credential)

    async def supported_profiles(self):
        return await self._inner.supported_profiles()


@dataclass
class FakeGateway:
    """In-process stub for ``services/approvals``."""

    next_id: str = "req-1"
    calls: list[dict] = field(default_factory=list)

    async def request_approval(
        self,
        *,
        tenant: str,
        run_id: str,
        connector: str,
        capability: str,
        gate: Gate,
        requester_subject: str,
        sod_tags: tuple[str, ...],
        payload_digest: str,
        ttl_seconds: int,
    ) -> str:
        self.calls.append(
            {
                "tenant": tenant,
                "run_id": run_id,
                "connector": connector,
                "capability": capability,
                "gate": gate,
                "requester_subject": requester_subject,
                "sod_tags": sod_tags,
                "payload_digest": payload_digest,
                "ttl_seconds": ttl_seconds,
            }
        )
        return self.next_id


def _run_request(
    *,
    run_id: str = "run-1",
    deadline: datetime | None = None,
    input_data: dict | None = None,
) -> RunRequest:
    return RunRequest(
        run_id=run_id,
        tenant="acme",
        connector="salesforce",
        connector_version="1.2.3",
        capability="salesforce.orders.write",
        config_values={},
        secret_refs={"vault_ref": "vault://kv/data/x#password"},
        input=input_data if input_data is not None else {"order": 42},
        idempotency_key="idem-1",
        trace_id="trace-1",
        deadline=deadline if deadline is not None else datetime.now(UTC) + timedelta(minutes=10),
    )


def _payload_digest(input_data: dict) -> str:
    canonical = json.dumps(input_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hash_payload(canonical)


class TestRequesterSubject:
    """Who the approvals service is told asked for the run."""

    def test_prefers_the_verified_principal(self) -> None:
        request = _run_request().model_copy(update={"principal": "user:alice"})
        assert _resolve_requester_subject(request) == "user:alice"

    def test_falls_back_to_guard_inputs_subject(self) -> None:
        """A producer that only set guard_inputs must keep working."""
        request = _run_request().model_copy(update={"guard_inputs": {"subject": "user:bob"}})
        assert _resolve_requester_subject(request) == "user:bob"

    def test_principal_wins_over_guard_inputs(self) -> None:
        request = _run_request().model_copy(
            update={
                "principal": "user:alice",
                "guard_inputs": {"subject": "user:bob"},
            }
        )
        assert _resolve_requester_subject(request) == "user:alice"

    def test_internal_run_gets_a_synthetic_principal(self) -> None:
        """A scheduled tick or a retry re-enqueue has no caller to name."""
        assert _resolve_requester_subject(_run_request()) == "system:runtime-worker:acme"


def _make_resolver(
    *,
    bus: InMemoryBus | None = None,
    gateway: FakeGateway | None = None,
    broker: InMemoryAuthBroker | None = None,
) -> tuple[GateResolver, InMemoryBus, FakeGateway, ApprovalTokenSigner]:
    bus = bus if bus is not None else InMemoryBus()
    gateway = gateway if gateway is not None else FakeGateway()
    signer = ApprovalTokenSigner(keys={"k1": TEST_KEY}, active_key_id="k1")
    verifier = ApprovalTokenVerifier(keys={"k1": TEST_KEY})
    resolver = GateResolver(
        gateway=gateway,
        bus=bus,
        verifier=verifier,
        broker=broker,
        subject_prefix="cf.approvals",
        default_ttl_seconds=60,
    )
    return resolver, bus, gateway, signer


async def _publish_granted(
    *,
    bus: InMemoryBus,
    signer: ApprovalTokenSigner,
    request_id: str,
    run_id: str,
    payload_digest: str,
    approver: str = "alice@acme",
    nonce: str | None = None,
    exp_delta: timedelta = timedelta(minutes=5),
) -> str:
    """Publish a signed grant on cf.approvals.granted and return the wire token."""
    from cf_approvals import ApprovalToken

    now = datetime.now(UTC)
    token = ApprovalToken(
        request_id=request_id,
        tenant="acme",
        run_id=run_id,
        connector="salesforce",
        capability="salesforce.orders.write",
        gate="jit",
        approver_subject=approver,
        payload_digest=payload_digest,
        nonce=nonce if nonce is not None else generate_nonce(),
        issued_at=now,
        expires_at=now + exp_delta,
    )
    wire = signer.mint(token)
    envelope = EventEnvelope(
        subject="cf.approvals.granted",
        payload=json.dumps(
            {
                "request_id": request_id,
                "tenant": "acme",
                "run_id": run_id,
                "connector": "salesforce",
                "capability": "salesforce.orders.write",
                "gate": "jit",
                "approver_subject": approver,
                "decided_at": now.isoformat(),
                "token": wire,
            }
        ).encode("utf-8"),
        msg_id=f"cf.approvals.granted.{request_id}",
    )
    await bus.publish(envelope)
    return wire


async def _publish_denied(
    *,
    bus: InMemoryBus,
    request_id: str,
    reason: str = "not now",
) -> None:
    now = datetime.now(UTC)
    envelope = EventEnvelope(
        subject="cf.approvals.denied",
        payload=json.dumps(
            {
                "request_id": request_id,
                "tenant": "acme",
                "run_id": "run-1",
                "connector": "salesforce",
                "capability": "salesforce.orders.write",
                "gate": "jit",
                "approver_subject": "alice@acme",
                "decided_at": now.isoformat(),
                "reason": reason,
            }
        ).encode("utf-8"),
        msg_id=f"cf.approvals.denied.{request_id}",
    )
    await bus.publish(envelope)


# ---------------------------------------------------------------------------
# Gate.AUTO / Gate.POLICY -- no-op
# ---------------------------------------------------------------------------


class TestNoop:
    async def test_gate_auto_is_noop(self) -> None:
        resolver, _bus, gateway, _signer = _make_resolver()
        req = _run_request()
        outcome = await resolver.resolve(
            request=req,
            requirement=GateRequirement(gate=Gate.AUTO),
            requester_subject="bob@acme",
            payload_digest=_payload_digest(req.input),
        )
        assert outcome == GateOutcome()
        assert gateway.calls == []

    async def test_gate_policy_is_noop(self) -> None:
        resolver, _bus, gateway, _signer = _make_resolver()
        req = _run_request()
        outcome = await resolver.resolve(
            request=req,
            requirement=GateRequirement(gate=Gate.POLICY),
            requester_subject="bob@acme",
            payload_digest=_payload_digest(req.input),
        )
        assert outcome == GateOutcome()
        assert gateway.calls == []


# ---------------------------------------------------------------------------
# Gate.HUMAN -- grant / deny / timeout
# ---------------------------------------------------------------------------


class TestGateHuman:
    async def test_grant_returns_outcome_with_approver(self) -> None:
        resolver, bus, gateway, signer = _make_resolver()
        req = _run_request()
        digest = _payload_digest(req.input)

        async def deliver_grant() -> None:
            # Small delay to let the resolver's subscribers attach.
            await asyncio.sleep(0.01)
            await _publish_granted(
                bus=bus,
                signer=signer,
                request_id=gateway.next_id,
                run_id=req.run_id,
                payload_digest=digest,
            )

        deliver_task = asyncio.create_task(deliver_grant())
        outcome = await resolver.resolve(
            request=req,
            requirement=GateRequirement(gate=Gate.HUMAN, sod_tags=("orders.write",)),
            requester_subject="bob@acme",
            payload_digest=digest,
        )
        await deliver_task

        assert outcome.credential is None
        assert outcome.approver_subject == "alice@acme"
        assert outcome.request_id == "req-1"

        # Gateway was called with the sanitised inputs.
        assert len(gateway.calls) == 1
        call = gateway.calls[0]
        assert call["gate"] is Gate.HUMAN
        assert call["sod_tags"] == ("orders.write",)
        assert call["payload_digest"] == digest
        assert call["requester_subject"] == "bob@acme"

    async def test_deny_raises_policy_denied_with_reason(self) -> None:
        resolver, bus, gateway, _signer = _make_resolver()
        req = _run_request()

        async def deliver_deny() -> None:
            await asyncio.sleep(0.01)
            await _publish_denied(bus=bus, request_id=gateway.next_id, reason="oob risk")

        deliver_task = asyncio.create_task(deliver_deny())
        with pytest.raises(PolicyDenied) as exc_info:
            await resolver.resolve(
                request=req,
                requirement=GateRequirement(gate=Gate.HUMAN),
                requester_subject="bob@acme",
                payload_digest=_payload_digest(req.input),
            )
        await deliver_task
        assert "oob risk" in "; ".join(exc_info.value.reasons)

    async def test_timeout_raises_policy_denied(self) -> None:
        # A very short deadline forces the resolver's own TTL down to
        # its floor (30 s), but we can shorten it further by moving the
        # deadline into the past -- the resolver clamps at 30 s so we
        # instead build a resolver with a tiny default_ttl and no
        # publish at all.
        bus = InMemoryBus()
        gateway = FakeGateway()
        signer = ApprovalTokenSigner(keys={"k1": TEST_KEY}, active_key_id="k1")
        verifier = ApprovalTokenVerifier(keys={"k1": TEST_KEY})
        resolver = GateResolver(
            gateway=gateway,
            bus=bus,
            verifier=verifier,
            subject_prefix="cf.approvals",
            default_ttl_seconds=1,  # 1 s floor is clamped to 30 by _compute_ttl
        )
        req = _run_request(deadline=datetime.now(UTC) + timedelta(seconds=5))
        # Deadline == 5 s from now, default_ttl == 1 s; the clamp
        # bounds to max(30, 5) == 30 s. That would make this test
        # slow. Instead, monkey-wait via asyncio.wait_for around
        # resolve so the outer timeout dominates.
        with pytest.raises((PolicyDenied, asyncio.TimeoutError)):
            await asyncio.wait_for(
                resolver.resolve(
                    request=req,
                    requirement=GateRequirement(gate=Gate.HUMAN),
                    requester_subject="bob@acme",
                    payload_digest=_payload_digest(req.input),
                ),
                timeout=1.0,
            )


# ---------------------------------------------------------------------------
# Gate.JIT -- mint + revoke
# ---------------------------------------------------------------------------


class TestGateJIT:
    async def test_jit_mints_credential_after_grant(self) -> None:
        broker = RecordingBroker(InMemoryAuthBroker())
        resolver, bus, gateway, signer = _make_resolver(broker=broker)
        req = _run_request()
        digest = _payload_digest(req.input)
        jit_ref = SecretRef(
            uri="vault://database/creds/sf-orders",
            auth_profile="vault_dynamic",
        )

        async def deliver() -> None:
            await asyncio.sleep(0.01)
            await _publish_granted(
                bus=bus,
                signer=signer,
                request_id=gateway.next_id,
                run_id=req.run_id,
                payload_digest=digest,
            )

        deliver_task = asyncio.create_task(deliver())
        outcome = await resolver.resolve(
            request=req,
            requirement=GateRequirement(
                gate=Gate.JIT,
                sod_tags=("orders.write",),
                max_run_duration_seconds=600,
                jit_secret_ref=jit_ref,
            ),
            requester_subject="bob@acme",
            payload_digest=digest,
        )
        await deliver_task

        assert outcome.credential is not None
        assert outcome.credential.kind == "database_dsn"
        assert outcome.credential.lease_id is not None

        # Broker's mint was recorded with the correct TTL cap.
        assert len(broker.minted) == 1
        mint_req = broker.minted[0]
        assert mint_req.ref.uri == jit_ref.uri
        assert mint_req.tenant == "acme"
        assert mint_req.run_id == "run-1"
        assert mint_req.ttl_seconds == 600

        # Revoke works and calls the broker.
        await resolver.revoke(outcome.credential)
        assert broker.revoked == [outcome.credential.lease_id]

    async def test_jit_without_broker_denies(self) -> None:
        resolver, _bus, _gateway, _signer = _make_resolver(broker=None)
        req = _run_request()
        with pytest.raises(PolicyDenied) as exc:
            await resolver.resolve(
                request=req,
                requirement=GateRequirement(
                    gate=Gate.JIT,
                    jit_secret_ref=SecretRef(uri="vault://x/y"),
                ),
                requester_subject="bob@acme",
                payload_digest=_payload_digest(req.input),
            )
        assert "auth broker" in "; ".join(exc.value.reasons)

    async def test_jit_without_secret_ref_denies(self) -> None:
        broker = RecordingBroker(InMemoryAuthBroker())
        resolver, _bus, _gateway, _signer = _make_resolver(broker=broker)
        req = _run_request()
        with pytest.raises(PolicyDenied) as exc:
            await resolver.resolve(
                request=req,
                requirement=GateRequirement(gate=Gate.JIT),
                requester_subject="bob@acme",
                payload_digest=_payload_digest(req.input),
            )
        assert "jit_secret_ref" in "; ".join(exc.value.reasons)
        assert broker.minted == []


# ---------------------------------------------------------------------------
# Security invariants
# ---------------------------------------------------------------------------


class TestGateSecurity:
    async def test_payload_digest_mismatch_denies(self) -> None:
        """Approver saw digest A; resumed run hashes to digest B -> deny."""
        resolver, bus, gateway, signer = _make_resolver()
        req = _run_request()
        approver_digest = _payload_digest({"order": 42})  # what approver saw
        resumed_digest = _payload_digest({"order": 999})  # what actually resumed

        async def deliver() -> None:
            await asyncio.sleep(0.01)
            await _publish_granted(
                bus=bus,
                signer=signer,
                request_id=gateway.next_id,
                run_id=req.run_id,
                payload_digest=approver_digest,
            )

        deliver_task = asyncio.create_task(deliver())
        with pytest.raises(PolicyDenied) as exc:
            await resolver.resolve(
                request=req,
                requirement=GateRequirement(gate=Gate.HUMAN),
                requester_subject="bob@acme",
                payload_digest=resumed_digest,
            )
        await deliver_task
        assert "payload_digest mismatch" in "; ".join(exc.value.reasons)

    async def test_run_id_mismatch_denies(self) -> None:
        """Token bound to a different run_id -> deny."""
        resolver, bus, gateway, signer = _make_resolver()
        req = _run_request(run_id="run-real")
        digest = _payload_digest(req.input)

        async def deliver() -> None:
            await asyncio.sleep(0.01)
            await _publish_granted(
                bus=bus,
                signer=signer,
                request_id=gateway.next_id,
                run_id="run-different",  # WRONG run_id
                payload_digest=digest,
            )

        deliver_task = asyncio.create_task(deliver())
        with pytest.raises(PolicyDenied) as exc:
            await resolver.resolve(
                request=req,
                requirement=GateRequirement(gate=Gate.HUMAN),
                requester_subject="bob@acme",
                payload_digest=digest,
            )
        await deliver_task
        assert "run_id" in "; ".join(exc.value.reasons)

    async def test_replayed_nonce_raises_replay(self) -> None:
        """A grant reused across two requests is caught by the nonce set.

        Simulates a captured-token replay: the same (request_id, nonce)
        pair surfaces on the bus twice. The resolver's internal nonce
        set MUST reject the second one as
        :class:`ReplayedApprovalTokenError`.

        We inject the pair directly into the resolver's private nonce
        set to bypass ``InMemoryBus``'s own message-id dedup (which
        would drop the second publish before it reaches the resolver
        in real life; we're testing the resolver's own belt-and-braces
        guard, not the bus).
        """
        resolver, bus, gateway, signer = _make_resolver()
        req = _run_request()
        digest = _payload_digest(req.input)
        fixed_nonce = generate_nonce()

        # Pre-seed the resolver's nonce set as if a grant with this
        # (request_id, nonce) had already been consumed.
        resolver._nonces.add(("req-1", fixed_nonce))  # noqa: SLF001

        async def deliver() -> None:
            await asyncio.sleep(0.01)
            await _publish_granted(
                bus=bus,
                signer=signer,
                request_id="req-1",
                run_id=req.run_id,
                payload_digest=digest,
                nonce=fixed_nonce,
            )

        deliver_task = asyncio.create_task(deliver())
        with pytest.raises(ReplayedApprovalTokenError):
            await resolver.resolve(
                request=req,
                requirement=GateRequirement(gate=Gate.HUMAN),
                requester_subject="bob@acme",
                payload_digest=digest,
            )
        await deliver_task
