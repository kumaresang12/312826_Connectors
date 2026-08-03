"""Integration tests for the approvals FastAPI service.

Uses the entirely in-memory default stack (``InMemoryApprovalStore``,
``InMemoryBus``, ``StdoutApprovalChannel``) plus a recording bus
subscriber to assert that grant/deny publish the correct envelopes.

All tests are async because :class:`InMemoryBus` uses ``asyncio.Queue``
objects that are pinned to the loop that created them; running the
HTTP client and the subscriber on the same loop (via ``ASGITransport``)
is required for the queue to be shared.
"""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from approvals import ApprovalPublisher, Settings, create_app
from cf_approvals import (
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalTokenSigner,
    ApprovalTokenVerifier,
    DeliveryReceipt,
    InMemoryApprovalStore,
    StdoutApprovalChannel,
)
from cf_bus import Bus, EventEnvelope, InMemoryBus
from httpx import ASGITransport, AsyncClient

TEST_KEY = b"a" * 32
TEST_KEY_HEX = TEST_KEY.hex()


@dataclass
class RecordingChannel:
    """Fake channel that records every request it sees.

    ``name`` is a field (not a class attr) so tests can build several
    instances with distinct names inside one chain.
    """

    name: str = "recording"
    should_deliver: bool = True
    calls: list[ApprovalRequest] = field(default_factory=list)

    async def deliver(self, request: ApprovalRequest) -> DeliveryReceipt:
        self.calls.append(request)
        return DeliveryReceipt(channel=self.name, delivered=self.should_deliver)


@dataclass
class Fixture:
    client: AsyncClient
    bus: Bus
    store: InMemoryApprovalStore
    signer: ApprovalTokenSigner


async def _collect_one(bus: Bus, subject: str, *, timeout: float = 2.0) -> EventEnvelope:
    """Return the first envelope observed on ``subject``.

    Fails the test on timeout so a missing publish surfaces obviously.
    """
    it = bus.subscribe(subject).__aiter__()
    return await asyncio.wait_for(it.__anext__(), timeout=timeout)


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


