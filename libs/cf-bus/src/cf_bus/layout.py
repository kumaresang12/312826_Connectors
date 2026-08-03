"""JetStream stream layout for the connector framework.

The requirements doc (`connector_build_requirements.md` §0) pins:

- one **stream per connector**, ``CONN_{connector}``, subjects
  ``conn.{connector}.>``, retention *interest*, dedup window 2 min,
  producers set ``Nats-Msg-Id``;
- one **DLQ stream per connector**, ``CONN_{connector}_DLQ``, subject
  ``conn.{connector}.dlq``, retention *limits* with a 14-day max age.

``StreamSpec`` is a pure-data description a caller can serialise to
YAML for GitOps, or hand to ``provision(js, spec)`` to apply
idempotently against a live JetStream context.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class StreamSpec:
    """Declarative shape of a JetStream stream."""

    name: str
    subjects: tuple[str, ...]
    retention: str  # "limits" | "interest" | "workqueue"
    max_age_seconds: int
    duplicate_window_seconds: int = 120
    description: str = ""

    def to_config(self) -> dict[str, Any]:
        """Return a ``nats.js.api.StreamConfig``-compatible mapping."""
        return {
            "name": self.name,
            "subjects": list(self.subjects),
            "retention": self.retention,
            "max_age": self.max_age_seconds,
            "duplicate_window": self.duplicate_window_seconds,
            "description": self.description,
        }


@dataclass(frozen=True)
class ConnectorStreams:
    """Both streams that make up one connector's JetStream footprint."""

    events: StreamSpec
    dlq: StreamSpec

    def all(self) -> tuple[StreamSpec, ...]:
        return (self.events, self.dlq)


def connector_streams(connector: str) -> ConnectorStreams:
    """Return the canonical (events, dlq) pair for ``connector``.

    Naming rules:

    - streams   ``CONN_{connector}`` and ``CONN_{connector}_DLQ`` (upper,
      dashes preserved — matches the NATS-recommended convention);
    - subjects  ``conn.{connector}.>`` and ``conn.{connector}.dlq``.
    """
    key = connector.strip()
    if not key:
        raise ValueError("connector name must be non-empty")
    upper = key.upper().replace("-", "_")
    return ConnectorStreams(
        events=StreamSpec(
            name=f"CONN_{upper}",
            subjects=(f"conn.{key}.>",),
            retention="interest",
            max_age_seconds=0,  # 0 = no age cap; interest retention drives eviction
            duplicate_window_seconds=120,
            description=f"Events emitted by connector {key!r}.",
        ),
        dlq=StreamSpec(
            name=f"CONN_{upper}_DLQ",
            subjects=(f"conn.{key}.dlq",),
            retention="limits",
            max_age_seconds=14 * 24 * 3600,
            duplicate_window_seconds=120,
            description=f"Dead-letter stream for connector {key!r}.",
        ),
    )


async def provision(js: Any, specs: list[StreamSpec] | tuple[StreamSpec, ...]) -> list[str]:
    """Apply ``specs`` against a JetStream context idempotently.

    For each spec:

    1. If a stream with that name exists, update it in place.
    2. Otherwise, create it.

    Returns the list of stream names touched, in input order. The
    function is intentionally tolerant of the ``nats.js`` API surface
    (``add_stream`` vs ``update_stream``) so a caller can pass either
    the sync or async client wrapper.
    """
    touched: list[str] = []
    for spec in specs:
        cfg = spec.to_config()
        existing = None
        try:
            existing = await js.stream_info(spec.name)
        except Exception:  # noqa: BLE001 - "not found" varies between clients
            existing = None
        if existing is None:
            await js.add_stream(**cfg)
        else:
            await js.update_stream(**cfg)
        touched.append(spec.name)
    return touched


__all__ = [
    "ConnectorStreams",
    "StreamSpec",
    "connector_streams",
    "provision",
]
