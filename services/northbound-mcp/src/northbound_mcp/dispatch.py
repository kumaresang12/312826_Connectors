"""Dispatch abstraction for MCP tool calls.

``Dispatcher.dispatch`` accepts a validated ``RunRequest`` and returns
a ``DispatchResult`` describing the outcome. In production this wraps
the same in-process bus (or scheduler HTTP endpoint) that
``northbound-rest`` uses; tests use ``InMemoryDispatcher`` which just
records the request and returns a canned result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from runtime_worker import RunRequest


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """What the dispatcher hands back to the MCP layer.

    ``ok`` mirrors JSON-RPC success semantics — a ``False`` here maps
    to a ``TOOL_DISPATCH_FAILED`` JSON-RPC error, not an HTTP 5xx.
    """

    ok: bool
    run_id: str
    records: tuple[dict[str, Any], ...] = ()
    error_type: str | None = None
    error_message: str | None = None


@runtime_checkable
class Dispatcher(Protocol):
    async def dispatch(self, request: RunRequest) -> DispatchResult: ...


@dataclass(slots=True)
class InMemoryDispatcher:
    """Deterministic dispatcher for tests.

    ``responder`` is a callable that maps a ``RunRequest`` to a
    ``DispatchResult``, so a test can script a success, a failure,
    or a specific record set. Defaults to a trivial "echo" that
    always succeeds and returns the request's input as one record.
    """

    responder: Any = None  # Callable[[RunRequest], DispatchResult] | None
    calls: list[RunRequest] = field(default_factory=list)

    async def dispatch(self, request: RunRequest) -> DispatchResult:
        self.calls.append(request)
        if self.responder is not None:
            return self.responder(request)
        return DispatchResult(
            ok=True,
            run_id=request.run_id,
            records=({"echo": request.input},),
        )


__all__ = ["Dispatcher", "DispatchResult", "InMemoryDispatcher"]
