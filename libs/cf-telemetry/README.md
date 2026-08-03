# cf-telemetry

Shared **tracing + metrics** shim for the connector framework.

The library is deliberately built so that:

- Every public function works whether or not OpenTelemetry / Prometheus
  are actually installed. Missing deps fall back to a no-op, so
  services can `import cf_telemetry` unconditionally.
- Trace context flows across process boundaries via W3C `traceparent`,
  and across `EventEnvelope` records via the existing `trace_id`
  field (`libs/cf-core/src/cf_core/events.py`).
- `/metrics` is a small ASGI sub-app that can be mounted on any FastAPI
  service; the metric names are stable across services so a single
  dashboard covers the whole stack.

## Public surface

```
from cf_telemetry import (
    configure,              # idempotent tracer + metrics init
    get_tracer,             # returns a real or no-op tracer
    current_trace_id,       # active span's trace id (hex) or None
    inject_traceparent,     # write traceparent into a mutable header dict
    extract_traceparent,    # read traceparent from an inbound header dict
    install_asgi_middleware,
    make_metrics_asgi_app,
    REQUESTS, LATENCY,      # shared counters/histograms
)
```

## Non-goals

- Log correlation, log shipping, and dashboards — deployment-time.
- Sampling policy — configured through OTel env vars, not code.
