"""Replay path: re-emit a DLQ envelope onto the runs topic.

A ``RunEmitter`` is the outbound abstraction. In production it wraps
an ``AIOKafkaProducer`` that writes to ``cf.runs.{connector}`` with
a header marking the replay origin. Tests inject ``in_memory_emitter``
which just records what would have been sent.

The replay increments the request's ``attempt`` counter and mints a
new ``run_id`` — the scheduler and executor already treat a new run_id
as a distinct unit of work, and the ``idempotency_key`` is preserved
so any target-system dedup logic still fires.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from runtime_worker import RunRequest


@dataclass(frozen=True, slots=True)
class ReplayTarget:
    """Where a replay was written: topic + headers.

    ``headers`` mirrors Kafka's headers list — a tuple of (name, bytes)
    pairs — so an in-memory emitter and an aiokafka producer look the
    same from the caller's perspective.
    """

    topic: str
    key: bytes
    value: bytes
    headers: tuple[tuple[str, bytes], ...]


@runtime_checkable
class RunEmitter(Protocol):
    """Outbound side of the replay path."""

    async def emit(self, request: RunRequest, *, replay_of: str) -> ReplayTarget:
        """Publish ``request`` to its runs topic with a ``replayed_from`` marker."""
        ...


# ---------------------------------------------------------------------------
# In-memory implementation (production Kafka version lives in ``consumer.py``)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class InMemoryEmitter:
    """Test emitter that captures every replay onto ``sent``."""

    sent: list[ReplayTarget] = field(default_factory=list)

    async def emit(self, request: RunRequest, *, replay_of: str) -> ReplayTarget:
        # Import lazily so the module stays free of runtime_worker.kafka
        # in environments that don't need serialisation helpers.
        from runtime_worker.kafka import encode_request, runs_topic

        target = ReplayTarget(
            topic=runs_topic(request.connector),
            key=request.run_id.encode("utf-8"),
            value=encode_request(request),
            headers=(
                ("cf-replayed-from", replay_of.encode("utf-8")),
                (
                    "cf-replayed-at",
                    datetime.now(UTC).isoformat().encode("utf-8"),
                ),
            ),
        )
        self.sent.append(target)
        return target


def in_memory_emitter() -> InMemoryEmitter:
    """Factory used by the app factory when no emitter is provided."""
    return InMemoryEmitter()


# ---------------------------------------------------------------------------
# Pure-function that mints the replayed request
# ---------------------------------------------------------------------------


def build_replay_request(original: RunRequest) -> RunRequest:
    """Return a fresh ``RunRequest`` derived from ``original``.

    - ``run_id`` is regenerated so the scheduler treats this as a new
      unit of work (dedup at the run-id level is elsewhere).
    - ``attempt`` is reset to 1 — from the runtime's perspective this
      is a manual, operator-initiated attempt, not part of the automatic
      retry loop for the previous run.
    - ``idempotency_key`` is preserved so target-system dedup still
      catches genuine duplicates.
    - ``dispatched_at`` is cleared so the scheduler stamps it fresh.
    """
    data = original.model_dump(mode="python")
    data["run_id"] = f"replay-{uuid.uuid4().hex[:16]}"
    data["attempt"] = 1
    data["dispatched_at"] = None
    return RunRequest.model_validate(data)


# ---------------------------------------------------------------------------
# cf_bus-backed emitter (Phase 7)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class BusEmitter:
    """``RunEmitter`` backed by any ``cf_bus.Bus`` implementation.

    Wire format matches the InMemoryEmitter above: the outbound envelope
    carries the encoded ``RunRequest`` as its payload, the run_id as
    ``msg_id`` (for JetStream dedup / Kafka key), and ``cf-replayed-from``
    / ``cf-replayed-at`` headers so downstream telemetry can distinguish
    replays from primary runs.
    """

    bus: "object"  # cf_bus.Bus — typed loose to keep the import optional

    async def emit(self, request: RunRequest, *, replay_of: str) -> ReplayTarget:
        from cf_bus import EventEnvelope
        from runtime_worker.kafka import encode_request, runs_topic

        subject = runs_topic(request.connector)
        value = encode_request(request)
        headers = {
            "cf-replayed-from": replay_of,
            "cf-replayed-at": datetime.now(UTC).isoformat(),
        }
        envelope = EventEnvelope(
            subject=subject,
            payload=value,
            msg_id=request.run_id,
            headers=headers,
        )
        await self.bus.publish(envelope)  # type: ignore[attr-defined]
        return ReplayTarget(
            topic=subject,
            key=request.run_id.encode("utf-8"),
            value=value,
            headers=tuple((k, v.encode("utf-8")) for k, v in headers.items()),
        )


__all__ = [
    "BusEmitter",
    "InMemoryEmitter",
    "ReplayTarget",
    "RunEmitter",
    "build_replay_request",
    "in_memory_emitter",
]
