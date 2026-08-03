"""Schedule-reconciler tests (skipped without the ``temporal`` extra).

Uses a fake Temporal client (no server) to pin the reconciler's contract:
create-if-absent, one schedule per (tenant, corpus), demo excluded, immediate
trigger on creation, and best-effort tolerance of an already-existing schedule.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

temporalio = pytest.importorskip(
    "temporalio", reason="temporal extra not installed"
)

import inspect  # noqa: E402

from ingestion.bootstrap import CorpusRegistration  # noqa: E402
from ingestion.scheduler import (  # noqa: E402
    reconcile_schedules,
    schedule_id_for,
)
from temporalio.client import (  # noqa: E402
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleSpec,
    ScheduleState,
)


def _existing_schedule(*, interval: timedelta) -> Schedule:
    """A minimal Schedule standing in for one already on the server."""
    return Schedule(
        action=ScheduleActionStartWorkflow(
            "CfIngestCorpusWorkflow", args=[], id="x", task_queue="q"
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
        state=ScheduleState(note="existing", paused=True),
    )


class _FakeHandle:
    """Stand-in for a Temporal ScheduleHandle supporting ``update``."""

    def __init__(self, sid: str, current: timedelta | None, client: _FakeClient) -> None:
        self._sid = sid
        self._current = current
        self._client = client

    async def update(self, updater: Any) -> None:
        current = _existing_schedule(
            interval=self._current or timedelta(minutes=1)
        )
        inp = type("_Inp", (), {"description": type("_D", (), {"schedule": current})})
        result = updater(inp)
        if inspect.isawaitable(result):
            result = await result
        if result is not None:
            self._client.updated.append((self._sid, result.schedule))


class _FakeClient:
    """Records create_schedule + update calls; can pre-seed existing schedules."""

    def __init__(
        self,
        *,
        existing: set[str] | None = None,
        existing_intervals: dict[str, timedelta] | None = None,
    ) -> None:
        self._intervals = dict(existing_intervals or {})
        self._existing = (existing or set()) | set(self._intervals)
        self.created: list[tuple[str, Schedule, bool]] = []
        self.updated: list[tuple[str, Schedule]] = []

    async def create_schedule(
        self, sid: str, schedule: Schedule, *, trigger_immediately: bool = False
    ) -> Any:
        if sid in self._existing:
            raise ScheduleAlreadyRunningError()
        self.created.append((sid, schedule, trigger_immediately))
        return object()

    def get_schedule_handle(self, sid: str) -> _FakeHandle:
        return _FakeHandle(sid, self._intervals.get(sid), self)


def _reg(connector: str, corpus: str, tenants: tuple[str, ...]) -> CorpusRegistration:
    return CorpusRegistration(
        connector=connector,
        connector_version="0.1.0",
        corpus=corpus,
        capability=f"sync_{corpus}",
        tenants=tenants,
        connections=tuple(f"{t}-conn" for t in tenants),
    )


@pytest.mark.asyncio
async def test_creates_one_schedule_per_tenant_and_triggers_backfill() -> None:
    client = _FakeClient()
    regs = [_reg("aws-s3", "objects", ("dev", "acme"))]

    results = await reconcile_schedules(
        client, regs, interval=timedelta(minutes=15)
    )

    assert {r.schedule_id for r in results} == {
        schedule_id_for(tenant="dev", connector="aws-s3", corpus="objects"),
        schedule_id_for(tenant="acme", connector="aws-s3", corpus="objects"),
    }
    assert all(r.created for r in results)
    # Every newly-created schedule fires immediately (the auto-backfill) and
    # carries an auto-mode workflow start action.
    assert len(client.created) == 2
    for _sid, schedule, trigger_now in client.created:
        assert trigger_now is True
        action = schedule.action
        assert isinstance(action, ScheduleActionStartWorkflow)
        assert action.args[0].mode == "auto"


@pytest.mark.asyncio
async def test_existing_schedule_matching_interval_is_left_untouched() -> None:
    sid = schedule_id_for(tenant="dev", connector="aws-s3", corpus="objects")
    client = _FakeClient(existing_intervals={sid: timedelta(minutes=15)})

    results = await reconcile_schedules(
        client, [_reg("aws-s3", "objects", ("dev",))], interval=timedelta(minutes=15)
    )

    assert len(results) == 1
    assert results[0].created is False
    assert results[0].updated is False
    # No create (no duplicate backfill) and no update (interval already matches).
    assert client.created == []
    assert client.updated == []


@pytest.mark.asyncio
async def test_existing_schedule_is_updated_when_interval_differs() -> None:
    sid = schedule_id_for(tenant="dev", connector="aws-s3", corpus="objects")
    client = _FakeClient(existing_intervals={sid: timedelta(minutes=15)})

    results = await reconcile_schedules(
        client, [_reg("aws-s3", "objects", ("dev",))], interval=timedelta(minutes=5)
    )

    assert results[0].created is False
    assert results[0].updated is True
    # No re-create (no duplicate backfill); the spec is re-paced in place.
    assert client.created == []
    assert len(client.updated) == 1
    _sid, new_schedule = client.updated[0]
    assert new_schedule.spec.intervals[0].every == timedelta(minutes=5)
    # Live state (a manual pause) is preserved across the re-pace.
    assert new_schedule.state.paused is True


@pytest.mark.asyncio
async def test_update_existing_disabled_leaves_schedule_alone() -> None:
    sid = schedule_id_for(tenant="dev", connector="aws-s3", corpus="objects")
    client = _FakeClient(existing_intervals={sid: timedelta(minutes=15)})

    results = await reconcile_schedules(
        client,
        [_reg("aws-s3", "objects", ("dev",))],
        interval=timedelta(minutes=5),
        update_existing=False,
    )

    assert results[0].created is False
    assert results[0].updated is False
    assert client.created == []
    assert client.updated == []


@pytest.mark.asyncio
async def test_demo_connector_and_pseudo_tenant_are_excluded() -> None:
    client = _FakeClient()
    regs = [
        _reg("demo", "docs", ("(any)",)),
        _reg("aws-s3", "objects", ("dev",)),
    ]

    results = await reconcile_schedules(
        client,
        regs,
        interval=timedelta(minutes=15),
        exclude_connectors=frozenset({"demo"}),
    )

    # Only the real corpus is scheduled; demo (excluded) + pseudo-tenant skipped.
    assert [r.connector for r in results] == ["aws-s3"]
    assert len(client.created) == 1


@pytest.mark.asyncio
async def test_reconcile_is_best_effort_on_error() -> None:
    class _BoomClient:
        async def create_schedule(self, *_: Any, **__: Any) -> Any:
            raise RuntimeError("temporal down")

    results = await reconcile_schedules(
        _BoomClient(),
        [_reg("aws-s3", "objects", ("dev",))],
        interval=timedelta(minutes=15),
    )
    # Error is captured, not raised — the worker still boots.
    assert results[0].created is False
    assert results[0].error is not None and "temporal down" in results[0].error