async def _make_fixture(
    channels: tuple | None = None,
    store: InMemoryApprovalStore | None = None,
) -> AsyncIterator[Fixture]:
    """Build an app with fully-DI'd collaborators and yield an AsyncClient.

    ``store`` is injectable so a test can pass an instrumented subclass; the
    default is a fresh in-memory store per fixture.
    """
    settings = Settings(
        signing_active_kid="k1",
        signing_keys_hex={"k1": TEST_KEY_HEX},
    )
    store = store if store is not None else InMemoryApprovalStore()
    bus = InMemoryBus()
    signer = ApprovalTokenSigner(keys={"k1": TEST_KEY}, active_key_id="k1")
    publisher = ApprovalPublisher(bus=bus, subject_prefix=settings.bus_subject_prefix)
    channel_chain = (
        channels
        if channels is not None
        else (StdoutApprovalChannel(stream=io.StringIO()),)
    )
    app = create_app(
        settings=settings,
        store=store,
        channels=channel_chain,
        bus=bus,
        signer=signer,
        publisher=publisher,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield Fixture(client=client, bus=bus, store=store, signer=signer)


class CountingStore(InMemoryApprovalStore):
    """In-memory store that records how the read path fetched decisions.

    A plain instance can't be monkeypatched (``__slots__``), so instrumenting
    the behaviour means subclassing it.
    """

    def __init__(self) -> None:
        super().__init__()
        self.single_reads = 0
        self.bulk_reads = 0

    async def get_decision(self, request_id: str):
        self.single_reads += 1
        return await super().get_decision(request_id)

    async def get_decisions(self, request_ids):
        self.bulk_reads += 1
        return await super().get_decisions(request_ids)


async def _seed_expired(
    store: InMemoryApprovalStore, *, request_id: str = "expired-1"
) -> str:
    """Persist a pending request whose deadline has already passed."""

    now = datetime.now(UTC)
    await store.create(
        ApprovalRequest(
            request_id=request_id,
            tenant="acme",
            run_id="run-expired",
            connector="salesforce",
            capability="salesforce.orders.write",
            gate="human",
            requester_subject="bob@acme",
            sod_tags_evaluated=(),
            payload_digest=_digest("{}"),
            created_at=now - timedelta(minutes=20),
            expires_at=now - timedelta(minutes=5),
        )
    )
    return request_id


def _create_body(**overrides) -> dict:
    body = {
        "tenant": "acme",
        "run_id": "run-1",
        "connector": "salesforce",
        "capability": "salesforce.orders.write",
        "gate": "jit",
        "requester_subject": "bob@acme",
        "sod_tags_evaluated": ["orders.write", "pii.read"],
        "payload_digest": _digest('{"order":42}'),
        "context": {"note": "manual test"},
    }
    body.update(overrides)
    return body


# ---------------------------------------------------------------------------
# Health + surface
# ---------------------------------------------------------------------------


class TestHealth:
    async def test_health_reports_store_and_channel_names(self) -> None:
        async for fx in _make_fixture(channels=(RecordingChannel(),)):
            resp = await fx.client.get("/v1/approvals/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["store"] == "InMemoryApprovalStore"
            assert body["channels"] == ["recording"]

    async def test_openapi_exposes_all_routes(self) -> None:
        async for fx in _make_fixture():
            schema = (await fx.client.get("/openapi.json")).json()
            paths = set(schema["paths"])
            assert "/v1/approvals" in paths
            assert "/v1/approvals/{request_id}" in paths
            assert "/v1/approvals/{request_id}/decision" in paths
            assert "/v1/approvals/_sweep" in paths


# ---------------------------------------------------------------------------
# Create + channel chain
# ---------------------------------------------------------------------------


class TestCreateApproval:
    async def test_create_dispatches_to_first_channel_then_stops(self) -> None:
        first = RecordingChannel(name="first")
        second = RecordingChannel(name="second")
        async for fx in _make_fixture(channels=(first, second)):
            resp = await fx.client.post("/v1/approvals", json=_create_body())
            assert resp.status_code == 201
            payload = resp.json()
            assert payload["delivered_channels"] == ["first"]
            assert payload["failed_channels"] == []
            assert payload["status"] == "pending"
            assert len(first.calls) == 1
            assert len(second.calls) == 0

    async def test_create_falls_through_to_second_channel_on_failure(self) -> None:
        first = RecordingChannel(name="primary", should_deliver=False)
        second = RecordingChannel(name="backup", should_deliver=True)
        async for fx in _make_fixture(channels=(first, second)):
            resp = await fx.client.post("/v1/approvals", json=_create_body())
            assert resp.status_code == 201
            payload = resp.json()
            assert payload["failed_channels"] == ["primary"]
            assert payload["delivered_channels"] == ["backup"]
            assert payload["status"] == "pending"
            assert len(first.calls) == 1
            assert len(second.calls) == 1

    async def test_create_marks_channel_failed_when_no_channel_delivers(self) -> None:
        first = RecordingChannel(name="primary", should_deliver=False)
        second = RecordingChannel(name="backup", should_deliver=False)
        async for fx in _make_fixture(channels=(first, second)):
            resp = await fx.client.post("/v1/approvals", json=_create_body())
            assert resp.status_code == 201
            payload = resp.json()
            assert payload["failed_channels"] == ["primary", "backup"]
            assert payload["delivered_channels"] == []
            assert payload["status"] == "channel_failed"

    async def test_create_rejects_bad_gate(self) -> None:
        async for fx in _make_fixture():
            resp = await fx.client.post("/v1/approvals", json=_create_body(gate="auto"))
            assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Decision -> bus events + signed token
# ---------------------------------------------------------------------------


class TestDecisionGrant:
    async def test_grant_publishes_signed_token_and_records_decision(self) -> None:
        verifier = ApprovalTokenVerifier(keys={"k1": TEST_KEY})
        async for fx in _make_fixture():
            resp = await fx.client.post("/v1/approvals", json=_create_body())
            assert resp.status_code == 201
            request_id = resp.json()["request_id"]

            # Start the subscriber BEFORE we post the decision so we
            # do not race the publisher.
            consumer = asyncio.create_task(
                _collect_one(fx.bus, "cf.approvals.granted")
            )
            # Give the subscriber a chance to attach.
            await asyncio.sleep(0)

            resp = await fx.client.post(
                f"/v1/approvals/{request_id}/decision",
                json={
                    "outcome": "granted",
                    "approver_subject": "alice@acme",
                    "reason": "looks fine",
                },
            )
            assert resp.status_code == 201
            assert resp.json()["outcome"] == "granted"

            envelope = await consumer

            assert envelope.subject == "cf.approvals.granted"
            assert envelope.msg_id == f"cf.approvals.granted.{request_id}"
            payload = json.loads(envelope.payload.decode("utf-8"))
            assert payload["request_id"] == request_id
            assert payload["approver_subject"] == "alice@acme"
            assert payload["run_id"] == "run-1"

            token = verifier.verify(payload["token"])
            assert token.request_id == request_id
            assert token.approver_subject == "alice@acme"
            assert token.payload_digest == _digest('{"order":42}')

    async def test_grant_then_decision_readback_returns_the_decision(self) -> None:
        async for fx in _make_fixture():
            resp = await fx.client.post("/v1/approvals", json=_create_body())
            request_id = resp.json()["request_id"]
            await fx.client.post(
                f"/v1/approvals/{request_id}/decision",
                json={"outcome": "granted", "approver_subject": "alice@acme"},
            )
            resp = await fx.client.get(f"/v1/approvals/{request_id}/decision")
            assert resp.status_code == 200
            assert resp.json()["outcome"] == "granted"

    async def test_double_grant_is_conflict(self) -> None:
        async for fx in _make_fixture():
            resp = await fx.client.post("/v1/approvals", json=_create_body())
            request_id = resp.json()["request_id"]
            first = await fx.client.post(
                f"/v1/approvals/{request_id}/decision",
                json={"outcome": "granted", "approver_subject": "alice@acme"},
            )
            second = await fx.client.post(
                f"/v1/approvals/{request_id}/decision",
                json={"outcome": "denied", "approver_subject": "mallory@acme"},
            )
            assert first.status_code == 201
            assert second.status_code == 409


class TestDecisionDeny:
    async def test_deny_publishes_no_token(self) -> None:
        async for fx in _make_fixture():
            resp = await fx.client.post("/v1/approvals", json=_create_body())
            request_id = resp.json()["request_id"]

            consumer = asyncio.create_task(
                _collect_one(fx.bus, "cf.approvals.denied")
            )
            await asyncio.sleep(0)

            resp = await fx.client.post(
                f"/v1/approvals/{request_id}/decision",
                json={
                    "outcome": "denied",
                    "approver_subject": "alice@acme",
                    "reason": "not now",
                },
            )
            assert resp.status_code == 201

            envelope = await consumer
            payload = json.loads(envelope.payload.decode("utf-8"))
            assert "token" not in payload
            assert payload["reason"] == "not now"
            assert payload["approver_subject"] == "alice@acme"

    async def test_timed_out_outcome_rejected_on_http(self) -> None:
        async for fx in _make_fixture():
            resp = await fx.client.post("/v1/approvals", json=_create_body())
            request_id = resp.json()["request_id"]
            resp = await fx.client.post(
                f"/v1/approvals/{request_id}/decision",
                json={"outcome": "timed_out", "approver_subject": "alice@acme"},
            )
            assert resp.status_code == 400

    async def test_decision_on_unknown_id_is_404(self) -> None:
        async for fx in _make_fixture():
            resp = await fx.client.post(
                "/v1/approvals/does-not-exist/decision",
                json={"outcome": "granted", "approver_subject": "alice@acme"},
            )
            assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Sweep
# ---------------------------------------------------------------------------


class TestSweep:
    async def test_sweep_expires_pending_rows_and_publishes_denied(self) -> None:
        async for fx in _make_fixture():
            # Seed a stale row directly on the store so we don't have
            # to wait real wall-clock time.
            past = datetime.now(UTC) - timedelta(seconds=5)
            stale = ApprovalRequest(
                request_id="req-stale",
                tenant="acme",
                run_id="run-stale",
                connector="salesforce",
                capability="salesforce.orders.write",
                gate="jit",
                requester_subject="bob@acme",
                sod_tags_evaluated=(),
                payload_digest=_digest("x"),
                created_at=past - timedelta(minutes=30),
                expires_at=past,
            )
            await fx.store.create(stale)

            consumer = asyncio.create_task(
                _collect_one(fx.bus, "cf.approvals.denied")
            )
            await asyncio.sleep(0)

            resp = await fx.client.post("/v1/approvals/_sweep")
            assert resp.status_code == 200
            assert resp.json() == {"swept": 1}

            envelope = await consumer
            payload = json.loads(envelope.payload.decode("utf-8"))
            assert payload["request_id"] == "req-stale"
            assert payload["reason"] == "expired"
            assert payload["approver_subject"] is None



# ---------------------------------------------------------------------------
# Phase B \u2014 GET /v1/approvals list endpoint
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_approvals_filters_by_state_and_tenant() -> None:
    """The console lists pending / decided approvals through this route."""
    async for fx in _make_fixture():
        # Seed two pending approvals across two tenants, plus one that
        # will be flipped to DECIDED so the state filter has something
        # to hide.
        await fx.client.post("/v1/approvals", json=_create_body(run_id="r-1"))
        await fx.client.post(
            "/v1/approvals", json=_create_body(tenant="globex", run_id="r-2")
        )
        decided = (
            await fx.client.post("/v1/approvals", json=_create_body(run_id="r-3"))
        ).json()
        await fx.client.post(
            f"/v1/approvals/{decided['request_id']}/decision",
            json={
                "outcome": ApprovalOutcome.GRANTED.value,
                "approver_subject": "sec-lead@acme",
                "reason": "ok",
            },
        )

        # No filter \u2014 all three visible, newest first.
        resp = await fx.client.get("/v1/approvals")
        assert resp.status_code == 200
        assert len(resp.json()) == 3

        # State=pending \u2014 the decided one is filtered out.
        resp = await fx.client.get("/v1/approvals", params={"state": "pending"})
        assert resp.status_code == 200
        rows = resp.json()
        assert len(rows) == 2
        assert all(r["status"] == "pending" for r in rows)

        # Tenant filter narrows to globex only.
        resp = await fx.client.get("/v1/approvals", params={"tenant": "globex"})
        assert resp.status_code == 200
        rows = resp.json()
        assert len(rows) == 1
        assert rows[0]["tenant"] == "globex"

        # Limit is honoured.
        resp = await fx.client.get("/v1/approvals", params={"limit": 1})
        assert resp.status_code == 200
        assert len(resp.json()) == 1


# ---------------------------------------------------------------------------
# Read-side `state`: what actually happened to a request
#
# The regression these lock down: the list used to report only the lifecycle
# `status`, so every settled request read as the bare value "decided" — a grant
# indistinguishable from a deny. The console, which knows the outcome
# vocabulary, treated the unfamiliar value as pending and offered an Approve
# button that this service then refused with 409 "already decided". Hence
# `state`: one flattened field where "pending" is the only actionable value.
# ---------------------------------------------------------------------------


class TestEffectiveState:
    async def test_pending_request_is_actionable(self) -> None:
        async for fx in _make_fixture():
            created = (
                await fx.client.post("/v1/approvals", json=_create_body())
            ).json()
            assert created["state"] == "pending"
            assert created["outcome"] is None

            rows = (await fx.client.get("/v1/approvals")).json()
            assert [r["state"] for r in rows] == ["pending"]

    @pytest.mark.parametrize(
        ("outcome", "approver"),
        [("granted", "sec-lead@acme"), ("denied", "sec-lead@acme")],
    )
    async def test_decided_request_reports_its_outcome_not_pending(
        self, outcome: str, approver: str
    ) -> None:
        """A decided row must never read back as pending, on any route."""
        async for fx in _make_fixture():
            created = (
                await fx.client.post("/v1/approvals", json=_create_body())
            ).json()
            rid = created["request_id"]
            await fx.client.post(
                f"/v1/approvals/{rid}/decision",
                json={
                    "outcome": outcome,
                    "approver_subject": approver,
                    "reason": "because",
                },
            )

            for row in (
                (await fx.client.get(f"/v1/approvals/{rid}")).json(),
                (await fx.client.get("/v1/approvals")).json()[0],
            ):
                # The lifecycle value is unchanged and still says only
                # "settled"; `state` is what carries the verdict.
                assert row["status"] == "decided"
                assert row["state"] == outcome
                assert row["outcome"] == outcome
                assert row["approver_subject"] == approver
                assert row["decision_reason"] == "because"
                assert row["decided_at"] is not None

    async def test_decided_state_matches_what_the_writer_will_accept(self) -> None:
        """`state != "pending"` iff a decision would be refused.

        This is the invariant the console relies on to decide whether to offer
        Approve/Reject, so it is asserted against the write side rather than
        trusted.
        """
        async for fx in _make_fixture():
            created = (
                await fx.client.post("/v1/approvals", json=_create_body())
            ).json()
            rid = created["request_id"]
            decide = {"outcome": "granted", "approver_subject": "sec@acme"}

            # State says pending -> the writer accepts.
            assert created["state"] == "pending"
            first = await fx.client.post(f"/v1/approvals/{rid}/decision", json=decide)
            assert first.status_code == 201, first.text

            # State no longer says pending -> the writer refuses, with the
            # very error that prompted this fix.
            row = (await fx.client.get(f"/v1/approvals/{rid}")).json()
            assert row["state"] == "granted"
            second = await fx.client.post(f"/v1/approvals/{rid}/decision", json=decide)
            assert second.status_code == 409
            assert "already decided" in second.json()["detail"]

    async def test_channel_failed_is_its_own_state_not_pending(self) -> None:
        """An undeliverable request is terminal; the runtime treats it as a deny."""
        dead = RecordingChannel(name="dead", should_deliver=False)
        async for fx in _make_fixture(channels=(dead,)):
            created = (
                await fx.client.post("/v1/approvals", json=_create_body())
            ).json()
            assert created["status"] == "channel_failed"
            assert created["state"] == "channel_failed"
            assert created["outcome"] is None

            rows = (await fx.client.get("/v1/approvals")).json()
            assert rows[0]["state"] == "channel_failed"

    async def test_swept_timeout_reports_timed_out(self) -> None:
        async for fx in _make_fixture():
            # Seeded straight into the store: the create endpoint floors
            # ttl_seconds at 30, so an already-expired request cannot be made
            # over HTTP without sleeping.
            rid = await _seed_expired(fx.store)

            swept = await fx.client.post("/v1/approvals/_sweep")
            assert swept.status_code == 200, swept.text
            assert swept.json()["swept"] == 1

            row = (await fx.client.get(f"/v1/approvals/{rid}")).json()
            assert row["state"] == "timed_out"
            assert row["outcome"] == "timed_out"
            # Nobody decided it, so there is no approver to name.
            assert row["approver_subject"] is None

    async def test_elapsed_deadline_alone_does_not_change_state(self) -> None:
        """An unswept, expired request stays `pending` — because it still is.

        The write side keys off `status`, so it would accept a verdict here.
        Reporting `timed_out` would make the read side contradict the writer;
        callers that want to flag staleness compare `expires_at` themselves.
        """
        async for fx in _make_fixture():
            rid = await _seed_expired(fx.store)

            row = (await fx.client.get(f"/v1/approvals/{rid}")).json()
            assert row["state"] == "pending"
            accepted = await fx.client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "sec@acme"},
            )
            assert accepted.status_code == 201, (
                "the writer accepts a late decision, so the reader must not "
                "pretend the request timed out"
            )

    async def test_list_joins_decisions_in_one_read(self) -> None:
        """The join must not become a per-row lookup as the queue grows."""
        store = CountingStore()
        async for fx in _make_fixture(store=store):
            ids = []
            for i in range(5):
                created = (
                    await fx.client.post(
                        "/v1/approvals", json=_create_body(run_id=f"r-{i}")
                    )
                ).json()
                ids.append(created["request_id"])
            for rid in ids:
                await fx.client.post(
                    f"/v1/approvals/{rid}/decision",
                    json={"outcome": "denied", "approver_subject": "sec@acme"},
                )

            store.single_reads = 0
            rows = (await fx.client.get("/v1/approvals")).json()
            assert [r["state"] for r in rows] == ["denied"] * 5
            assert store.single_reads == 0, (
                "the list should use the store's bulk get_decisions, not one "
                f"get_decision per row (saw {store.single_reads})"
            )
            assert store.bulk_reads == 1