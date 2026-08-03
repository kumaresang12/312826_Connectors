"""Human approval for pipeline writes — Pipeline plane, P4.

The gate is two-phase because the fan-out cannot block for a human (it runs
inside a Kafka consumer and inside an HTTP handler). So the properties worth
pinning are about the *seam* between the phases, and about failing closed at
every point where a grant is absent, stale, or unknown:

* the first pass writes nothing and parks with a request id;
* a parked run is not "finished", and cannot be parked twice;
* only an explicit, digest-matching grant lets the write proceed;
* denial, expiry and a mismatched digest all fail without writing;
* an unreachable approvals service means *unknown*, which keeps waiting rather
  than failing a write a human may already have approved.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_core import ConnectorPackage
from cf_core.capability import Capability, CapabilityMode, Classification, Gate
from control_plane_api.pipeline_approvals import (
    Decision,
    PipelineApprovalGate,
    PipelineApprovalReconciler,
    payload_digest,
)
from control_plane_api.pipeline_sinks import (
    STATUS_AWAITING_APPROVAL,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
    SinkOutcome,
    SinkResolver,
    apply_fan_out,
    roll_up_status,
)
from control_plane_api.pipeline_write import ConnectionWriteDeliverer
from control_plane_api.records import (
    ConnectorInstanceRecord,
    PackageVersionRecord,
    PipelineRecord,
    PipelineRunRecord,
    RunRecord,
)
from control_plane_api.repository import InMemoryRepository

TENANT = "acme-eu"
SINK_TYPE = "connection.write"


async def _noop_sleep(_seconds: float) -> None:
    pass


class FakeGateway:
    """Stands in for ``services/approvals`` over HTTP."""

    def __init__(self) -> None:
        self.opened: list[dict[str, Any]] = []
        self.decisions: dict[str, Decision] = {}
        self.requests: dict[str, dict[str, Any]] = {}
        self.fail_with: Exception | None = None
        self._next = 0

    async def open(self, **kwargs: Any) -> str:
        self._next += 1
        request_id = f"apr-{self._next}"
        self.opened.append({"request_id": request_id, **kwargs})
        self.requests[request_id] = {
            "request_id": request_id,
            "payload_digest": kwargs["digest"],
            "expires_at": (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
        }
        return request_id

    async def decision(self, request_id: str) -> Decision | None:
        if self.fail_with is not None:
            raise self.fail_with
        return self.decisions.get(request_id)

    async def request(self, request_id: str) -> dict[str, Any] | None:
        if self.fail_with is not None:
            raise self.fail_with
        return self.requests.get(request_id)

    def grant(self, request_id: str) -> None:
        self.decisions[request_id] = Decision(outcome="granted", approver="ops@acme")

    def deny(self, request_id: str, reason: str = "not now") -> None:
        self.decisions[request_id] = Decision(outcome="denied", reason=reason)

    def expire(self, request_id: str) -> None:
        self.requests[request_id]["expires_at"] = (
            datetime.now(UTC) - timedelta(minutes=1)
        ).isoformat()


def _manifest(*, gate: Gate, classification: Classification | None = None) -> Any:
    return ConnectorPackage(
        name="slack",
        version="1.0.0",
        display_name="Slack",
        description="test",
        vendor="Slack",
        capabilities=(
            Capability(
                name="post_message",
                display_name="Post message",
                description="Post a message.",
                mode=CapabilityMode.REQUEST_RESPONSE,
                classification=classification,
                gate=gate,
            ),
        ),
        min_sdk_version="0.1.0",
    )


@pytest.fixture
def repo() -> InMemoryRepository:
    return InMemoryRepository()


async def _target(repo: InMemoryRepository, *, gate: Gate = Gate.AUTO) -> Any:
    await repo.create_version(
        PackageVersionRecord(
            package_name="slack",
            version="1.0.0",
            manifest=_manifest(
                gate=gate,
                classification=(
                    Classification.ACTION if gate in (Gate.HUMAN, Gate.JIT) else None
                ),
            ),
        )
    )
    return await repo.create_connector_instance(
        ConnectorInstanceRecord(
            tenant_id=TENANT,
            name="acme-slack",
            package_name="slack",
            package_version="1.0.0",
            default_capability="post_message",
        )
    )


async def _scenario(
    repo: InMemoryRepository,
    *,
    gate: Gate = Gate.AUTO,
    always_require: bool = False,
    config_extra: dict[str, Any] | None = None,
    records: list[dict[str, Any]] | None = None,
    steps: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A pipeline whose single sink writes to Slack, plus a completed source run."""

    target = await _target(repo, gate=gate)
    gateway = FakeGateway()
    dispatched: list[dict[str, Any]] = []

    async def dispatch(
        connection: str, capability: str, payload: dict[str, Any], key: str
    ) -> str:
        dispatched.append({"connection": connection, "input": payload, "key": key})
        rows, _ = await repo.list_runs(tenant_id=TENANT, status="pending", limit=50)
        for run in rows:
            await repo.update_run(run.model_copy(update={"status": "succeeded"}))
            break
        return f"ext-{key[:8]}"

    config = {
        "connection_id": target.id,
        "capability": "post_message",
        "map": {"text": "{{summary}}"},
        **(config_extra or {}),
    }
    gate_obj = PipelineApprovalGate(
        gateway=gateway, repository=repo, always_require=always_require
    )
    deliverer = ConnectionWriteDeliverer(
        repository=repo,
        dispatch=dispatch,
        sleep=_noop_sleep,
        approvals=gate_obj,
        always_require_approval=always_require,
    )
    resolver = SinkResolver({SINK_TYPE: deliverer})

    pipeline = await repo.create_pipeline(
        PipelineRecord(
            tenant_id=TENANT,
            name="incidents-to-slack",
            display_name="Incidents to Slack",
            trigger={"type": "event"},
            source={"connection_id": "src", "capability": "list_incidents"},
            steps=list(steps or []),
            sinks=[{"sink_type": SINK_TYPE, "config": config}],
        )
    )
    source_instance = await repo.create_connector_instance(
        ConnectorInstanceRecord(
            tenant_id=TENANT,
            name="acme-servicenow",
            package_name="servicenow",
            package_version="1.0.0",
            default_capability="list_incidents",
        )
    )
    prun = await repo.create_pipeline_run(
        PipelineRunRecord(
            pipeline_id=pipeline.id,
            tenant_id=TENANT,
            trigger_type="event",
            status="running",
            sink_delivery=[{"sink": SINK_TYPE, "sink_type": SINK_TYPE, "status": "pending"}],
        )
    )
    payload_records = records if records is not None else [{"summary": "Disk full"}]
    source_run = await repo.create_run(
        RunRecord(
            tenant_id=TENANT,
            instance_id=source_instance.id,
            capability="list_incidents",
            input={},
            status="succeeded",
            records=payload_records,
            pipeline_run_id=prun.id,
        )
    )
    await repo.update_pipeline_run(prun.model_copy(update={"run_ids": [source_run.id]}))

    return {
        "gateway": gateway,
        "dispatched": dispatched,
        "resolver": resolver,
        "pipeline": pipeline,
        "prun": prun,
        "source_run": source_run,
        "target": target,
        "records": payload_records,
    }


