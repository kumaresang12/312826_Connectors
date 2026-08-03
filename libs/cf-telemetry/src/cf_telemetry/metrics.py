"""Prometheus metrics with a graceful no-op fallback.

We expose a small stable set of counters/histograms shared across every
service so a single dashboard covers the whole stack. Each metric has a
`service` label so per-service views are still available.
"""

from __future__ import annotations

from typing import Any

from cf_telemetry._optional import try_import_prometheus

_prom = try_import_prometheus()


# ---------------------------------------------------------------------------
# No-op fallback (used when `prometheus_client` isn't installed)
# ---------------------------------------------------------------------------


class _NoopMetric:
    def labels(self, *args: Any, **kwargs: Any) -> _NoopMetric:
        return self

    def inc(self, amount: float = 1.0) -> None:
        return None

    def observe(self, value: float) -> None:
        return None

    def set(self, value: float) -> None:
        return None


# ---------------------------------------------------------------------------
# Metric factories
# ---------------------------------------------------------------------------


def _counter(name: str, doc: str, labelnames: tuple[str, ...]) -> Any:
    if _prom is None:
        return _NoopMetric()
    return _prom.Counter(name, doc, labelnames=labelnames)


def _histogram(name: str, doc: str, labelnames: tuple[str, ...]) -> Any:
    if _prom is None:
        return _NoopMetric()
    return _prom.Histogram(name, doc, labelnames=labelnames)


def _gauge(name: str, doc: str, labelnames: tuple[str, ...]) -> Any:
    if _prom is None:
        return _NoopMetric()
    return _prom.Gauge(name, doc, labelnames=labelnames)


# ---------------------------------------------------------------------------
# Shared metrics (import-time singletons)
# ---------------------------------------------------------------------------

# HTTP request-level metrics for FastAPI-based services.
REQUESTS = _counter(
    "cf_http_requests_total",
    "Total HTTP requests handled, labelled by service, method, route, status.",
    ("service", "method", "route", "status"),
)

LATENCY = _histogram(
    "cf_http_request_duration_seconds",
    "HTTP request latency in seconds, labelled by service, method, route.",
    ("service", "method", "route"),
)

# EventBus / webhook fan-out counters, shared by publishers and consumers.
EVENTS_PUBLISHED = _counter(
    "cf_events_published_total",
    "EventEnvelope records published to the bus.",
    ("service", "topic"),
)

EVENTS_CONSUMED = _counter(
    "cf_events_consumed_total",
    "EventEnvelope records consumed off the bus.",
    ("service", "topic", "outcome"),  # outcome=ok|error
)

WEBHOOK_DELIVERIES = _counter(
    "cf_webhook_deliveries_total",
    "Webhook delivery attempts (each row is one HTTP POST).",
    ("service", "outcome"),  # outcome=ok|retry|dead
)

# Runtime-worker capability-run metrics.
CAPABILITY_RUNS = _counter(
    "cf_capability_runs_total",
    "Capability runs handled by runtime-worker.",
    ("service", "connector", "capability", "outcome"),  # outcome=ok|error|timeout
)

CAPABILITY_LATENCY = _histogram(
    "cf_capability_run_duration_seconds",
    "Capability run duration in seconds.",
    ("service", "connector", "capability"),
)

# ---------------------------------------------------------------------------
# SLI primitives (Phase 5.1)
#
# These back the platform SLOs declared in ``deploy/prometheus/``:
#
#   * Runtime dispatch overhead: p99 < 50 ms.
#     ``DISPATCH_OVERHEAD`` measures the time between the scheduler emitting
#     a run command and the worker starting the connector call — pure
#     platform overhead, excluding connector work itself.
#
#   * End-to-end run success rate: >= 99.5 % excluding external-system
#     failures. ``RUN_OUTCOMES`` is a counter with an ``outcome`` label
#     (``ok`` | ``error`` | ``external``); the alerting rules exclude the
#     ``external`` bucket so upstream/target outages don't burn our budget.
# ---------------------------------------------------------------------------

DISPATCH_OVERHEAD = _histogram(
    "cf_dispatch_overhead_seconds",
    "Time from scheduler dispatch to worker starting the connector call.",
    ("service", "connector", "capability"),
)

RUN_OUTCOMES = _counter(
    "cf_run_outcomes_total",
    "End-to-end run outcomes; 'external' failures are excluded from SLO math.",
    ("service", "connector", "capability", "outcome"),  # ok|error|external
)

# ---------------------------------------------------------------------------
# Autoscaling primitives (Phase 5.2)
#
# Declared here so every downstream (scheduler, worker, northbound)
# reports them with the same name and label contract. The KEDA
# ScaledObject in ``deploy/keda/`` scrapes them.
#
#   * ``cf_scheduler_quota_tokens``     - current tokens in the bucket.
#   * ``cf_scheduler_quota_capacity``   - configured capacity (constant).
#   * ``cf_kafka_consumer_lag``         - unread messages per consumer
#     group / topic / partition. Emitted by the worker's Kafka source.
# ---------------------------------------------------------------------------

QUOTA_TOKENS = _gauge(
    "cf_scheduler_quota_tokens",
    "Tokens currently available in the scheduler's rate-limit bucket.",
    ("service", "tenant", "connector"),
)

