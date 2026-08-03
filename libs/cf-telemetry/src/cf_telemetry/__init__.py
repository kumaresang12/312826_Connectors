"""Shared telemetry surface for the connector framework.

Import this in every service's app factory; missing OTel / Prometheus
extras degrade gracefully to no-ops so the framework stays usable in
offline / minimal installs.
"""

from cf_telemetry.metrics import (
    CAPABILITY_LATENCY,
    CAPABILITY_RUNS,
    DISPATCH_OVERHEAD,
    EVENTS_CONSUMED,
    EVENTS_PUBLISHED,
    KAFKA_CONSUMER_LAG,
    LATENCY,
    QUOTA_CAPACITY,
    QUOTA_TOKENS,
    REQUESTS,
    RUN_OUTCOMES,
    VAULT_LEASE_COUNT,
    VAULT_LEASE_TTL,
    VAULT_MINT_FAILURES,
    WEBHOOK_DELIVERIES,
    make_metrics_asgi_app,
    prometheus_available,
    )
from cf_telemetry.middleware import TelemetryMiddleware, install_asgi_middleware
from cf_telemetry.tracing import (
    configure,
    current_trace_id,
    extract_traceparent,
    get_tracer,
    inject_traceparent,
)

__all__ = [
    "CAPABILITY_LATENCY",
    "CAPABILITY_RUNS",
    "DISPATCH_OVERHEAD",
    "EVENTS_CONSUMED",
    "EVENTS_PUBLISHED",
    "KAFKA_CONSUMER_LAG",
    "LATENCY",
    "QUOTA_CAPACITY",
    "QUOTA_TOKENS",
    "REQUESTS",
    "RUN_OUTCOMES",
    "TelemetryMiddleware",
    "VAULT_LEASE_COUNT",
    "VAULT_LEASE_TTL",
    "VAULT_MINT_FAILURES",
    "WEBHOOK_DELIVERIES",
    "configure",
    "current_trace_id",
    "extract_traceparent",
    "get_tracer",
    "inject_traceparent",
    "install_asgi_middleware",
    "make_metrics_asgi_app",
    "prometheus_available",
]
