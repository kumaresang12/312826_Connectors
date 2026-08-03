"""MuleSoftConnector — 9-method canonical contract impl (iPaaS lane).

Design notes
------------

* An **iPaaS / middleware** connector for MuleSoft Anypoint (the landscape's
  "existing client integration layer"). The goal is to *coexist* with the
  client's integrations and expose them as MCP rather than duplicate them.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so
  unit tests inject a fake and never touch Anypoint. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is Anypoint connected-app client-credentials**: the Vault-held
  ``client_secret`` is resolved at run time, a token is fetched from the
  configured ``token_url`` with ``grant_type=client_credentials``, and every
  API call carries ``Authorization: Bearer <token>``.
* Read capabilities: ``list_applications``, ``list_apis`` (both paginated over
  a flexible envelope), ``get_application`` (single fetch). ``trigger_flow`` is
  the *action* capability — POST a payload to a caller-supplied flow path
  (invoking an existing integration).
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

DEFAULT_BASE_URL = "https://anypoint.mulesoft.com"
DEFAULT_TOKEN_URL = "https://anypoint.mulesoft.com/accounts/api/v2/oauth2/token"
DEFAULT_APPS_PATH = "/cloudhub/api/v2/applications"
DEFAULT_APIS_PATH = "/apimanager/api/v1/apis"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 500
_LIST_KEYS = ("data", "items", "results", "applications", "apis", "assets")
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
    """Async HTTP client Protocol so tests can inject a fake.

    ``post`` accepts *either* ``data`` (form — the OAuth token call) or ``json``
    (the trigger payload), mirroring how the connector uses it.
    """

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
        data: dict[str, Any] | None = None,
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
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, headers=headers, data=data, json=json)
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


class MuleSoftConnector(ConnectorPlugin):
    """MuleSoft Anypoint iPaaS connector (client-credentials, read + trigger)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="mulesoft",
            version="0.1.0",
            display_name="MuleSoft (Anypoint iPaaS)",
            description=(
                "MuleSoft Anypoint iPaaS connector — coexist with the client's "
                "integration layer and expose it as MCP. list_applications / "
                "list_apis page over a flexible envelope; get_application is a "
                "single fetch; trigger_flow POSTs a payload to an existing flow "
                "(the action lane). Auth is Anypoint connected-app "
                "client-credentials."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=False,
                        default=DEFAULT_BASE_URL,
                        description="Anypoint API base URL.",
                    ),
                    ConfigField(
                        name="token_url",
                        type="string",
                        required=False,
                        default=DEFAULT_TOKEN_URL,
                        description="Connected-app client-credentials token URL.",
                    ),
                    ConfigField(
                        name="client_id",
                        type="string",
                        required=True,
                        description="Anypoint connected-app client id.",
                    ),
                    ConfigField(
                        name="applications_path",
                        type="string",
                        required=False,
                        default=DEFAULT_APPS_PATH,
                        description="Path (relative to base_url) that lists applications.",
                    ),
                    ConfigField(
                        name="apis_path",
                        type="string",
                        required=False,
                        default=DEFAULT_APIS_PATH,
                        description="Path that lists API instances.",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per page (1..500).",
                    ),
                    ConfigField(
                        name="client_secret",
                        type="secret",
                        required=True,
                        description="Anypoint connected-app client secret (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_applications",
                    display_name="List applications",
                    description="Enumerate deployed applications, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_apis",
                    display_name="List APIs",
                    description="Enumerate API Manager instances, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_application",
                    display_name="Get application",
                    description="Fetch a single application by name/id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="trigger_flow",
                    display_name="Trigger flow",
                    description=(
                        "POST a payload to an existing integration flow path "
                        "(the action lane; a bounded side-effecting write)."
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
        base_url = config.values.get("base_url", DEFAULT_BASE_URL)
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ConfigError("base_url must be an https URL")
        token_url = config.values.get("token_url", DEFAULT_TOKEN_URL)
        if not isinstance(token_url, str) or not token_url.startswith("https://"):
            raise ConfigError("token_url must be an https URL")
        client_id = config.values.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise ConfigError("client_id is required")
        page_size = config.values.get("page_size", DEFAULT_PAGE_SIZE)
        try:
            ps = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ConfigError("page_size must be an integer") from exc
        if not (1 <= ps <= MAX_PAGE_SIZE):
            raise ConfigError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if "client_secret" not in config.secret_refs:
            raise ConfigError("client_secret secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "base_url": str(config.values.get("base_url", DEFAULT_BASE_URL)),
            "objects": [
                {
                    "name": "Application",
                    "capabilities": ["list_applications", "get_application"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Api",
                    "capabilities": ["list_apis"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Flow",
                    "capabilities": ["trigger_flow"],
                    "id_field": None,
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

        if capability in ("list_applications", "list_apis"):
            resource = (
                "applications" if capability == "list_applications" else "apis"
            )
            return ExecutionPlan(
                plan_id=f"mule-{resource}",
                capability=capability,
                partitions=(PlanPartition(key=resource, bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )

        if capability == "get_application":
            app_id = input.get("application_id") or input.get("name")
            if not isinstance(app_id, str) or not app_id:
                raise ConfigError(
                    "get_application requires a non-empty 'application_id' (or 'name')"
                )
            return ExecutionPlan(
                plan_id=f"mule-get-app-{app_id}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"applications/{app_id}", bounds={"id": app_id}),
                ),
                hints={"application_id": app_id},
            )

        if capability == "trigger_flow":
            flow_path = input.get("flow_path")
            if not isinstance(flow_path, str) or not flow_path.startswith("/"):
                raise ConfigError(
                    "trigger_flow requires a 'flow_path' starting with '/'"
                )
            payload = input.get("payload", {})
            if not isinstance(payload, dict):
                raise ConfigError("trigger_flow 'payload' must be an object")
            return ExecutionPlan(
                plan_id=f"mule-trigger-{abs(hash(flow_path)) & 0xFFFFFF:06x}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"trigger{flow_path}", bounds={"flow_path": flow_path}),
                ),
                hints={"flow_path": flow_path, "payload": payload},
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        token = await self._access_token(context, config)
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        base = self._base_url(config)

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability in ("list_applications", "list_apis"):
            path_key = (
                "applications_path"
                if plan.capability == "list_applications"
                else "apis_path"
            )
            default_path = (
                DEFAULT_APPS_PATH
                if plan.capability == "list_applications"
                else DEFAULT_APIS_PATH
            )
            path = str(config.values.get(path_key, default_path))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_application":
            app_id = plan.hints["application_id"]
            path = str(config.values.get("applications_path", DEFAULT_APPS_PATH))
            resp = await self._http_client().get(
                f"{base}{path}/{app_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"mulesoft application {app_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "trigger_flow":
            flow_path = plan.hints["flow_path"]
            resp = await self._http_client().post(
                f"{base}{flow_path}",
                headers={**headers, "Content-Type": "application/json"},
                json=plan.hints["payload"],
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {"ok": True, "flow_path": flow_path, "result": body}
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"mule-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "applications"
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
        return str(config.values.get("base_url", DEFAULT_BASE_URL)).rstrip("/")

    async def _access_token(self, context: RunContext, config: ConnectionConfig) -> str:
        ref = config.secret_refs.get("client_secret")
        if ref is None:
            raise AuthError("client_secret is required")
        if context.secrets is None:
            raise AuthError("client_secret secret_ref supplied but no resolver injected")
        client_secret = await context.secrets.resolve(ref)
        if not isinstance(client_secret, str) or not client_secret:
            raise AuthError("resolved client_secret was empty")
        token_url = str(config.values.get("token_url", DEFAULT_TOKEN_URL))
        resp = await self._http_client().post(
            token_url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "grant_type": "client_credentials",
                "client_id": str(config.values["client_id"]),
                "client_secret": client_secret,
            },
        )
        _classify_http(resp, context="token")
        token = resp.body.get("access_token") if isinstance(resp.body, dict) else None
        if not isinstance(token, str) or not token:
            raise AuthError("anypoint token endpoint returned no access_token")
        return token

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None

        offset = 0
        emitted = 0
        while True:
            params = {"limit": page_size, "offset": offset}
            resp = await self._http_client().get(url, headers=headers, params=params)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            items = _extract_list(resp.body, body)
            if not items:
                return
            for item in items:
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            if len(items) < page_size:
                return
            offset += page_size


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_list(raw: Any, body: dict[str, Any]) -> list[Any]:
    """Return a page's records from a flexible envelope (or a bare array)."""
    if isinstance(raw, list):
        return raw
    for key in _LIST_KEYS:
        value = body.get(key)
        if isinstance(value, list):
            return value
    return []


def _classify_http(resp: HTTPResponse, *, context: str = "api") -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "mulesoft throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"mulesoft auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("mulesoft resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"mulesoft upstream {resp.status_code}")
    raise TerminalError(f"mulesoft rejected the request: HTTP {resp.status_code}")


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
    "MuleSoftConnector",
]
