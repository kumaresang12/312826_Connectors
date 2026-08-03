"""Chaos action library for the connector framework.

Every function in this module is designed to be invoked either

* declaratively via a chaos-toolkit ``experiment.json`` under
  ``chaos/experiments/`` (using this module's dotted path in the
  ``provider`` block), or
* directly from Python (tests + ``chaos/harness.py``) so the invariants
  can be exercised without installing chaos-toolkit or reaching a real
  cluster.

The actions operate on **in-process** substitutes for the platform's
dependencies (workers, secret resolvers, buses). Cluster-native
adapters (KubernetesWorkerKiller, VaultLeaseRevoker, KafkaDelayInjector)
plug into the same shape and are wired by an environment overlay; they
are out of scope for this repo but the interfaces they must satisfy
live here.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any


# ---------------------------------------------------------------------------
# Worker fault injection
# ---------------------------------------------------------------------------


async def kill_worker_mid_run(
    worker: Any, *, delay_seconds: float = 0.05
) -> dict[str, Any]:
    """Simulate a worker being killed while a run is in flight.

    Schedules ``worker.stop()`` after ``delay_seconds``; the caller
    submits work through the bus BEFORE invoking this action so the
    stop happens with in-flight requests. The check probe compares the
    bus's ``dlq`` and ``results`` state pre/post to confirm at-least-once
    semantics: every submitted request is either in ``results`` or
    still pending on the bus (available for a restarted worker to pick
    up), never lost.
    """
    async def _fire() -> None:
        await asyncio.sleep(delay_seconds)
        await worker.stop()

    task = asyncio.create_task(_fire())
    return {
        "action": "kill_worker_mid_run",
        "delay_seconds": delay_seconds,
        "task_pending": not task.done(),
    }


# ---------------------------------------------------------------------------
# Secret / lease revocation
# ---------------------------------------------------------------------------


class RevokedSecretResolver:
    """A ``SecretResolver`` that raises on every lookup.

    Used to simulate a Vault lease revocation mid-run. Wire this in
    place of the real resolver via the executor's ``secrets=`` kwarg
    when running the ``revoke-vault-lease`` experiment.
    """

    async def resolve(self, ref: Any) -> str:
        raise RuntimeError(
            f"vault lease revoked for secret ref {getattr(ref, 'uri', ref)!r}"
        )


def revoke_vault_lease(resolver_target: dict[str, Any]) -> dict[str, Any]:
    """Swap the secret resolver on a shared dict-like target.

    ``resolver_target`` is a mutable mapping whose ``resolver`` entry we
    replace with :class:`RevokedSecretResolver`. The subsequent
    ``check`` probe asserts the worker's next run surfaces a
    ``TerminalError`` (auth failure) rather than an unhandled exception.
    """
    resolver_target["resolver"] = RevokedSecretResolver()
    return {"action": "revoke_vault_lease", "resolver_type": "RevokedSecretResolver"}


# ---------------------------------------------------------------------------
# Bus / broker latency injection
# ---------------------------------------------------------------------------


class DelayedBus:
    """Wraps a bus/sink and adds a fixed asynchronous delay per publish.

    Used to simulate Kafka broker latency. The wrapper is intentionally
    thin: it does not buffer or reorder, so the experiment isolates the
    effect of *latency* from that of *loss* or *reordering* (separate
    experiments).
    """

    __slots__ = ("_delay", "_inner")

    def __init__(self, inner: Any, *, delay_seconds: float) -> None:
        if delay_seconds < 0:
            raise ValueError("delay_seconds must be non-negative")
        self._inner = inner
        self._delay = float(delay_seconds)

    async def submit(self, request: Any) -> None:
        await asyncio.sleep(self._delay)
        await self._inner.submit(request)

    async def emit_result(self, result: Any) -> None:
        await asyncio.sleep(self._delay)
        await self._inner.emit_result(result)

    async def emit_dlq(self, request: Any, result: Any) -> None:
        await asyncio.sleep(self._delay)
        await self._inner.emit_dlq(request, result)

    async def stream(self):  # type: ignore[no-untyped-def]
        async for msg in self._inner.stream():
            await asyncio.sleep(self._delay)
            yield msg

    async def close(self) -> None:
        await self._inner.close()


def wrap_with_bus_delay(bus: Any, *, delay_seconds: float = 0.1) -> DelayedBus:
    """Return a :class:`DelayedBus` around ``bus`` with the given delay."""
    return DelayedBus(bus, delay_seconds=delay_seconds)


# ---------------------------------------------------------------------------
# Randomised jitter helper (used by multiple experiments)
# ---------------------------------------------------------------------------


def jittered_seconds(base: float, *, jitter: float = 0.25) -> float:
    """Return ``base * (1 +/- jitter)`` -- handy for chaos schedulers.

    Deterministic under the ``random`` seed set by chaos-toolkit's
    top-level configuration, so experiments remain reproducible.
    """
    if jitter < 0 or jitter > 1:
        raise ValueError("jitter must be in [0, 1]")
    factor = 1.0 + random.uniform(-jitter, jitter)
    return max(0.0, base * factor)


__all__ = [
    "DelayedBus",
    "RevokedSecretResolver",
    "jittered_seconds",
    "kill_worker_mid_run",
    "revoke_vault_lease",
    "wrap_with_bus_delay",
]
