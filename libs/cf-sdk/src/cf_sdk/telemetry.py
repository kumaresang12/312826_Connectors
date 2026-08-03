"""Span protocol and no-op implementation.

We do NOT import `opentelemetry` here — the SDK must stay installable
without it. Instead we define a narrow Protocol that OpenTelemetry's
`Span` class satisfies structurally, so the runtime can hand connectors
either a real span or the `NullSpan` fallback with no branching in
connector code.

The protocol covers just enough of the OTel API to be useful:
- `set_attribute(key, value)`
- `add_event(name, attributes=...)`
- `record_exception(exc)`

Anything richer (span kinds, links, context propagation) stays in the
runtime — connectors don't need it.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class Span(Protocol):
    """The subset of `opentelemetry.trace.Span` connectors are allowed to use."""

    def set_attribute(self, key: str, value: Any) -> None:  # pragma: no cover - protocol
        ...

    def add_event(
        self,
        name: str,
        attributes: dict[str, Any] | None = None,
    ) -> None:  # pragma: no cover - protocol
        ...

    def record_exception(self, exception: BaseException) -> None:  # pragma: no cover - protocol
        ...


class NullSpan:
    """A span that records everything to /dev/null.

    Used when the runtime hands a connector a `RunContext` without an
    active tracing span (local runs, unit tests, dry-run modes).
    Attribute and event calls are silently dropped; recorded exceptions
    are kept on the instance so tests can assert on them.
    """

    __slots__ = ("attributes", "events", "exceptions")

    def __init__(self) -> None:
        self.attributes: dict[str, Any] = {}
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.exceptions: list[BaseException] = []

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def add_event(self, name: str, attributes: dict[str, Any] | None = None) -> None:
        self.events.append((name, dict(attributes or {})))

    def record_exception(self, exception: BaseException) -> None:
        self.exceptions.append(exception)


__all__ = ["NullSpan", "Span"]
