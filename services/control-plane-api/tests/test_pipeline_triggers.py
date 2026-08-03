"""Pipeline plane P3 — the schedule and event triggers.

Covers ``docs/connectors/pipelines.md`` §3.1's remaining two triggers (manual
is P1, exercised in ``test_pipelines.py``):

* schedule expressions parse, are validated at write time, and produce a
  due-time the firing loop can claim;
* claiming is atomic, so a due pipeline fires exactly once even if two loops
  tick together;
* an inbound event fires every matching pipeline, with the envelope's records
  as the source and the P2 fan-out running inline;
* both triggers degrade rather than crash on a broken pipeline.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from control_plane_api import pipeline_schedule as ps
from control_plane_api.pipeline_sinks import SinkContext, SinkResolver
from control_plane_api.pipeline_triggers import (
    PipelineEventTrigger,
    PipelineScheduleTrigger,
    matches,
    records_from_envelope,
)
from control_plane_api.records import (
    ConnectorInstanceRecord,
    PackageRecord,
    PackageVersionRecord,
    PipelineRecord,
    TenantRecord,
)
from control_plane_api.repository import InMemoryRepository, Repository
from httpx import AsyncClient

# ---------------------------------------------------------------------------
# Schedule expressions
# ---------------------------------------------------------------------------

NOW = datetime(2026, 1, 1, 12, 7, tzinfo=UTC)


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        # Intervals are measured from the anchor: "every 15m" means spacing,
        # not a fixed :00/:15/:30 grid.
        ("15m", datetime(2026, 1, 1, 12, 22, tzinfo=UTC)),
        ("@every 15m", datetime(2026, 1, 1, 12, 22, tzinfo=UTC)),
        ("30s", datetime(2026, 1, 1, 12, 7, 30, tzinfo=UTC)),
        ("2h", datetime(2026, 1, 1, 14, 7, tzinfo=UTC)),
        # Cron keeps its absolute grid, which is the reason to ask for cron.
        ("*/5 * * * *", datetime(2026, 1, 1, 12, 10, tzinfo=UTC)),
        ("@hourly", datetime(2026, 1, 1, 13, 0, tzinfo=UTC)),
        ("@daily", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
        # 2026-01-01 is a Thursday past 06:00, so the next weekday slot is Fri.
        ("0 6 * * 1-5", datetime(2026, 1, 2, 6, 0, tzinfo=UTC)),
    ],
)
def test_next_after_covers_intervals_and_cron(expr: str, expected: datetime) -> None:
    assert ps.next_after(expr, NOW) == expected


@pytest.mark.parametrize(
    "expr",
    [
        "",
        "   ",
        "5s",  # below the 10s floor
        "nonsense",
        "@weird",
        "61 * * * *",  # minute out of range
        "* * * *",  # only four fields
    ],
)
def test_invalid_schedules_are_rejected(expr: str) -> None:
    with pytest.raises(ps.InvalidSchedule):
        ps.validate(expr)


def test_next_after_is_always_utc_aware() -> None:
    """A naive anchor is read as UTC rather than the server's local zone.

    A schedule that silently followed local time would shift under DST or a
    container changing region.
    """

    naive = datetime(2026, 1, 1, 12, 7)  # deliberately tz-naive
    assert ps.next_after("15m", naive).tzinfo is not None
    assert ps.next_after("15m", naive) == ps.next_after("15m", NOW)


def test_first_run_at_does_not_fire_immediately() -> None:
    """Creating a schedule pipeline must not run it as a side effect."""

    assert ps.first_run_at("15m", now=NOW) > NOW


# ---------------------------------------------------------------------------
# Create-time wiring: schedule => next_run_at
# ---------------------------------------------------------------------------


async def _seed_connection(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> str:
    await repository.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    await repository.upsert_package(
        PackageRecord(name="acme-crm", vendor="ACME", display_name="ACME CRM")
    )
    await repository.create_version(
        PackageVersionRecord(
            package_name="acme-crm",
            version="1.0.0",
            manifest=sample_manifest_factory(name="acme-crm", version="1.0.0"),
        )
    )
    resp = await client.post(
        "/v1/connectors",
        json={
            "tenant_id": "acme",
            "name": "crm-primary",
            "package_name": "acme-crm",
            "package_version": "1.0.0",
            "default_capability": "list_contacts",
        },
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


def _body(connection_id: str, trigger: dict[str, Any], **overrides: Any) -> dict:
    body: dict[str, Any] = {
        "tenant_id": "acme",
        "name": "crm-to-cognee",
        "trigger": trigger,
        "source": {"connection_id": connection_id, "capability": "list_contacts"},
        "sinks": [{"sink_type": "cognee", "config": {"corpus": "acme/crm"}}],
    }
    body.update(overrides)
    return body


@pytest.mark.asyncio
async def test_creating_a_schedule_pipeline_sets_a_due_time(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    cid = await _seed_connection(client, repository, sample_manifest_factory)

    resp = await client.post(
        "/v1/pipelines", json=_body(cid, {"type": "schedule", "schedule": "15m"})
    )
    assert resp.status_code == 201, resp.text

    stored = await repository.get_pipeline(resp.json()["id"])
    assert stored is not None
    assert stored.next_run_at is not None
    assert stored.next_run_at > datetime.now(UTC)


@pytest.mark.asyncio
async def test_creating_a_manual_pipeline_leaves_no_due_time(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    """``next_run_at IS NULL`` is what hides non-schedule pipelines from the loop."""

    cid = await _seed_connection(client, repository, sample_manifest_factory)

    resp = await client.post("/v1/pipelines", json=_body(cid, {"type": "manual"}))
    assert resp.status_code == 201, resp.text

    stored = await repository.get_pipeline(resp.json()["id"])
    assert stored is not None and stored.next_run_at is None


@pytest.mark.asyncio
async def test_unparseable_schedule_is_rejected_at_write_time(
    client: AsyncClient, repository: Repository, sample_manifest_factory
) -> None:
    """Better a 400 now than a pipeline that looks active and never fires."""

    cid = await _seed_connection(client, repository, sample_manifest_factory)

    resp = await client.post(
        "/v1/pipelines",
        json=_body(cid, {"type": "schedule", "schedule": "every other tuesday"}),
    )
    assert resp.status_code == 400, resp.text
    assert "cron" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# Claiming
# ---------------------------------------------------------------------------


async def _repo_with_pipeline(**pipeline_kwargs: Any) -> tuple[Any, PipelineRecord]:
    repo = InMemoryRepository()
    await repo.create_tenant(TenantRecord(id="acme", display_name="ACME"))
    inst = await repo.create_connector_instance(
        ConnectorInstanceRecord(
            tenant_id="acme",
            name="crm-primary",
            package_name="acme-crm",
            package_version="1.0.0",
            default_capability="list_contacts",
        )
    )
    defaults: dict[str, Any] = {
        "tenant_id": "acme",
        "name": "crm-to-cognee",
        "trigger": {"type": "schedule", "schedule": "15m"},
        "source": {"connection_id": inst.id, "capability": "list_contacts"},
        "sinks": [{"sink_type": "cognee", "config": {"corpus": "acme/crm"}}],
    }
    defaults.update(pipeline_kwargs)
    pipeline = await repo.create_pipeline(PipelineRecord(**defaults))
    return repo, pipeline


@pytest.mark.asyncio
async def test_claim_returns_due_and_advances_the_clock() -> None:
    past = datetime.now(UTC) - timedelta(minutes=1)
    repo, pipeline = await _repo_with_pipeline(next_run_at=past)

    claimed = await repo.claim_due_pipelines(now=datetime.now(UTC))
    assert [p.id for p in claimed] == [pipeline.id]

    after = await repo.get_pipeline(pipeline.id)
    assert after is not None and after.next_run_at is not None
    assert after.next_run_at > datetime.now(UTC)


@pytest.mark.asyncio
async def test_claim_is_exactly_once() -> None:
    """A second claim in the same tick gets nothing — the slot is consumed.

    This is what stops two control-plane replicas both firing one pipeline.
    """

    now = datetime.now(UTC)
    repo, _ = await _repo_with_pipeline(next_run_at=now - timedelta(minutes=1))

    first = await repo.claim_due_pipelines(now=now)
    second = await repo.claim_due_pipelines(now=now)
    assert len(first) == 1
    assert second == []


@pytest.mark.asyncio
async def test_claim_skips_future_paused_and_unscheduled() -> None:
    now = datetime.now(UTC)
    later = now + timedelta(hours=1)

    repo, _ = await _repo_with_pipeline(next_run_at=later)  # not due yet
    await repo.create_pipeline(
        PipelineRecord(
            tenant_id="acme",
            name="paused",
            trigger={"type": "schedule", "schedule": "15m"},
            state="paused",
            next_run_at=now - timedelta(minutes=1),
        )
    )
    await repo.create_pipeline(
        PipelineRecord(tenant_id="acme", name="manual", trigger={"type": "manual"})
    )

    assert await repo.claim_due_pipelines(now=now) == []


@pytest.mark.asyncio
async def test_claim_disowns_a_pipeline_whose_schedule_went_bad() -> None:
    """Rather than spinning on it every tick for ever."""

    now = datetime.now(UTC)
    repo, pipeline = await _repo_with_pipeline(
        trigger={"type": "schedule", "schedule": "garbage"},
        next_run_at=now - timedelta(minutes=1),
    )

    assert await repo.claim_due_pipelines(now=now) == []
    after = await repo.get_pipeline(pipeline.id)
    assert after is not None and after.next_run_at is None


# ---------------------------------------------------------------------------
# Schedule trigger
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_schedule_tick_dispatches_a_run_and_records_the_pipeline_run() -> None:
    repo, pipeline = await _repo_with_pipeline(
        next_run_at=datetime.now(UTC) - timedelta(minutes=1)
    )
    dispatched: list[Any] = []

    async def _dispatch(_pipeline: Any, instance: Any, run: Any) -> str:
        dispatched.append((instance.name, run.capability))
        return "runtime-run-1"

    trigger = PipelineScheduleTrigger(repository=repo, dispatcher=_dispatch)
    started = await trigger.tick()

    assert len(started) == 1
    assert dispatched == [("crm-primary", "list_contacts")]

    prun = await repo.get_pipeline_run(started[0])
    assert prun is not None
    assert prun.trigger_type == "schedule"
    assert prun.pipeline_id == pipeline.id
    # Deliveries stay pending: the source run completes asynchronously and
    # its completion is what drives the P2 fan-out.
    assert [d["status"] for d in prun.sink_delivery] == ["pending"]

    # The source run carries the back-link the fan-out keys off, plus the
    # runtime's own id so cf.results.* can be correlated.
    run = await repo.get_run(prun.run_ids[0])
    assert run is not None
    assert run.pipeline_run_id == prun.id
    assert run.external_run_id == "runtime-run-1"


@pytest.mark.asyncio
async def test_schedule_tick_survives_a_pipeline_it_cannot_run() -> None:
    """A deleted source connection must not stop other pipelines firing."""

    now = datetime.now(UTC)
    repo, _ = await _repo_with_pipeline(
        name="broken",
        source={"connection_id": "gone", "capability": "list_contacts"},
        next_run_at=now - timedelta(minutes=1),
    )

    trigger = PipelineScheduleTrigger(repository=repo)
    assert await trigger.tick(now=now) == []
    # Still claimed, so the loop does not retry it in a tight spin.
    pipelines = await repo.list_pipelines(tenant_id="acme")
    assert pipelines[0].next_run_at is not None
    assert pipelines[0].next_run_at > now


@pytest.mark.asyncio
async def test_schedule_tick_without_a_dispatcher_still_records_the_run() -> None:
    """Offline dev: no runtime plane configured, but the run is observable."""

    repo, _ = await _repo_with_pipeline(
        next_run_at=datetime.now(UTC) - timedelta(minutes=1)
    )

    started = await PipelineScheduleTrigger(repository=repo).tick()
    assert len(started) == 1
    prun = await repo.get_pipeline_run(started[0])
    assert prun is not None and prun.trigger_type == "schedule"


# ---------------------------------------------------------------------------
# A claimed tick that never became a run (§4.6)
# ---------------------------------------------------------------------------
#
# Claiming advances `next_run_at`, which is what makes firing exactly-once —
# and also what destroys the evidence that a tick was owed. A process dying
# between the claim and the run insert used to skip a scheduled execution
# silently: no run row existed, so no sweep over *runs* could ever find it.


@pytest.mark.asyncio
async def test_claim_stamps_the_tick_it_consumed() -> None:
    due = datetime.now(UTC) - timedelta(minutes=1)
    repo, pipeline = await _repo_with_pipeline(next_run_at=due)

    claimed = await repo.claim_due_pipelines(now=datetime.now(UTC))

    # Both on the returned record (the caller needs it as the run's identity)
    # and on the stored row (the recovery sweep reads it back).
    assert claimed[0].pending_tick_at == due
    stored = await repo.get_pipeline(pipeline.id)
    assert stored is not None and stored.pending_tick_at == due


@pytest.mark.asyncio
async def test_firing_clears_the_stamp_so_nothing_is_re_fired() -> None:
    repo, pipeline = await _repo_with_pipeline(
        next_run_at=datetime.now(UTC) - timedelta(minutes=1)
    )

    assert len(await PipelineScheduleTrigger(repository=repo).tick()) == 1

    stored = await repo.get_pipeline(pipeline.id)
    assert stored is not None and stored.pending_tick_at is None


@pytest.mark.asyncio
async def test_a_tick_rejected_for_a_missing_connection_is_not_re_fired() -> None:
    """The stamp catches an *interrupted* firing, not a rejected one.

    A pipeline whose source connection is gone will be rejected identically on
    every attempt, so leaving it stamped would spin the recovery sweep for ever.
    """

    now = datetime.now(UTC)
    repo, pipeline = await _repo_with_pipeline(
        source={"connection_id": "gone", "capability": "list_contacts"},
        next_run_at=now - timedelta(minutes=1),
    )

    assert await PipelineScheduleTrigger(repository=repo).tick(now=now) == []

    stored = await repo.get_pipeline(pipeline.id)
    assert stored is not None and stored.pending_tick_at is None


@pytest.mark.asyncio
async def test_a_tick_lost_to_a_crash_is_re_fired_on_the_next_sweep() -> None:
    """The whole point: the scheduled run happens late rather than never."""

    now = datetime.now(UTC)
    tick_at = now - timedelta(minutes=5)
    repo, pipeline = await _repo_with_pipeline(next_run_at=tick_at)

    # Claim, then lose the process before the run row is written.
    claimed = await repo.claim_due_pipelines(now=now)
    assert claimed[0].pending_tick_at == tick_at
    assert await repo.list_pipeline_runs(pipeline_id=pipeline.id) == []

    started = await PipelineScheduleTrigger(repository=repo).tick(now=now)

    assert len(started) == 1
    prun = await repo.get_pipeline_run(started[0])
    assert prun is not None
    assert prun.trigger_type == "schedule"
    # Identified by the tick it belongs to, not by when it was recovered.
    assert prun.trigger_key == f"schedule:{tick_at.isoformat()}"
    stored = await repo.get_pipeline(pipeline.id)
    assert stored is not None and stored.pending_tick_at is None


@pytest.mark.asyncio
async def test_a_young_stamp_is_left_alone() -> None:
    """A firing still in progress must not be raced by its own recovery."""

    now = datetime.now(UTC)
    repo, _ = await _repo_with_pipeline(next_run_at=now - timedelta(seconds=1))
    await repo.claim_due_pipelines(now=now)

    trigger = PipelineScheduleTrigger(repository=repo, abandon_after_seconds=60.0)
    # `now` is barely past the tick, so the stamp is well inside the grace.
    assert await trigger.tick(now=now) == []


@pytest.mark.asyncio
async def test_re_firing_a_tick_that_did_run_cannot_double_it() -> None:
    """The crash may have landed *after* the run row — recovery must notice.

    This is why the run carries the tick's due-time as its key: the second
    attempt collides with the first instead of delivering everything twice.
    """

    now = datetime.now(UTC)
    tick_at = now - timedelta(minutes=5)
    repo, pipeline = await _repo_with_pipeline(next_run_at=tick_at)

    claimed = await repo.claim_due_pipelines(now=now)
    trigger = PipelineScheduleTrigger(repository=repo)
    first = await trigger._fire(claimed[0])
    assert first is not None

    # Put the stamp back to stand in for a crash *after* the run row landed but
    # before the clear — the one ordering that makes recovery dangerous. Written
    # through `update_pipeline` only because this is the in-memory backend; the
    # SQL one deliberately refuses to carry this field.
    stored = await repo.get_pipeline(pipeline.id)
    assert stored is not None
    await repo.update_pipeline(
        stored.model_copy(update={"pending_tick_at": tick_at})
    )
    assert await trigger.tick(now=now) == []

    runs = await repo.list_pipeline_runs(pipeline_id=pipeline.id)
    assert [r.id for r in runs] == [first]


@pytest.mark.asyncio
async def test_two_replicas_recovering_the_same_tick_produce_one_run() -> None:
    """Recovery needs no lease of its own — the trigger key settles it."""

    now = datetime.now(UTC)
    repo, pipeline = await _repo_with_pipeline(next_run_at=now - timedelta(minutes=5))
    claimed = await repo.claim_due_pipelines(now=now)

    replicas = [PipelineScheduleTrigger(repository=repo) for _ in range(2)]
    started = [await r._fire(claimed[0]) for r in replicas]

    assert len([s for s in started if s is not None]) == 1
    assert len(await repo.list_pipeline_runs(pipeline_id=pipeline.id)) == 1


@pytest.mark.asyncio
async def test_consecutive_ticks_are_distinct_runs() -> None:
    """Deduping on the tick must not collapse a schedule into a single run."""

    start = datetime.now(UTC)
    repo, pipeline = await _repo_with_pipeline(
        trigger={"type": "schedule", "schedule": "15m"},
        next_run_at=start,
    )
    trigger = PipelineScheduleTrigger(repository=repo)

    first = await trigger.tick(now=start)
    # The claim moved the due-time on by 15m, so jump past it.
    second = await trigger.tick(now=start + timedelta(minutes=16))

    assert len(first) == 1
    assert len(second) == 1
    runs = await repo.list_pipeline_runs(pipeline_id=pipeline.id)
    assert len({r.trigger_key for r in runs}) == 2


# ---------------------------------------------------------------------------
# Event matching
# ---------------------------------------------------------------------------


def _pipeline(trigger: dict[str, Any], **kw: Any) -> PipelineRecord:
    return PipelineRecord(tenant_id="acme", name="p", trigger=trigger, **kw)


@pytest.mark.parametrize(
    ("matcher", "connector", "capability", "expected"),
    [
        ({}, "servicenow", "ingest_events", True),  # {} is "any event"
        ({"connector": "servicenow"}, "servicenow", "ingest_events", True),
        ({"connector": "github"}, "servicenow", "ingest_events", False),
        (
            {"connector": "servicenow", "capability": "ingest_events"},
            "servicenow",
            "ingest_events",
            True,
        ),
        (
            {"capability": "other"},
            "servicenow",
            "ingest_events",
            False,
        ),
    ],
)
def test_event_matcher_treats_absent_fields_as_wildcards(
    matcher: dict[str, Any], connector: str, capability: str, expected: bool
) -> None:
    pipeline = _pipeline({"type": "event", "event": matcher})
    assert matches(pipeline, connector=connector, capability=capability) is expected


def test_event_matcher_ignores_other_triggers_and_paused_pipelines() -> None:
    schedule = _pipeline({"type": "schedule", "schedule": "15m"})
    assert not matches(schedule, connector="servicenow", capability="x")

    paused = _pipeline({"type": "event", "event": {}}, state="paused")
    assert not matches(paused, connector="servicenow", capability="x")


def test_records_from_envelope_handles_both_payload_shapes() -> None:
    """The two shapes that reach ``cf.events.*`` are both legitimate sources."""

    # Run outcome, republished by northbound-events' results bridge.
    assert records_from_envelope({"records": [{"id": "1"}, {"id": "2"}]}) == [
        {"id": "1"},
        {"id": "2"},
    ]
    # Inbound vendor event: the payload *is* the record. Treating this as
    # "no records" would drop exactly the case event triggers exist for.
    vendor = {"sys_id": "abc", "table": "incident"}
    assert records_from_envelope(vendor) == [vendor]
    # A bare status envelope carries no business data — don't invent one.
    assert records_from_envelope({"status": "succeeded", "run_id": "r1"}) == []
    assert records_from_envelope({}) == []


# ---------------------------------------------------------------------------
# Event trigger
# ---------------------------------------------------------------------------


class _Envelope:
    """Minimal stand-in for ``cf_core.EventEnvelope``."""

    def __init__(
        self,
        *,
        tenant_id: str = "acme",
        connector: str = "acme-crm",
        capability: str = "ingest_events",
        payload: dict[str, Any] | None = None,
        envelope_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.connector = connector
        self.capability = capability
        self.payload = payload or {}
        self.id = envelope_id
        self.idempotency_key = idempotency_key


def _recording_resolver() -> tuple[SinkResolver, list[SinkContext]]:
    seen: list[SinkContext] = []

    class _Sink:
        async def deliver(self, ctx: SinkContext) -> int:
            seen.append(ctx)
            return len(ctx.records)

    resolver = SinkResolver()
    resolver.register("cognee", _Sink())
    return resolver, seen


@pytest.mark.asyncio
async def test_event_fires_matching_pipeline_and_fans_out_inline() -> None:
    """For an event trigger the event *is* the source, so there is nothing to wait for."""

    repo, _ = await _repo_with_pipeline(
        trigger={"type": "event", "event": {"connector": "acme-crm"}}
    )
    resolver, delivered = _recording_resolver()
    trigger = PipelineEventTrigger(
        repository=repo, bootstrap_servers="", sink_resolver=resolver
    )

    started = await trigger.handle(
        _Envelope(payload={"records": [{"id": "1"}, {"id": "2"}]})
    )
    assert len(started) == 1

    prun = await repo.get_pipeline_run(started[0])
    assert prun is not None
    assert prun.trigger_type == "event"
    assert prun.status == "succeeded"
    assert prun.finished_at is not None
    assert [d["status"] for d in prun.sink_delivery] == ["ok"]

    # The envelope's records reached the sink, under the pipeline's own corpus.
    assert len(delivered) == 1
    assert delivered[0].records == [{"id": "1"}, {"id": "2"}]
    assert delivered[0].config == {"corpus": "acme/crm"}

    # A synthesised source run makes the event run observable like any other.
    run = await repo.get_run(prun.run_ids[0])
    assert run is not None
    assert run.status == "succeeded"
    assert run.pipeline_run_id == prun.id


@pytest.mark.asyncio
async def test_one_event_fans_in_to_every_matching_pipeline() -> None:
    repo, _ = await _repo_with_pipeline(
        trigger={"type": "event", "event": {"connector": "acme-crm"}}
    )
    inst = (await repo.list_connector_instances(tenant_id="acme"))[0]
    await repo.create_pipeline(
        PipelineRecord(
            tenant_id="acme",
            name="second",
            trigger={"type": "event", "event": {}},  # any event for this tenant
            source={"connection_id": inst.id, "capability": "list_contacts"},
            sinks=[{"sink_type": "cognee", "config": {"corpus": "acme/other"}}],
        )
    )
    resolver, delivered = _recording_resolver()

    started = await PipelineEventTrigger(
        repository=repo, bootstrap_servers="", sink_resolver=resolver
    ).handle(_Envelope(payload={"records": [{"id": "1"}]}))

    # Each pipeline gets its own run so their outcomes stay independent.
    assert len(started) == 2
    assert {c.config["corpus"] for c in delivered} == {"acme/crm", "acme/other"}


# ---------------------------------------------------------------------------
# Event redelivery (§4.6)
# ---------------------------------------------------------------------------
#
# `cf.events.*` is at-least-once and the bus commits *after* the handler, so a
# process that dies between fanning out and committing sees the same envelope
# again. Without an identity that used to mean a second pipeline run delivering
# the same records — every sink's side effects doubled.


@pytest.mark.asyncio
async def test_a_redelivered_event_does_not_run_twice() -> None:
    repo, pipeline = await _repo_with_pipeline(trigger={"type": "event", "event": {}})
    resolver, delivered = _recording_resolver()
    trigger = PipelineEventTrigger(
        repository=repo, bootstrap_servers="", sink_resolver=resolver
    )
    envelope = _Envelope(envelope_id="evt-1", payload={"records": [{"id": "1"}]})

    first = await trigger.handle(envelope)
    second = await trigger.handle(envelope)

    assert len(first) == 1
    assert second == []  # already handled, not an error
    assert len(await repo.list_pipeline_runs(pipeline_id=pipeline.id)) == 1
    # The point of all of it: the records reached the sink exactly once.
    assert len(delivered) == 1


@pytest.mark.asyncio
async def test_the_producers_idempotency_key_wins_over_the_envelope_id() -> None:
    """A re-published event is the same event, under a fresh envelope id."""

    repo, pipeline = await _repo_with_pipeline(trigger={"type": "event", "event": {}})
    resolver, _ = _recording_resolver()
    trigger = PipelineEventTrigger(
        repository=repo, bootstrap_servers="", sink_resolver=resolver
    )

    await trigger.handle(
        _Envelope(envelope_id="envelope-a", idempotency_key="order-42")
    )
    again = await trigger.handle(
        _Envelope(envelope_id="envelope-b", idempotency_key="order-42")
    )

    assert again == []
    assert len(await repo.list_pipeline_runs(pipeline_id=pipeline.id)) == 1


@pytest.mark.asyncio
async def test_distinct_events_still_each_get_a_run() -> None:
    """Deduping must not swallow the second of two genuinely different events."""

    repo, pipeline = await _repo_with_pipeline(trigger={"type": "event", "event": {}})
    resolver, delivered = _recording_resolver()
    trigger = PipelineEventTrigger(
        repository=repo, bootstrap_servers="", sink_resolver=resolver
    )

    await trigger.handle(
        _Envelope(envelope_id="evt-1", payload={"records": [{"id": "1"}]})
    )
    await trigger.handle(
        _Envelope(envelope_id="evt-2", payload={"records": [{"id": "2"}]})
    )

    assert len(await repo.list_pipeline_runs(pipeline_id=pipeline.id)) == 2
    assert [c.records for c in delivered] == [[{"id": "1"}], [{"id": "2"}]]


@pytest.mark.asyncio
async def test_one_event_dedupes_per_pipeline_not_globally() -> None:
    """Fan-in still works: the same envelope must reach every matching pipeline."""

    repo, _ = await _repo_with_pipeline(trigger={"type": "event", "event": {}})
    inst = (await repo.list_connector_instances(tenant_id="acme"))[0]
    await repo.create_pipeline(
        PipelineRecord(
            tenant_id="acme",
            name="second",
            trigger={"type": "event", "event": {}},
            source={"connection_id": inst.id, "capability": "list_contacts"},
            sinks=[{"sink_type": "cognee", "config": {"corpus": "acme/other"}}],
        )
    )
    resolver, delivered = _recording_resolver()
    trigger = PipelineEventTrigger(
        repository=repo, bootstrap_servers="", sink_resolver=resolver
    )

    started = await trigger.handle(
        _Envelope(envelope_id="evt-1", payload={"records": [{"id": "1"}]})
    )

    assert len(started) == 2
    assert {c.config["corpus"] for c in delivered} == {"acme/crm", "acme/other"}


@pytest.mark.asyncio
async def test_an_envelope_with_no_identity_still_runs() -> None:
    """Better a possible duplicate than dropping the event on a guess."""

    repo, pipeline = await _repo_with_pipeline(trigger={"type": "event", "event": {}})
    resolver, _ = _recording_resolver()
    trigger = PipelineEventTrigger(
        repository=repo, bootstrap_servers="", sink_resolver=resolver
    )

    assert len(await trigger.handle(_Envelope())) == 1
    runs = await repo.list_pipeline_runs(pipeline_id=pipeline.id)
    assert runs[0].trigger_key is None


@pytest.mark.asyncio
async def test_event_ignores_other_tenants_and_non_matching_connectors() -> None:
    repo, _ = await _repo_with_pipeline(
        trigger={"type": "event", "event": {"connector": "acme-crm"}}
    )
    trigger = PipelineEventTrigger(repository=repo, bootstrap_servers="")

    assert await trigger.handle(_Envelope(tenant_id="other-tenant")) == []
    assert await trigger.handle(_Envelope(connector="github")) == []
    assert await trigger.handle(_Envelope(tenant_id="")) == []


@pytest.mark.asyncio
async def test_a_vendor_event_payload_becomes_the_single_source_record() -> None:
    """The southbound shape: payload is the ServiceNow row itself."""

    repo, _ = await _repo_with_pipeline(trigger={"type": "event", "event": {}})
    resolver, delivered = _recording_resolver()

    started = await PipelineEventTrigger(
        repository=repo, bootstrap_servers="", sink_resolver=resolver
    ).handle(_Envelope(payload={"sys_id": "abc", "table": "incident"}))

    assert len(started) == 1
    assert delivered[0].records == [{"sys_id": "abc", "table": "incident"}]


@pytest.mark.asyncio
async def test_an_event_with_no_records_is_still_a_visible_run() -> None:
    """A no-op event should be observable, not silently dropped."""

    repo, _ = await _repo_with_pipeline(trigger={"type": "event", "event": {}})
    resolver, delivered = _recording_resolver()

    started = await PipelineEventTrigger(
        repository=repo, bootstrap_servers="", sink_resolver=resolver
    ).handle(_Envelope(payload={"status": "succeeded", "run_id": "r1"}))

    assert len(started) == 1
    prun = await repo.get_pipeline_run(started[0])
    assert prun is not None
    # Nothing delivered, and the sink says so rather than claiming success.
    assert delivered == []
    assert [d["status"] for d in prun.sink_delivery] == ["skipped"]


@pytest.mark.asyncio
async def test_event_trigger_streams_from_an_injected_subscription() -> None:
    """The consumer loop is broker-shaped but testable without a broker."""

    repo, _ = await _repo_with_pipeline(trigger={"type": "event", "event": {}})
    resolver, delivered = _recording_resolver()

    async def _subscribe():
        yield _Envelope(payload={"records": [{"id": "1"}]})

    trigger = PipelineEventTrigger(
        repository=repo,
        bootstrap_servers="",
        sink_resolver=resolver,
        subscribe=_subscribe,
    )
    assert trigger.enabled

    async for envelope in _subscribe():
        await trigger.handle(envelope)

    assert len(delivered) == 1


def test_event_trigger_is_disabled_without_a_broker() -> None:
    """So an unconfigured deployment is a no-op, not a crash loop."""

    assert not PipelineEventTrigger(
        repository=InMemoryRepository(), bootstrap_servers=""
    ).enabled