QUOTA_CAPACITY = _gauge(
    "cf_scheduler_quota_capacity",
    "Configured token-bucket capacity for the (tenant, connector) pair.",
    ("service", "tenant", "connector"),
)

KAFKA_CONSUMER_LAG = _gauge(
    "cf_kafka_consumer_lag",
    "Unread messages per Kafka consumer group / topic / partition.",
    ("service", "group", "topic", "partition"),
)

# ---------------------------------------------------------------------------
# Auth broker / Vault lease lifecycle (Phase 10)
#
# The `BrokerBackedSecretResolver` in `cf-auth` reports mint / renew /
# revoke events through these instruments so operators can chart lease
# TTL distributions and detect a Vault lease storm before it drains
# the runtime plane.
#
#   * ``cf_vault_lease_count``: gauge tracked per auth profile. The
#     worker increments on mint and decrements on revoke, so a
#     healthy steady state has a small non-zero value; unbounded growth
#     indicates the revoke path is broken.
#   * ``cf_vault_lease_ttl_seconds``: histogram of ``expires_at - now``
#     at mint time. Alerts fire when p50 dips below the operator's
#     configured floor (e.g. dynamic DB creds under 60s).
#   * ``cf_vault_mint_failures_total``: counter keyed by profile and
#     reason code (``broker_unavailable``, ``credential_mint_failed``,
#     ``profile_not_supported``, ``lease_revoked``). The alerting rule
#     pages the runtime on-call when the rate exceeds the burn budget.
# ---------------------------------------------------------------------------

VAULT_LEASE_COUNT = _gauge(
    "cf_vault_lease_count",
    "Live broker-minted leases, keyed by auth profile.",
    ("service", "profile"),
)

VAULT_LEASE_TTL = _histogram(
    "cf_vault_lease_ttl_seconds",
    "Distribution of freshly minted credential TTLs, in seconds.",
    ("service", "profile"),
)

VAULT_MINT_FAILURES = _counter(
    "cf_vault_mint_failures_total",
    "Auth-broker mint failures keyed by profile and reason code.",
    ("service", "profile", "reason"),
)

# ---------------------------------------------------------------------------
# Phase 15 — wave-graduation SRE surface
# ---------------------------------------------------------------------------
#
# The wave-graduation state machine (Phase 14) exposes three signals
# the on-call cares about:
#
#   * ``cf_graduation_state_total{state,wave}``: counter incremented
#     every time the state machine writes a terminal decision. Feeds
#     the graduation dashboard and the "stale PROPOSED" alert (via a
#     recording rule that compares the counter to the age of the
#     oldest un-decided row).
#   * ``cf_graduation_apply_latency_seconds``: histogram of end-to-end
#     latency for ``POST /v1/graduation/{id}/apply|reject``. This is
#     the SLO the fast/medium/slow burn alerts fire against.
#   * ``cf_wheel_gate_rejections_total{reason}``: counter incremented
#     when the wheel gate refuses a publish. ``reason`` is one of a
#     small closed set so the dashboard can pivot cleanly.

GRADUATION_STATE = _counter(
    "cf_graduation_state_total",
    "Terminal graduation decisions, keyed by state (approved|rejected) and target wave.",
    ("service", "state", "wave"),
)

GRADUATION_APPLY_LATENCY = _histogram(
    "cf_graduation_apply_latency_seconds",
    "Latency of POST /v1/graduation/{id}/apply|reject in seconds.",
    ("service", "outcome"),
)

WHEEL_GATE_REJECTIONS = _counter(
    "cf_wheel_gate_rejections_total",
    (
        "Wheel-publish rejections. ``reason`` is one of "
        "scorecard_missing|scorecard_stale|manifest_mismatch."
    ),
    ("service", "reason"),
)


def prometheus_available() -> bool:
    """`True` when metrics are backed by a real `prometheus_client` registry."""

    return _prom is not None


def make_metrics_asgi_app() -> Any | None:
    """Return the ASGI app for `/metrics`, or `None` if Prometheus is absent.

    Callers should conditionally mount this on their FastAPI app:

        metrics_app = make_metrics_asgi_app()
        if metrics_app is not None:
            app.mount("/metrics", metrics_app)
    """

    if _prom is None:
        return None
    return _prom.make_asgi_app()


__all__ = [
    "CAPABILITY_LATENCY",
    "CAPABILITY_RUNS",
    "DISPATCH_OVERHEAD",
    "EVENTS_CONSUMED",
    "EVENTS_PUBLISHED",
    "GRADUATION_APPLY_LATENCY",
    "GRADUATION_STATE",
    "KAFKA_CONSUMER_LAG",
    "LATENCY",
    "QUOTA_CAPACITY",
    "QUOTA_TOKENS",
    "REQUESTS",
    "RUN_OUTCOMES",
    "VAULT_LEASE_COUNT",
    "VAULT_LEASE_TTL",
    "VAULT_MINT_FAILURES",
    "WEBHOOK_DELIVERIES",
    "WHEEL_GATE_REJECTIONS",
    "make_metrics_asgi_app",
    "prometheus_available",
    ]