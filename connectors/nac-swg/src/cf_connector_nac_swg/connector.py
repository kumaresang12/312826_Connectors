"""NacSwgConnector — 9-method canonical contract impl (Network lane).

Design notes
------------

* Vendor-agnostic **NAC / secure web gateway** connector over a management REST
  API (Cisco ISE · Aruba ClearPass · Forescout · Zscaler · Netskope style) —
  the landscape's "NAC / secure web gateway" row (R, W3). Explicitly
  **read-only / ops-layer only**: there is no capability that writes, enforces,
  quarantines, or mutates access — the connector only *observes* posture.
* Reads enumerate access policies and authenticated endpoints/sessions, and
  fetch a single endpoint.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch a NAC/SWG. The ``_HttpxClient`` fallback
  is only used when the runtime hasn't wired an alternative.
* **Auth is an API key / token** presented via a configurable header (default
  ``Authorization: Bearer <key>``), Vault-backed.
* ``list_policies`` / ``list_endpoints`` are BATCH (cursor pagination);
  ``get_endpoint`` is a single fetch. There is no action lane.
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

DEFAULT_POLICIES_PATH = "/policies"
DEFAULT_ENDPOINTS_PATH = "/endpoints"
DEFAULT_KEY_HEADER = "Authorization"
DEFAULT_KEY_PREFIX = "Bearer "
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
_LIST_KEYS = ("data", "items", "results", "policies", "endpoints", "value")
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


class NacSwgConnector(ConnectorPlugin):
    """NAC / secure web gateway connector (API key, read-only posture)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="nac-swg",
            version="0.1.0",
            display_name="NAC / Secure Web Gateway",
            description=(
                "Vendor-agnostic NAC / secure web gateway (Cisco ISE · Aruba "
                "ClearPass · Forescout · Zscaler · Netskope style). "
                "list_policies, list_endpoints, and get_endpoint observe access "
                "posture. Read-only / ops-layer only — no enforce/quarantine/"
                "mutate. API-key auth."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="NAC / SWG management API base URL.",
                    ),
                    ConfigField(
                        name="policies_path",
                        type="string",
                        required=False,
                        default=DEFAULT_POLICIES_PATH,
                        description="Path (relative to base_url) for access policies.",
                    ),
                    ConfigField(
                        name="endpoints_path",
                        type="string",
                        required=False,
                        default=DEFAULT_ENDPOINTS_PATH,
                        description="Path (relative to base_url) for endpoints/sessions.",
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
                        description="NAC / SWG API key / token (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_policies",
                    display_name="List policies",
                    description="Enumerate access policies, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_endpoints",
                    display_name="List endpoints",
                    description=(
                        "Enumerate authenticated endpoints / sessions, following "
                        "pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_endpoint",
                    display_name="Get endpoint",
                    description="Fetch a single endpoint / session by id.",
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
                    "name": "Policy",
                    "capabilities": ["list_policies"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Endpoint",
                    "capabilities": ["list_endpoints", "get_endpoint"],
                    "id_field": "id",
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
        if capability in ("list_policies", "list_endpoints"):
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            return ExecutionPlan(
                plan_id=f"nac-swg-{capability}",
                capability=capability,
                partitions=(PlanPartition(key=capability, bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "status": input.get("status"),
                    "policy": input.get("policy"),
                    "max_events": input.get("max_events"),
                    "resumable": False,
                },
            )

        if capability == "get_endpoint":
            endpoint_id = input.get("endpoint_id")
            if not isinstance(endpoint_id, str) or not endpoint_id:
                raise ConfigError("get_endpoint requires a non-empty 'endpoint_id'")
            return ExecutionPlan(
                plan_id=f"nac-swg-get-{endpoint_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"endpoints/{endpoint_id}",
                        bounds={"endpoint_id": endpoint_id},
                    ),
                ),
                hints={"endpoint_id": endpoint_id},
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

        if plan.capability == "list_policies":
            path = str(config.values.get("policies_path", DEFAULT_POLICIES_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_endpoints":
            path = str(config.values.get("endpoints_path", DEFAULT_ENDPOINTS_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_endpoint":
            path = str(config.values.get("endpoints_path", DEFAULT_ENDPOINTS_PATH))
            endpoint_id = plan.hints["endpoint_id"]
            resp = await self._http_client().get(
                f"{base}{path}/{endpoint_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"endpoint {endpoint_id} not found")
            _guard_poison(body)
            yield body
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"nac-swg-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "list_policies"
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
        ref = config.secret_refs.get("api_key")
        if ref is None:
            raise AuthError("api_key secret ref is required")
        if context.secrets is None:
            raise AuthError("api_key secret_ref supplied but no resolver injected")
        api_key = await context.secrets.resolve(ref)
        if not isinstance(api_key, str) or not api_key:
            raise AuthError("resolved api_key was empty")
        header = str(config.values.get("api_key_header", DEFAULT_KEY_HEADER))
        prefix = str(config.values.get("api_key_prefix", DEFAULT_KEY_PREFIX))
        return {"Accept": "application/json", header: f"{prefix}{api_key}"}

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        cap = _cap(plan.hints.get("max_events"))
        status = plan.hints.get("status")
        policy = plan.hints.get("policy")
        cursor: str | None = None
        emitted = 0
        while True:
            params: dict[str, Any] = {"page_size": page_size, "limit": page_size}
            if isinstance(status, str) and status:
                params["status"] = status
            if isinstance(policy, str) and policy:
                params["policy"] = policy
            if cursor:
                params["cursor"] = cursor
            resp = await self._http_client().get(url, headers=headers, params=params)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            items = _extract_list(body)
            for item in items:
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
    for key in _LIST_KEYS:
        value = body.get(key)
        if isinstance(value, list):
            return value
    return []


def _next_cursor(body: dict[str, Any]) -> str | None:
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
            "nac-swg throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"nac-swg auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("nac-swg resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"nac-swg upstream {resp.status_code}")
    raise TerminalError(f"nac-swg rejected the request: HTTP {resp.status_code}")


def _retry_after(headers: dict[str, str]) -> float | None:
    retry = headers.get("Retry-After") or headers.get("retry-after")
    if retry is not None:
        try:
            return float(retry)
        except ValueError:
            return None
    return None


def _cap(max_events: Any) -> int | None:
    return int(max_events) if isinstance(max_events, int) and max_events > 0 else None


def _guard_poison(record: dict[str, Any]) -> None:
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('id', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "NacSwgConnector",
]