def _reconciler(
    repo: InMemoryRepository, scenario: dict[str, Any]
) -> PipelineApprovalReconciler:
    return PipelineApprovalReconciler(
        repository=repo,
        gateway=scenario["gateway"],
        sink_resolver=scenario["resolver"],
    )


# ---------------------------------------------------------------------------
# Phase 1 — parking
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gated_capability_parks_without_writing(repo: InMemoryRepository) -> None:
    """A manifest that declares ``gate=human`` stops the write dead."""

    sc = await _scenario(repo, gate=Gate.HUMAN)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])

    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == STATUS_AWAITING_APPROVAL
    assert prun.sink_delivery[0]["status"] == STATUS_AWAITING_APPROVAL
    assert prun.sink_delivery[0]["approval_request_id"] == "apr-1"
    assert not sc["dispatched"], "nothing may be written before a decision"
    # Not finished: the run has unfinished business, and the reconciler uses
    # the absent timestamp as its cue.
    assert prun.finished_at is None


@pytest.mark.asyncio
async def test_approval_is_bound_to_the_rendered_payload(
    repo: InMemoryRepository,
) -> None:
    """The approver is shown, and bound to, what will actually be sent."""

    sc = await _scenario(repo, gate=Gate.HUMAN)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])

    opened = sc["gateway"].opened[0]
    assert opened["digest"] == payload_digest([{"text": "Disk full"}])
    assert opened["capability"] == "post_message"
    assert opened["connector"] == "slack"
    assert opened["tenant"] == TENANT
    assert opened["context"]["sample"] == {"text": "Disk full"}
    assert opened["requester"] == "pipeline:incidents-to-slack"


