"""Detect optional dependencies without importing them at module load.

`try_import_otel()` and `try_import_prometheus()` return `None` when
the extra isn't installed so callers can pick their fallback without
raising.
"""

from __future__ import annotations

from typing import Any


def try_import_otel() -> dict[str, Any] | None:
    """Return a bag of OpenTelemetry symbols, or `None` if OTel is absent.

    The keys returned:
    - `trace` — `opentelemetry.trace` module
    - `TracerProvider` — SDK class (may be `None` if only the API is installed)
    - `Resource` — SDK Resource class (may be `None`)
    - `BatchSpanProcessor` — SDK class (may be `None`)
    - `OTLPSpanExporter` — HTTP exporter class (may be `None`)
    - `TraceContextTextMapPropagator` — W3C propagator (may be `None`)
    """

    try:
        from opentelemetry import trace  # type: ignore[import-not-found]
    except Exception:
        return None

    out: dict[str, Any] = {"trace": trace}

    try:
        from opentelemetry.sdk.resources import Resource  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace import TracerProvider  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace.export import BatchSpanProcessor  # type: ignore[import-not-found]

        out["Resource"] = Resource
        out["TracerProvider"] = TracerProvider
        out["BatchSpanProcessor"] = BatchSpanProcessor
    except Exception:
        out["Resource"] = None
        out["TracerProvider"] = None
        out["BatchSpanProcessor"] = None

    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[import-not-found]
            OTLPSpanExporter,
        )

        out["OTLPSpanExporter"] = OTLPSpanExporter
    except Exception:
        out["OTLPSpanExporter"] = None

    try:
        from opentelemetry.trace.propagation.tracecontext import (  # type: ignore[import-not-found]
            TraceContextTextMapPropagator,
        )

        out["TraceContextTextMapPropagator"] = TraceContextTextMapPropagator
    except Exception:
        out["TraceContextTextMapPropagator"] = None

    return out


def try_import_prometheus() -> Any | None:
    """Return the `prometheus_client` module, or `None` if absent."""

    try:
        import prometheus_client  # type: ignore[import-not-found]
    except Exception:
        return None
    return prometheus_client
