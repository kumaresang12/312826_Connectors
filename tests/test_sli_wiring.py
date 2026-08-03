"""Phase 5.1 \u2014 SLI helpers for dispatch overhead and run outcomes.

Verifies:

* ``libs/cf-telemetry`` exports the two new metric singletons
  ``DISPATCH_OVERHEAD`` and ``RUN_OUTCOMES`` with the expected label
  contract and stable metric names.
* ``Executor.run_once`` observes ``cf_dispatch_overhead_seconds`` when
  the incoming ``RunRequest`` carries a ``dispatched_at`` timestamp and
  skips the observation when it doesn't.
* ``Executor.run_once`` increments ``cf_run_outcomes_total`` with the
  right ``outcome`` label on ok / retryable / terminal branches. In
  particular, retryable maps to ``external`` so the run-success SLO
  denominator can exclude upstream/target-system failures.

The tests are tolerant to prometheus_client not being installed \u2014 in
that case they degrade to structural checks on the no-op fallback.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sys


# Reuse the fake plugins the executor's own tests ship with.
_HERE = Path(__file__).resolve().parent
_EXECUTOR_TESTS = (
    _HERE.parent / "services" / "runtime-worker" / "tests"
)
sys.path.insert(0, str(_EXECUTOR_TESTS))

from _plugins import EchoPlugin, RetryablePlugin, TerminalPlugin  # noqa: E402
from cf_telemetry import DISPATCH_OVERHEAD, RUN_OUTCOMES, prometheus_available  # noqa: E402
from runtime_worker import Executor, RunRequest  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _req(**overrides: Any) -> RunRequest:
    base: dict[str, Any] = {
        "run_id": "run-sli",
        "tenant": "acme",
        "connector": "echo",
        "connector_version": "0.1.0",
        "capability": "run",
        "config_values": {},
        "secret_refs": {},
        "input": {},
        "idempotency_key": "idem-sli",
        "trace_id": "trace-sli",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
        "attempt": 1,
    }
    base.update(overrides)
    return RunRequest(**base)


def _counter_value(metric: Any, **labels: str) -> float:
    """Return the current value of a labelled counter series (0.0 if absent)."""
    if not prometheus_available():
        return 0.0
    for sample_family in metric.collect():
        for sample in sample_family.samples:
            if not sample.name.endswith("_total"):
                continue
            if all(sample.labels.get(k) == v for k, v in labels.items()):
                return float(sample.value)
    return 0.0


def _histogram_count(metric: Any, **labels: str) -> float:
    """Return the ``_count`` sample of a labelled histogram (0.0 if absent)."""
    if not prometheus_available():
        return 0.0
    for sample_family in metric.collect():
        for sample in sample_family.samples:
            if not sample.name.endswith("_count"):
                continue
            if all(sample.labels.get(k) == v for k, v in labels.items()):
                return float(sample.value)
    return 0.0


# ---------------------------------------------------------------------------
# Metric surface (works with or without prometheus_client)
# ---------------------------------------------------------------------------


def test_dispatch_overhead_and_run_outcomes_are_exported() -> None:
    # Cheap structural check: they must have ``.labels()`` (both real
    # metrics and the ``_NoopMetric`` fallback do).
    assert hasattr(DISPATCH_OVERHEAD, "labels")
    assert hasattr(RUN_OUTCOMES, "labels")


@pytest.mark.skipif(
    not prometheus_available(),
    reason="prometheus_client not installed; metric surface degrades to no-op",
)
def test_metric_names_and_label_contract() -> None:
    disp_family = next(iter(DISPATCH_OVERHEAD.collect()))
    assert disp_family.name == "cf_dispatch_overhead_seconds"
    assert disp_family.type == "histogram"

    run_family = next(iter(RUN_OUTCOMES.collect()))
    # prometheus_client strips ``_total`` from the family name.
    assert run_family.name == "cf_run_outcomes"
    assert run_family.type == "counter"


# ---------------------------------------------------------------------------
# Executor SLI wiring
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not prometheus_available(),
    reason="metric assertions require the real prometheus_client registry",
)
async def test_dispatch_overhead_observed_when_dispatched_at_set() -> None:
    before = _histogram_count(
        DISPATCH_OVERHEAD,
        service="runtime-worker",
        connector="echo",
        capability="run",
    )
    ex = Executor()
    # 10 ms in the past keeps the sample positive and small.
    dispatched = datetime.now(UTC) - timedelta(milliseconds=10)
    result = await ex.run_once(EchoPlugin(), _req(dispatched_at=dispatched))
    assert result.status == "ok"

    after = _histogram_count(
        DISPATCH_OVERHEAD,
        service="runtime-worker",
        connector="echo",
        capability="run",
    )
    assert after == before + 1.0


@pytest.mark.skipif(
    not prometheus_available(),
    reason="metric assertions require the real prometheus_client registry",
)
async def test_dispatch_overhead_skipped_when_dispatched_at_absent() -> None:
    before = _histogram_count(
        DISPATCH_OVERHEAD,
        service="runtime-worker",
        connector="echo",
        capability="run",
    )
    ex = Executor()
    result = await ex.run_once(EchoPlugin(), _req())  # no dispatched_at
    assert result.status == "ok"

    after = _histogram_count(
        DISPATCH_OVERHEAD,
        service="runtime-worker",
        connector="echo",
        capability="run",
    )
    assert after == before


@pytest.mark.skipif(
    not prometheus_available(),
    reason="metric assertions require the real prometheus_client registry",
)
async def test_dispatch_overhead_skipped_on_clock_skew() -> None:
    """A ``dispatched_at`` in the *future* would produce a negative sample.

    The executor must clamp that away rather than poison the histogram.
    """
    before = _histogram_count(
        DISPATCH_OVERHEAD,
        service="runtime-worker",
        connector="echo",
        capability="run",
    )
    ex = Executor()
    future = datetime.now(UTC) + timedelta(seconds=5)
    await ex.run_once(EchoPlugin(), _req(dispatched_at=future))

    after = _histogram_count(
        DISPATCH_OVERHEAD,
        service="runtime-worker",
        connector="echo",
        capability="run",
    )
    assert after == before, "negative-overhead sample must not be observed"


@pytest.mark.skipif(
    not prometheus_available(),
    reason="metric assertions require the real prometheus_client registry",
)
async def test_run_outcomes_ok_bucket_incremented_on_success() -> None:
    before = _counter_value(
        RUN_OUTCOMES,
        service="runtime-worker",
        connector="echo",
        capability="run",
        outcome="ok",
    )
    ex = Executor()
    result = await ex.run_once(EchoPlugin(), _req())
    assert result.status == "ok"

    after = _counter_value(
        RUN_OUTCOMES,
        service="runtime-worker",
        connector="echo",
        capability="run",
        outcome="ok",
    )
    assert after == before + 1.0


@pytest.mark.skipif(
    not prometheus_available(),
    reason="metric assertions require the real prometheus_client registry",
)
async def test_run_outcomes_external_bucket_on_retryable() -> None:
    """RetryableError is classified as ``external`` for SLO accounting."""
    before = _counter_value(
        RUN_OUTCOMES,
        service="runtime-worker",
        connector="echo",
        capability="run",
        outcome="external",
    )
    ex = Executor()
    result = await ex.run_once(RetryablePlugin(), _req())
    assert result.status == "retryable_error"

    after = _counter_value(
        RUN_OUTCOMES,
        service="runtime-worker",
        connector="echo",
        capability="run",
        outcome="external",
    )
    assert after == before + 1.0


@pytest.mark.skipif(
    not prometheus_available(),
    reason="metric assertions require the real prometheus_client registry",
)
async def test_run_outcomes_error_bucket_on_terminal() -> None:
    before = _counter_value(
        RUN_OUTCOMES,
        service="runtime-worker",
        connector="echo",
        capability="run",
        outcome="error",
    )
    ex = Executor()
    result = await ex.run_once(TerminalPlugin(), _req())
    assert result.status == "terminal_error"

    after = _counter_value(
        RUN_OUTCOMES,
        service="runtime-worker",
        connector="echo",
        capability="run",
        outcome="error",
    )
    assert after == before + 1.0