@pytest.mark.asyncio
async def test_ungated_capability_writes_immediately(repo: InMemoryRepository) -> None:
    """The gate must not become a tax on every write."""

    sc = await _scenario(repo, gate=Gate.AUTO)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])

    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == "succeeded"
    assert prun.sink_delivery[0]["status"] == STATUS_OK
    assert len(sc["dispatched"]) == 1
    assert not sc["gateway"].opened


@pytest.mark.asyncio
async def test_sink_config_can_demand_approval_for_an_ungated_capability(
    repo: InMemoryRepository,
) -> None:
    sc = await _scenario(
        repo, gate=Gate.AUTO, config_extra={"require_approval": True}
    )
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])

    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == STATUS_AWAITING_APPROVAL
    assert not sc["dispatched"]


@pytest.mark.asyncio
async def test_deployment_switch_gates_every_write(repo: InMemoryRepository) -> None:
    sc = await _scenario(repo, gate=Gate.AUTO, always_require=True)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])

    assert (await repo.get_pipeline_run(sc["prun"].id)).status == (
        STATUS_AWAITING_APPROVAL
    )
    assert not sc["dispatched"]


@pytest.mark.asyncio
async def test_a_parked_run_cannot_be_parked_twice(repo: InMemoryRepository) -> None:
    """Both completion lanes may fire; only one approval may be opened.

    Without this guard the second lane would ask a human to approve the same
    write again, and a grant on the first request would leave the second
    dangling forever.
    """

    sc = await _scenario(repo, gate=Gate.HUMAN)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])

    assert len(sc["gateway"].opened) == 1


# ---------------------------------------------------------------------------
# Phase 2 — reconciliation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pending_decision_keeps_waiting(repo: InMemoryRepository) -> None:
    sc = await _scenario(repo, gate=Gate.HUMAN)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])

    assert await _reconciler(repo, sc).tick() == 0
    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == STATUS_AWAITING_APPROVAL
    assert not sc["dispatched"]


@pytest.mark.asyncio
async def test_grant_resumes_the_write(repo: InMemoryRepository) -> None:
    """The whole point: an approved write eventually happens."""

    sc = await _scenario(repo, gate=Gate.HUMAN)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])
    sc["gateway"].grant("apr-1")

    assert await _reconciler(repo, sc).tick() == 1

    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == "succeeded"
    row = prun.sink_delivery[0]
    assert row["status"] == STATUS_OK
    assert row["count"] == 1
    # The approval id survives onto the completed delivery: it is the audit
    # link between the write and the human who allowed it.
    assert row["approval_request_id"] == "apr-1"
    assert row["run_ids"], "the resumed write's run id is the audit trail"
    assert [d["input"] for d in sc["dispatched"]] == [{"text": "Disk full"}]
    assert prun.finished_at is not None


@pytest.mark.asyncio
async def test_a_grant_survives_a_governed_step_on_resume(
    repo: InMemoryRepository,
) -> None:
    """P4 and P5 have to agree on what "the payload" is.

    The parking pass digests *post-governance* payloads. If the resume pass
    delivered the raw records instead, the digest would not match and a write a
    human explicitly approved would fail closed — the worst possible outcome,
    because it looks like a policy refusal rather than a bug.
    """

    sc = await _scenario(
        repo,
        gate=Gate.HUMAN,
        steps=[{"type": "dlp", "profile": "strict"}],
        records=[{"summary": "call ada@example.com about the outage"}],
    )
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])

    # The approver was shown the redacted text, never the address.
    redacted = {"text": "call [EMAIL] about the outage"}
    assert sc["gateway"].opened[0]["digest"] == payload_digest([redacted])

    sc["gateway"].grant("apr-1")
    assert await _reconciler(repo, sc).tick() == 1

    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == "succeeded"
    assert prun.sink_delivery[0]["status"] == STATUS_OK
    # And what was actually written is the redacted payload — proof the steps
    # ran on the resume pass too, not just before the approval.
    assert [d["input"] for d in sc["dispatched"]] == [redacted]


