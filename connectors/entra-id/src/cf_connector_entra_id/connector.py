"""EntraIdConnector — 9-method canonical contract impl (directory read lane).

Design notes
------------

* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol, so
  unit tests inject a fake and never touch Microsoft Graph. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is Microsoft Entra client-credentials** (application permissions), the
  same app-only flow the SharePoint connector uses: the Vault-held
  ``client_secret`` is resolved at run time, an app-only token is fetched from
  ``{login}/{tenant_id}/oauth2/v2.0/token`` with the
  ``https://graph.microsoft.com/.default`` scope, and every Graph call carries
  ``Authorization: Bearer <token>``.
* This is a **read-only directory** connector (identity *context*, per the
  integration landscape) — no writes, no ingestion corpus. It exposes:
  ``list_users``, ``list_groups``, ``list_group_members`` (paginated over
  Graph's ``@odata.nextLink``) and ``get_user`` (single fetch).
* HTTP status codes map onto the SDK error taxonomy (ADR-0003) so the runtime
  retries throttling/5xx and DLQs auth/not-found.
* ``POISON_MARKER`` in an emitted record trips ``TerminalError`` — the same DLQ
  e2e affordance the other reference connectors use.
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

DEFAULT_GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
DEFAULT_LOGIN_BASE_URL = "https://login.microsoftonline.com"
DEFAULT_GRAPH_SCOPE = "https://graph.microsoft.com/.default"
DEFAULT_PAGE_SIZE = 100
#: Graph caps ``$top`` on directory collections at 999.
MAX_PAGE_SIZE = 999
DEFAULT_USER_SELECT = (
    "id,displayName,userPrincipalName,mail,accountEnabled,jobTitle,department"
)
#: HTTP 5xx range treated as transient upstream failures.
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
        data: dict[str, Any] | None = None,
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
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, headers=headers, data=data)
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


class EntraIdConnector(ConnectorPlugin):
    """Microsoft Entra ID directory connector (Entra app-only, read-only)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="entra-id",
            version="0.1.0",
            display_name="Microsoft Entra ID",
            description=(
                "Microsoft Entra ID (Azure AD) directory connector — read-only "
                "identity context. list_users / list_groups / "
                "list_group_members page over Graph's @odata.nextLink; get_user "
                "is a single fetch. Auth is Entra client-credentials "
                "(application permissions: User.Read.All, Group.Read.All). No "
                "writes, no ingestion corpus."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="tenant_id",
                        type="string",
                        required=True,
                        description=(
                            "Entra (Azure AD) tenant id — a GUID or a verified "
                            "domain, e.g. contoso.onmicrosoft.com."
                        ),
                    ),
                    ConfigField(
                        name="client_id",
                        type="string",
                        required=True,
                        description="Entra app registration (application) id.",
                    ),
                    ConfigField(
                        name="graph_base_url",
                        type="string",
                        required=False,
                        default=DEFAULT_GRAPH_BASE_URL,
                        description="Microsoft Graph base URL.",
                    ),
                    ConfigField(
                        name="login_base_url",
                        type="string",
                        required=False,
                        default=DEFAULT_LOGIN_BASE_URL,
                        description="Entra login (token) base URL.",
                    ),
                    ConfigField(
                        name="user_select",
                        type="string",
                        required=False,
                        default=DEFAULT_USER_SELECT,
                        description=(
                            "Comma-separated Graph $select projection for user "
                            "reads (keeps payloads lean and PII bounded)."
                        ),
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per Graph page ($top).",
                    ),
                    ConfigField(
                        name="client_secret",
                        type="secret",
                        required=True,
                        description="Entra app client secret (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_users",
                    display_name="List users",
                    description=(
                        "Enumerate directory users with a bounded $select "
                        "projection, following Graph's @odata.nextLink."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_groups",
                    display_name="List groups",
                    description=(
                        "Enumerate directory groups, following Graph's "
                        "@odata.nextLink pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_group_members",
                    display_name="List group members",
                    description=(
                        "Enumerate the members of a group by id, following "
                        "Graph's @odata.nextLink pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_user",
                    display_name="Get one user",
                    description="Fetch a single user's profile by id or UPN.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            # Directory read is identity *context* only (integration
            # landscape): deliberately no IngestionSpec — this connector does
            # not feed Enterprise Memory.
            ingestion=(),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        tenant_id = config.values.get("tenant_id")
        if not isinstance(tenant_id, str) or not tenant_id:
            raise ConfigError("tenant_id is required")
        client_id = config.values.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise ConfigError("client_id is required")
        graph = config.values.get("graph_base_url", DEFAULT_GRAPH_BASE_URL)
        if not isinstance(graph, str) or not graph.startswith("https://"):
            raise ConfigError("graph_base_url must be an https URL")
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
            "tenant_id": str(config.values.get("tenant_id", "")),
            "objects": [
                {
                    "name": "User",
                    "capabilities": ["list_users", "get_user"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Group",
                    "capabilities": ["list_groups", "list_group_members"],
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
        page_size = int(
            input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
        )
        max_events = input.get("max_events")
        if capability in ("list_users", "list_groups"):
            resource = "users" if capability == "list_users" else "groups"
            return ExecutionPlan(
                plan_id=f"entra-{resource}",
                capability=capability,
                partitions=(PlanPartition(key=resource, bounds={}),),
                batch_size=page_size,
                hints={
                    "resource": resource,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )
        if capability == "list_group_members":
            group_id = input.get("group_id")
            if not isinstance(group_id, str) or not group_id:
                raise ConfigError("list_group_members requires a non-empty 'group_id'")
            return ExecutionPlan(
                plan_id=f"entra-group-members-{group_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"groups/{group_id}/members",
                        bounds={"group_id": group_id},
                    ),
                ),
                batch_size=page_size,
                hints={
                    "group_id": group_id,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )
        if capability == "get_user":
            user_id = input.get("user_id")
            if not isinstance(user_id, str) or not user_id:
                raise ConfigError("get_user requires a non-empty 'user_id'")
            return ExecutionPlan(
                plan_id=f"entra-get-user-{user_id}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"users/{user_id}", bounds={"user_id": user_id}),
                ),
                hints={"user_id": user_id},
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
        base = self._graph_base(config)

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_users":
            select = str(config.values.get("user_select", DEFAULT_USER_SELECT))
            async for rec in self._paginate(
                plan,
                f"{base}/users",
                headers,
                extra_params={"$select": select},
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_groups":
            async for rec in self._paginate(plan, f"{base}/groups", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_group_members":
            group_id = plan.hints["group_id"]
            async for rec in self._paginate(
                plan, f"{base}/groups/{group_id}/members", headers
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_user":
            user_id = plan.hints["user_id"]
            select = str(config.values.get("user_select", DEFAULT_USER_SELECT))
            url = f"{base}/users/{user_id}"
            resp = await self._http_client().get(
                url, headers=headers, params={"$select": select}
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body or not body.get("id"):
                raise NotFoundError(f"entra user {user_id} not found")
            _guard_poison(body)
            yield body
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"entra-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "users"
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

    def _graph_base(self, config: ConnectionConfig) -> str:
        return str(config.values.get("graph_base_url", DEFAULT_GRAPH_BASE_URL)).rstrip(
            "/"
        )

    async def _resolve_secret(
        self, context: RunContext, config: ConnectionConfig, name: str
    ) -> str | None:
        ref = config.secret_refs.get(name)
        if ref is None:
            return None
        if context.secrets is None:
            raise AuthError(f"{name} secret_ref supplied but no resolver injected")
        value = await context.secrets.resolve(ref)
        if not isinstance(value, str) or not value:
            raise AuthError(f"resolved {name} was empty")
        return value

    async def _access_token(self, context: RunContext, config: ConnectionConfig) -> str:
        client_secret = await self._resolve_secret(context, config, "client_secret")
        if not client_secret:
            raise AuthError("client_secret is required")
        tenant_id = str(config.values["tenant_id"])
        client_id = str(config.values["client_id"])
        login = str(
            config.values.get("login_base_url", DEFAULT_LOGIN_BASE_URL)
        ).rstrip("/")
        token_url = f"{login}/{tenant_id}/oauth2/v2.0/token"
        resp = await self._http_client().post(
            token_url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": DEFAULT_GRAPH_SCOPE,
            },
        )
        _classify_http(resp, context="token")
        token = resp.body.get("access_token") if isinstance(resp.body, dict) else None
        if not isinstance(token, str) or not token:
            raise AuthError("entra token endpoint returned no access_token")
        return token

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
        *,
        extra_params: dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None

        params: dict[str, Any] = {"$top": page_size}
        if extra_params:
            params.update(extra_params)

        next_url: str | None = None
        first = True
        emitted = 0
        while True:
            if first:
                resp = await self._http_client().get(url, headers=headers, params=params)
                first = False
            else:
                assert next_url is not None
                resp = await self._http_client().get(next_url, headers=headers)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            values = body.get("value")
            items = values if isinstance(values, list) else []
            for item in items:
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            next_url = body.get("@odata.nextLink")
            if not next_url:
                return


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _classify_http(resp: HTTPResponse, *, context: str = "graph") -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "graph throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"entra auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("entra resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"graph upstream {resp.status_code}")
    raise TerminalError(f"graph rejected the request: HTTP {resp.status_code}")


def _retry_after(headers: dict[str, str]) -> float | None:
    retry = headers.get("Retry-After")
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
    "EntraIdConnector",
    "HTTPClient",
    "HTTPResponse",
]
