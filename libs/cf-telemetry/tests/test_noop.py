"""Tests for the cf-telemetry no-op path (OTel / Prometheus not required)."""

from __future__ import annotations

import pytest

from cf_telemetry import (
    configure,
    current_trace_id,
    extract_traceparent,
    get_tracer,
    inject_traceparent,
    make_metrics_asgi_app,
    prometheus_available,
)
from cf_telemetry.tracing import _reset_for_tests


@pytest.fixture(autouse=True)
def _fresh_tracing() -> None:
    _reset_for_tests()


def test_configure_is_idempotent_without_otel() -> None:
    configure("cf-test")
    configure("cf-test")  # second call must not raise
    # No OTel installed in the test env -> no active trace.
    assert current_trace_id() is None


def test_noop_tracer_yields_usable_span() -> None:
    configure("cf-test")
    tracer = get_tracer("cf-test")
    with tracer.start_as_current_span("op", attributes={"foo": "bar"}) as span:
        span.set_attribute("k", "v")
        span.add_event("did-a-thing", {"n": 1})
        # `set_attribute` on the noop span records into `.attributes`.
        assert getattr(span, "attributes", None) is not None
        assert span.attributes["foo"] == "bar"
        assert span.attributes["k"] == "v"


def test_inject_and_extract_traceparent_are_no_ops_without_otel() -> None:
    headers: dict[str, str] = {}
    inject_traceparent(headers)
    # Nothing to inject when OTel isn't installed.
    assert headers == {}

    # Extracting from an empty header dict returns None (or falsy).
    ctx = extract_traceparent({})
    assert ctx is None


def test_metrics_module_degrades_when_prometheus_missing() -> None:
    # `prometheus_client` isn't a required dep; the fallback returns
    # the sentinel `NoopMetric` and the ASGI app factory returns None.
    from cf_telemetry import REQUESTS

    # Should never raise regardless of whether Prometheus is installed.
    REQUESTS.labels("cf-test", "GET", "/x", "200").inc()

    if not prometheus_available():
        assert make_metrics_asgi_app() is None
    else:
        # If someone has the extra installed locally, at least sanity check.
        assert make_metrics_asgi_app() is not None