@pytest.mark.asyncio
async def test_governance_refusing_everything_parks_nothing(
    repo: InMemoryRepository,
) -> None:
    """A refused record never reaches the gate, so no human is troubled."""

    sc = await _scenario(
        repo,
        gate=Gate.HUMAN,
        steps=[{"type": "dlp", "profile": "strict"}],
        records=[{"summary": "patient MRN 4471902 admitted"}],
    )
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])

    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.sink_delivery[0]["status"] == STATUS_SKIPPED
    assert not sc["gateway"].opened
    assert not sc["dispatched"]


@pytest.mark.asyncio
async def test_denial_fails_closed(repo: InMemoryRepository) -> None:
    sc = await _scenario(repo, gate=Gate.HUMAN)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])
    sc["gateway"].deny("apr-1", "wrong channel")

    await _reconciler(repo, sc).tick()

    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == "failed"
    assert prun.sink_delivery[0]["status"] == STATUS_FAILED
    assert "wrong channel" in prun.sink_delivery[0]["error"]
    assert not sc["dispatched"], "a denied write must never happen"
    assert prun.dlq, "a failed delivery stays visible until a human looks"


@pytest.mark.asyncio
async def test_expiry_fails_closed(repo: InMemoryRepository) -> None:
    """An unanswered card must not park a pipeline forever."""

    sc = await _scenario(repo, gate=Gate.HUMAN)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])
    sc["gateway"].expire("apr-1")

    await _reconciler(repo, sc).tick()

    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == "failed"
    assert "expired" in prun.sink_delivery[0]["error"]
    assert not sc["dispatched"]


@pytest.mark.asyncio
async def test_unreachable_approvals_service_keeps_waiting(
    repo: InMemoryRepository,
) -> None:
    """Unknown is not denied — nor is it permission."""

    from control_plane_api.pipeline_approvals import ApprovalUnavailable

    sc = await _scenario(repo, gate=Gate.HUMAN)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])
    sc["gateway"].fail_with = ApprovalUnavailable("connection refused")

    assert await _reconciler(repo, sc).tick() == 0
    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == STATUS_AWAITING_APPROVAL
    assert not sc["dispatched"]


@pytest.mark.asyncio
async def test_grant_for_a_different_payload_is_refused(
    repo: InMemoryRepository,
) -> None:
    """A grant authorises *the* write shown, not any write to that connection.

    Simulates the source records changing between the two phases: the stored
    approval's digest no longer matches what would now be sent.
    """

    sc = await _scenario(repo, gate=Gate.HUMAN)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])
    sc["gateway"].grant("apr-1")
    sc["gateway"].requests["apr-1"]["payload_digest"] = payload_digest(
        [{"text": "something else entirely"}]
    )

    await _reconciler(repo, sc).tick()

    prun = await repo.get_pipeline_run(sc["prun"].id)
    assert prun.status == "failed"
    assert "different payload" in prun.sink_delivery[0]["error"]
    assert not sc["dispatched"]


@pytest.mark.asyncio
async def test_reconciler_ignores_runs_that_are_not_parked(
    repo: InMemoryRepository,
) -> None:
    sc = await _scenario(repo, gate=Gate.AUTO)
    await apply_fan_out(repo, sc["resolver"], sc["source_run"])
    assert await _reconciler(repo, sc).tick() == 0


# ---------------------------------------------------------------------------
# Roll-up
# ---------------------------------------------------------------------------


def test_awaiting_outranks_a_failed_sibling() -> None:
    """A run with outstanding business is not yet a failure.

    Reporting it as ``failed`` would invite a retry, which would open a second
    approval for work already awaiting a human.
    """

    assert (
        roll_up_status(
            [
                SinkOutcome(sink_type="cognee", status=STATUS_FAILED),
                SinkOutcome(sink_type=SINK_TYPE, status=STATUS_AWAITING_APPROVAL),
            ]
        )
        == STATUS_AWAITING_APPROVAL
    )


def test_digest_is_stable_across_key_order() -> None:
    """Otherwise a re-render could fail a legitimate grant."""

    assert payload_digest([{"a": 1, "b": 2}]) == payload_digest([{"b": 2, "a": 1}])
    assert payload_digest([{"a": 1}]) != payload_digest([{"a": 2}])
