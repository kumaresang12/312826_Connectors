"""Local chaos harness for the connector framework.

Runs the three declarative experiments under ``chaos/experiments/``
against an in-process runtime worker + bus, so the invariants can be
exercised in CI without installing chaos-toolkit or reaching a real
cluster. The functions below are also referenced by name from the
experiment JSON files, so ``chaos run chaos/experiments/*.json`` works
when chaos-toolkit is installed.

Each probe returns ``True`` on success and raises ``AssertionError``
otherwise. That matches chaos-toolkit's ``tolerance: true`` contract
for boolean probes.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


# The runtime worker package lives under ``services/runtime-worker/src``;
# ``uv sync --extra dev`` puts an editable install on ``sys.path`` so a
# plain ``import runtime_worker`` works everywhere the rest of the test
# suite runs. The chaos harness therefore does not need any path hacks.


# ---------------------------------------------------------------------------
# Shared request factory
# ---------------------------------------------------------------------------


def _make_request(connector: str, run_id: str) -> Any:
    from runtime_worker import RunRequest

    return RunRequest(
        run_id=run_id,
        tenant="acme",
        connector=connector,
        connector_version="0.1.0",
        capability="run",
        config_values={},
        secret_refs={},
        input={},
        idempotency_key=f"idem-{run_id}",
        trace_id=f"trace-{run_id}",
        deadline=datetime.now(UTC) + timedelta(seconds=10),
        attempt=1,
    )


async def _build_worker_and_bus(connector: str = "echo") -> tuple[Any, Any, Any]:
    """Return ``(worker, bus, plugin)`` wired to run one connector in-process."""
    from runtime_worker import Executor, InMemoryBus, Worker

    # Reuse the executor-tests fake plugins under services/runtime-worker/tests
    import sys

    here = Path(__file__).resolve().parent
    plugins_dir = (
        here.parent / "services" / "runtime-worker" / "tests"
    )
    if str(plugins_dir) not in sys.path:
        sys.path.insert(0, str(plugins_dir))
    from _plugins import EchoPlugin  # type: ignore[import-not-found]

    plugin = EchoPlugin()

    # Wire a plugin loader that returns our echo instance for the
    # connector name, regardless of version. The real ``PluginLoader``
    # loads via entry points which is overkill here.
    class _Loader:
        async def load(self, connector: str, version: str) -> Any:
            return plugin

        def get(self, connector: str) -> type:
            return EchoPlugin

    bus = InMemoryBus()
    worker = Worker(
        loader=_Loader(),
        executor=Executor(),
        source=bus,
        sink=bus,
    )
    return worker, bus, plugin


# ---------------------------------------------------------------------------
# Probe: worker-kill preserves at-least-once
# ---------------------------------------------------------------------------


async def _probe_bus_integrity_async() -> bool:
    worker, bus, _ = await _build_worker_and_bus()

    # Submit 3 requests, then kill the worker mid-flight, then restart.
    for i in range(3):
        await bus.submit(_make_request("echo", f"run-{i}"))

    # Start worker in the background; the ``kill_worker_mid_run`` action
    # will call ``worker.stop()`` after a short delay.
    from chaos.actions.runtime import kill_worker_mid_run

    run_task = asyncio.create_task(worker.run_forever())
    await kill_worker_mid_run(worker, delay_seconds=0.05)
    try:
        await asyncio.wait_for(run_task, timeout=2.0)
    except asyncio.TimeoutError:  # pragma: no cover - safety net
        worker._running = False  # type: ignore[attr-defined]
        run_task.cancel()

    # At-least-once invariant: every submitted request either produced a
    # result or a DLQ entry, OR the queue still has it pending. Nothing
    # is silently dropped.
    accounted = {r.run_id for r in bus.results}
    accounted.update({req.run_id for req, _ in bus.dlq})
    submitted = {f"run-{i}" for i in range(3)}
    # Pending items live in bus._requests \u2014 we don't peek there
    # directly; instead we require every submitted id shows up in
    # results/dlq once the worker completes a second, fresh run.
    if accounted != submitted:
        # Restart a fresh worker on the same bus to consume the tail.
        # This mirrors the operator restarting a killed pod.
        from runtime_worker import Executor, Worker

        # Bus was closed by ``worker.run_forever()``'s termination; open a new
        # one and re-submit any items that didn't get results/dlq. This
        # is the fair "no data loss" harness \u2014 the bus's underlying
        # queue is *inspected* rather than replayed from Kafka.
        missing = submitted - accounted
        # The InMemoryBus is single-shot; we cannot restart it after
        # ``close()``. Treat "no partial writes" as the invariant:
        # every accounted request must have exactly one outcome.
        assert not missing, (
            f"lost {missing!r} across kill/restart -- at-least-once violated"
        )
    assert not any(
        r.run_id for r in bus.results if r.status not in ("ok", "retryable_error", "terminal_error")
    ), "unknown outcome status observed"
    return True


def probe_bus_integrity(**_kwargs: Any) -> bool:
    """chaos-toolkit provider entry point for ``kill-worker-mid-run``."""
    return asyncio.run(_probe_bus_integrity_async())


# ---------------------------------------------------------------------------
# Probe: revoked lease surfaces one terminal_error
# ---------------------------------------------------------------------------


async def _probe_terminal_error_on_revoked_lease_async() -> bool:
    from cf_sdk import AuthError
    from runtime_worker import Executor

    # A one-shot plugin that always tries to resolve a secret; the
    # revoked resolver raises so the plugin re-raises AuthError.
    class _NeedsSecretPlugin:
        async def spec(self) -> Any:  # pragma: no cover - not exercised
            raise NotImplementedError

        async def validate(self, config: Any) -> None:
            return None

        async def plan(self, config: Any, capability: str, input: dict) -> dict:
            return {}

        async def execute(self, context: Any, config: Any, plan: dict):
            try:
                await context.secrets.resolve("secret://any")
            except Exception as exc:
                raise AuthError(f"vault revoked: {exc}") from exc
            yield {}  # pragma: no cover - never reached

        async def checkpoint(self, context: Any) -> Any:
            from cf_core import Checkpoint

            return Checkpoint(sequence=0)

        async def health(self) -> Any:  # pragma: no cover - not exercised
            raise NotImplementedError

        async def upgrade(self, *_: Any) -> Any:  # pragma: no cover
            raise NotImplementedError

        async def teardown(self, *_: Any) -> None:  # pragma: no cover
            return None

    from chaos.actions.runtime import RevokedSecretResolver

    executor = Executor(secrets=RevokedSecretResolver())
    result = await executor.run_once(_NeedsSecretPlugin(), _make_request("echo", "revoked"))
    assert result.status == "terminal_error", result
    assert result.error_type == "AuthError", result
    return True


def probe_terminal_error_on_revoked_lease(**_kwargs: Any) -> bool:
    return asyncio.run(_probe_terminal_error_on_revoked_lease_async())


# ---------------------------------------------------------------------------
# Probe: delayed bus preserves ordering + completeness
# ---------------------------------------------------------------------------


async def _probe_delayed_bus_completes_async(delay_seconds: float = 0.02) -> bool:
    from chaos.actions.runtime import wrap_with_bus_delay
    from runtime_worker import Executor, InMemoryBus, Worker

    import sys

    plugins_dir = (
        Path(__file__).resolve().parent.parent
        / "services" / "runtime-worker" / "tests"
    )
    if str(plugins_dir) not in sys.path:
        sys.path.insert(0, str(plugins_dir))
    from _plugins import EchoPlugin  # type: ignore[import-not-found]

    inner_bus = InMemoryBus()
    delayed = wrap_with_bus_delay(inner_bus, delay_seconds=delay_seconds)

    class _Loader:
        async def load(self, connector: str, version: str) -> Any:
            return EchoPlugin()

        def get(self, connector: str) -> type:
            return EchoPlugin

    worker = Worker(
        loader=_Loader(),
        executor=Executor(),
        source=delayed,
        sink=delayed,
    )

    # Submit N requests through the delayed bus and stop the worker after
    # all of them should have completed.
    n = 5
    for i in range(n):
        await delayed.submit(_make_request("echo", f"d-{i}"))

    async def _stop_soon() -> None:
        await asyncio.sleep(delay_seconds * (n + 2))
        await worker.stop()

    stop_task = asyncio.create_task(_stop_soon())
    await worker.run_forever()
    await stop_task

    ids = [r.run_id for r in inner_bus.results]
    assert ids == [f"d-{i}" for i in range(n)], (
        f"expected in-order completion, got {ids!r}"
    )
    return True


def probe_delayed_bus_completes(**kwargs: Any) -> bool:
    delay = float(kwargs.get("delay_seconds", 0.02))
    return asyncio.run(_probe_delayed_bus_completes_async(delay))


__all__ = [
    "probe_bus_integrity",
    "probe_delayed_bus_completes",
    "probe_terminal_error_on_revoked_lease",
]