"""Tracing surface.

Uses OpenTelemetry when available; otherwise falls back to a no-op
tracer whose spans behave like `cf_sdk.telemetry.NullSpan`. Public
symbols never raise on a missing dep.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator

from cf_telemetry._optional import try_import_otel


# ---------------------------------------------------------------------------
# No-op fallback
# ---------------------------------------------------------------------------


class _NoopSpan:
    """Structural match for `cf_sdk.telemetry.Span`; records nothing."""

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


class _NoopTracer:
    """`start_as_current_span` returns a context-managed `_NoopSpan`."""

    @contextmanager
    def start_as_current_span(
        self, name: str, attributes: dict[str, Any] | None = None
    ) -> Iterator[_NoopSpan]:
        span = _NoopSpan()
        if attributes:
            for k, v in attributes.items():
                span.set_attribute(k, v)
        yield span


# ---------------------------------------------------------------------------
# Real OTel tracer wrapper (only used when OTel is installed)
# ---------------------------------------------------------------------------


class _OTelTracerAdapter:
    """Wraps an `opentelemetry.trace.Tracer` in our tiny surface.

    We do this rather than returning the raw OTel tracer so callers
    have a single, stable API regardless of whether OTel is present.
    """

    def __init__(self, otel_tracer: Any) -> None:
        self._tracer = otel_tracer

    @contextmanager
    def start_as_current_span(
        self, name: str, attributes: dict[str, Any] | None = None
    ) -> Iterator[Any]:
        with self._tracer.start_as_current_span(name, attributes=attributes) as span:
            yield span


# ---------------------------------------------------------------------------
# Global state
# ---------------------------------------------------------------------------


_configured: bool = False
_service_name: str = "cf-service"
_otel: dict[str, Any] | None = None


def configure(
    service_name: str,
    *,
    otlp_endpoint: str | None = None,
    resource_attrs: dict[str, str] | None = None,
) -> None:
    """Idempotent global tracer init.

    Safe to call from every service's app factory:
    - When OTel isn't installed, this only records the service name so
      the no-op tracer can report it (via `current_trace_id()` returning
      `None`, etc.).
    - When OTel is installed, this builds a `TracerProvider` and wires
      the OTLP HTTP exporter if `otlp_endpoint` (or env
      `OTEL_EXPORTER_OTLP_ENDPOINT`) is set. Subsequent calls are
      no-ops so tests can drive the factory repeatedly.
    """

    global _configured, _service_name, _otel

    _service_name = service_name
    if _configured:
        return

    _otel = try_import_otel()
    if _otel is None:
        _configured = True
        return

    trace = _otel["trace"]
    TracerProvider = _otel.get("TracerProvider")
    Resource = _otel.get("Resource")
    BatchSpanProcessor = _otel.get("BatchSpanProcessor")
    OTLPSpanExporter = _otel.get("OTLPSpanExporter")

    if TracerProvider is None or Resource is None:
        # API-only install (rare); we can still emit spans in-process
        # but there's no exporter pipeline.
        _configured = True
        return

    resource = Resource.create(
        {"service.name": service_name, **(resource_attrs or {})}
    )
    provider = TracerProvider(resource=resource)

    endpoint = otlp_endpoint or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if endpoint and BatchSpanProcessor is not None and OTLPSpanExporter is not None:
        exporter = OTLPSpanExporter(endpoint=endpoint)
        provider.add_span_processor(BatchSpanProcessor(exporter))

    trace.set_tracer_provider(provider)
    _configured = True


def _real_tracer_or_none(name: str) -> Any | None:
    if _otel is None:
        return None
    return _otel["trace"].get_tracer(name)


def get_tracer(name: str) -> Any:
    """Return an adapter with `start_as_current_span(name, attrs)`.

    The adapter's spans satisfy `cf_sdk.telemetry.Span` structurally,
    so the return type is deliberately `Any` — callers get a real OTel
    span object when OTel is loaded, and `_NoopSpan` otherwise.
    """

    real = _real_tracer_or_none(name)
    if real is None:
        return _NoopTracer()
    return _OTelTracerAdapter(real)


def current_trace_id() -> str | None:
    """Return the active span's trace id as a lowercase hex string, or `None`."""

    if _otel is None:
        return None
    trace = _otel["trace"]
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if not ctx or not getattr(ctx, "is_valid", False):
        return None
    # 128-bit trace id -> 32 hex chars, zero-padded.
    return format(ctx.trace_id, "032x")


# ---------------------------------------------------------------------------
# W3C traceparent propagation
# ---------------------------------------------------------------------------


def inject_traceparent(headers: dict[str, str]) -> dict[str, str]:
    """Write the active trace context into `headers` (in place).

    Returns `headers` for chaining. No-op when OTel is missing or
    there's no active span.
    """

    if _otel is None:
        return headers
    Propagator = _otel.get("TraceContextTextMapPropagator")
    if Propagator is None:
        return headers
    Propagator().inject(headers)
    return headers


def extract_traceparent(headers: dict[str, str]) -> Any:
    """Return an OTel `Context` extracted from `headers`.

    Callers pass this into `tracer.start_as_current_span(..., context=ctx)`.
    When OTel is missing this returns `None`, which our no-op tracer
    ignores.
    """

    if _otel is None:
        return None
    Propagator = _otel.get("TraceContextTextMapPropagator")
    if Propagator is None:
        return None
    return Propagator().extract(headers)


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def _reset_for_tests() -> None:
    """Drop the cached configuration state so tests can re-configure."""

    global _configured, _otel
    _configured = False
    _otel = None


__all__ = [
    "configure",
    "current_trace_id",
    "extract_traceparent",
    "get_tracer",
    "inject_traceparent",
]
