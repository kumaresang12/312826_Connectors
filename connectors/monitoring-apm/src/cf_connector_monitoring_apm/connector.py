"""MonitoringApmConnector — 9-method canonical contract impl (observability lane).

Design notes
------------

* A **vendor-agnostic** monitoring / APM connector (Datadog, New Relic,
  Grafana, Prometheus-Alertmanager-style). The base URL and resource paths are
  configurable so one plugin covers the "client-specified" APM in the landscape
  without hard-coding a vendor.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so
  unit tests inject a fake and never touch a live APM. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is an API key** presented via a configurable header (default
  ``Authorization: Bearer <key>``). A second ``app_key`` secret is optional
  (Datadog-style dual-key APIs) and sent via ``app_key_header`` when present.
* Read capabilities: ``list_alerts``, ``list_monitors`` (both cursor-paginated
  over a flexible response envelope), ``query_metrics`` (a single time-series
  fetch). ``acknowledge_alert`` is the *action* capability (POST an ack).
* HTTP status codes map onto the SDK error taxonomy (ADR-0003).
* ``POISON_MARKER`` in an emitted record trips ``TerminalError``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from cf_core import (
    Capability,
    CapabilityMode,
    CapabilityTrait,
    Checkpoint,
    ConfigField,
    ConfigSchema,
    ConnectionConfig,
    ConnectorPackage,
    ExecutionPlan,
    HealthReport,
    HealthStatus,
    PlanPartition,
)
from cf_sdk import (
    AuthError,
    ConfigError,
    ConnectorPlugin,
    NotFoundError,
    RateLimitedError,
    RunContext,
    TerminalError,
    TransientTargetError,
)

POISON_MARKER = "__cf_poison__"
"""Records that contain this marker key trip TerminalError in ``execute``."""

DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
DEFAULT_ALERTS_PATH = "/alerts"
DEFAULT_MONITORS_PATH = "/monitors"
DEFAULT_METRICS_PATH = "/query"
DEFAULT_KEY_HEADER = "Authorization"
DEFAULT_KEY_PREFIX = "Bearer "
DEFAULT_APP_KEY_HEADER = "DD-APPLICATION-KEY"
#: Response keys we look under for a page's list of records, in priority order.
_LIST_KEYS = ("data", "items", "results", "alerts", "monitors", "events")
_HTTP_SERVER_ERROR_MIN = 500
_HTTP_SERVER_ERROR_MAX = 600


# ---------------------------------------------------------------------------
# Injectable HTTP transport
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HTTPResponse:
    """Minimal HTTP response shape the connector consumes."""

    status_code: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class HTTPClient(Protocol):
    """Async HTTP client Protocol so tests can inject a fake."""

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse: ...

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse: ...


class _HttpxClient:
    """Fallback ``HTTPClient`` on top of ``httpx`` (lazy import)."""

    def __init__(self, timeout_seconds: float = 30.0) -> None:
        self._timeout = timeout_seconds

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(url, headers=headers, params=params)
            return _to_response(resp)

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, headers=headers, json=json)
            return _to_response(resp)


def _to_response(resp: Any) -> HTTPResponse:
    try:
        body: Any = resp.json() if resp.content else {}
    except Exception:
        body = {}
    return HTTPResponse(
        status_code=resp.status_code, body=body, headers=dict(resp.headers)
    )


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class MonitoringApmConnector(ConnectorPlugin):
    """Vendor-agnostic monitoring / APM connector (read + acknowledge)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="monitoring-apm",
            version="0.1.0",
            display_name="Monitoring / APM",
            description=(
                "Vendor-agnostic monitoring/APM connector (Datadog, New Relic, "
                "Grafana, Alertmanager-style). list_alerts / list_monitors page "
                "over a flexible response envelope; query_metrics fetches a "
                "time series; acknowledge_alert is the action lane. Auth is an "
                "API key via a configurable header (+ optional app key)."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="APM API base URL, e.g. https://api.datadoghq.com/api/v1.",
                    ),
                    ConfigField(
                        name="alerts_path",
                        type="string",
                        required=False,
                        default=DEFAULT_ALERTS_PATH,
                        description="Path (relative to base_url) that lists alerts.",
                    ),
                    ConfigField(
                        name="monitors_path",
                        type="string",
                        required=False,
                        default=DEFAULT_MONITORS_PATH,
                        description="Path that lists monitors.",
                    ),
                    ConfigField(
                        name="metrics_path",
                        type="string",
                        required=False,
                        default=DEFAULT_METRICS_PATH,
                        description="Path for the metrics/time-series query.",
                    ),
                    ConfigField(
                        name="api_key_header",
                        type="string",
                        required=False,
                        default=DEFAULT_KEY_HEADER,
                        description="Header the api_key is sent in.",
                    ),
                    ConfigField(
                        name="api_key_prefix",
                        type="string",
                        required=False,
                        default=DEFAULT_KEY_PREFIX,
                        description="Prefix prepended to the api_key value (e.g. 'Bearer ').",
                    ),
                    ConfigField(
                        name="app_key_header",
                        type="string",
                        required=False,
                        default=DEFAULT_APP_KEY_HEADER,
                        description="Header the optional app_key is sent in.",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per page (1..1000).",
                    ),
                    ConfigField(
                        name="api_key",
                        type="secret",
                        required=True,
                        description="Primary API key (Vault KV).",
                        auth_profile="api_key",
                    ),
                    ConfigField(
                        name="app_key",
                        type="secret",
                        required=False,
                        description="Optional secondary app key for dual-key APIs (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_alerts",
                    display_name="List alerts",
                    description="Enumerate alerts/incidents, following cursor pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_monitors",
                    display_name="List monitors",
                    description="Enumerate monitors/checks, following cursor pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="query_metrics",
                    display_name="Query metrics",
                    description="Fetch a metrics time series for a query over a window.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="acknowledge_alert",
                    display_name="Acknowledge alert",
                    description=(
                        "Acknowledge an alert by id (the action lane; a bounded "
                        "side-effecting write)."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            ingestion=(),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        base_url = config.values.get("base_url")
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ConfigError("base_url must be an https URL")
        page_size = config.values.get("page_size", DEFAULT_PAGE_SIZE)
        try:
            ps = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ConfigError("page_size must be an integer") from exc
        if not (1 <= ps <= MAX_PAGE_SIZE):
            raise ConfigError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if "api_key" not in config.secret_refs:
            raise ConfigError("api_key secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "base_url": str(config.values.get("base_url", "")),
            "objects": [
                {
                    "name": "Alert",
                    "capabilities": ["list_alerts", "acknowledge_alert"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Monitor",
                    "capabilities": ["list_monitors"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Metric",
                    "capabilities": ["query_metrics"],
                    "id_field": "metric",
                    "cursor_field": None,
                },
            ],
        }

    # ---------------- 4. plan ----------------

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        page_size = int(
            input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
        )
        max_events = input.get("max_events")

        if capability in ("list_alerts", "list_monitors"):
            resource = "alerts" if capability == "list_alerts" else "monitors"
            return ExecutionPlan(
                plan_id=f"apm-{resource}",
                capability=capability,
                partitions=(PlanPartition(key=resource, bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                    "filter": input.get("filter"),
                },
            )

        if capability == "query_metrics":
            query = input.get("query")
            if not isinstance(query, str) or not query:
                raise ConfigError("query_metrics requires a non-empty 'query'")
            return ExecutionPlan(
                plan_id="apm-query",
                capability=capability,
                partitions=(PlanPartition(key="query", bounds={}),),
                hints={
                    "query": query,
                    "from": input.get("from"),
                    "to": input.get("to"),
                },
            )

        if capability == "acknowledge_alert":
            alert_id = input.get("alert_id")
            if not isinstance(alert_id, str) or not alert_id:
                raise ConfigError("acknowledge_alert requires a non-empty 'alert_id'")
            return ExecutionPlan(
                plan_id=f"apm-ack-{alert_id}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"ack/{alert_id}", bounds={"alert_id": alert_id}),
                ),
                hints={"alert_id": alert_id, "note": input.get("note", "")},
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        headers = await self._auth_headers(context, config)
        base = self._base_url(config)

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability in ("list_alerts", "list_monitors"):
            path_key = (
                "alerts_path" if plan.capability == "list_alerts" else "monitors_path"
            )
            default_path = (
                DEFAULT_ALERTS_PATH
                if plan.capability == "list_alerts"
                else DEFAULT_MONITORS_PATH
            )
            path = str(config.values.get(path_key, default_path))
            extra = {}
            if isinstance(plan.hints.get("filter"), str) and plan.hints["filter"]:
                extra["filter"] = plan.hints["filter"]
            async for rec in self._paginate(plan, f"{base}{path}", headers, extra):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "query_metrics":
            path = str(config.values.get("metrics_path", DEFAULT_METRICS_PATH))
            params: dict[str, Any] = {"query": plan.hints["query"]}
            if plan.hints.get("from"):
                params["from"] = plan.hints["from"]
            if plan.hints.get("to"):
                params["to"] = plan.hints["to"]
            resp = await self._http_client().get(
                f"{base}{path}", headers=headers, params=params
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            _guard_poison(body)
            yield {"query": plan.hints["query"], "result": body}
            return

        if plan.capability == "acknowledge_alert":
            alert_id = plan.hints["alert_id"]
            path = str(config.values.get("alerts_path", DEFAULT_ALERTS_PATH))
            payload = {"note": plan.hints.get("note", "")}
            resp = await self._http_client().post(
                f"{base}{path}/{alert_id}/acknowledge",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {"ok": True, "alert_id": alert_id, "result": body}
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"apm-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "alerts"
        )
        if context.checkpoint is not None:
            latest = await context.checkpoint.load(
                plan_id=plan_id, partition_key=partition_key
            )
            if latest is not None:
                return latest
        return Checkpoint(
            plan_id=plan_id,
            partition_key=partition_key,
            token="",
            records_emitted=0,
            created_at=datetime.now(UTC),
            sequence=0,
        )

    # ---------------- 7. health ----------------

    async def health(self, config: ConnectionConfig) -> HealthReport:
        try:
            await self.validate(config)
        except Exception as exc:
            return HealthReport(status=HealthStatus.UNHEALTHY, message=str(exc))
        return HealthReport(status=HealthStatus.HEALTHY, message="config valid")

    # ---------------- 8. upgrade / 9. teardown ----------------
    # Both use the ConnectorPlugin defaults.

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _http_client(self) -> HTTPClient:
        if self._http is not None:
            return self._http
        self._http = _HttpxClient()
        return self._http

    def _base_url(self, config: ConnectionConfig) -> str:
        return str(config.values["base_url"]).rstrip("/")

    async def _auth_headers(
        self, context: RunContext, config: ConnectionConfig
    ) -> dict[str, str]:
        if context.secrets is None:
            raise AuthError("api_key secret_ref supplied but no resolver injected")
        api_ref = config.secret_refs.get("api_key")
        if api_ref is None:
            raise AuthError("api_key secret ref is required")
        api_key = await context.secrets.resolve(api_ref)
        if not isinstance(api_key, str) or not api_key:
            raise AuthError("resolved api_key was empty")

        header = str(config.values.get("api_key_header", DEFAULT_KEY_HEADER))
        prefix = str(config.values.get("api_key_prefix", DEFAULT_KEY_PREFIX))
        headers = {"Accept": "application/json", header: f"{prefix}{api_key}"}

        app_ref = config.secret_refs.get("app_key")
        if app_ref is not None:
            app_key = await context.secrets.resolve(app_ref)
            if isinstance(app_key, str) and app_key:
                app_header = str(
                    config.values.get("app_key_header", DEFAULT_APP_KEY_HEADER)
                )
                headers[app_header] = app_key
        return headers

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
        extra_params: dict[str, Any],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None

        params: dict[str, Any] = {"page_size": page_size, "limit": page_size}
        params.update(extra_params)

        cursor: str | None = None
        emitted = 0
        while True:
            call_params = dict(params)
            if cursor:
                call_params["cursor"] = cursor
            resp = await self._http_client().get(url, headers=headers, params=call_params)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            for item in _extract_list(body):
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            cursor = _next_cursor(body)
            if not cursor:
                return


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_list(body: dict[str, Any]) -> list[Any]:
    """Return the page's list of records from a flexible response envelope."""
    for key in _LIST_KEYS:
        value = body.get(key)
        if isinstance(value, list):
            return value
    return []


def _next_cursor(body: dict[str, Any]) -> str | None:
    """Extract a next-page cursor from common envelope shapes."""
    for key in ("next_cursor", "next", "cursor"):
        value = body.get(key)
        if isinstance(value, str) and value:
            return value
    meta = body.get("meta")
    if isinstance(meta, dict):
        for key in ("next_cursor", "next", "cursor"):
            value = meta.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _classify_http(resp: HTTPResponse) -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "apm throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"apm auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("apm resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"apm upstream {resp.status_code}")
    raise TerminalError(f"apm rejected the request: HTTP {resp.status_code}")


def _retry_after(headers: dict[str, str]) -> float | None:
    retry = headers.get("Retry-After") or headers.get("retry-after")
    if retry is not None:
        try:
            return float(retry)
        except ValueError:
            return None
    return None


def _guard_poison(record: dict[str, Any]) -> None:
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('id', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "MonitoringApmConnector",
]
