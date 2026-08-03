"""GenesysConnector — 9-method canonical contract impl (CCaaS lane).

Design notes
------------

* Wave 2 **Service Desk / CCaaS** connector for **Genesys Cloud CX** over the
  Platform API (the landscape's Genesys row, R / W / Action / Stream). This
  connector covers the request/response surface: read users and routing queues,
  fetch a single user, and set an agent's routing status (the bounded action
  lane). Real-time voice/AudioHook streaming is out of scope here.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch Genesys. The ``_HttpxClient`` fallback is
  only used when the runtime hasn't wired an alternative.
* **Auth is Genesys OAuth2 client-credentials**: the Vault-held
  ``client_secret`` is resolved at run time and exchanged at
  ``{login_base_url}/oauth/token`` (HTTP Basic ``client_id:client_secret``,
  ``grant_type=client_credentials``); every Platform API call then carries
  ``Authorization: Bearer <token>``.
* ``list_users`` / ``list_queues`` are BATCH (paginate Genesys's
  ``pageNumber`` / ``pageCount`` envelope); ``get_user`` is a single fetch.
  ``set_routing_status`` is the action lane — a bounded agent-status write.
* HTTP status codes map onto the SDK error taxonomy (ADR-0003).
* ``POISON_MARKER`` in an emitted record trips ``TerminalError``.
"""

from __future__ import annotations

import base64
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

DEFAULT_API_BASE_URL = "https://api.mypurecloud.com"
DEFAULT_LOGIN_BASE_URL = "https://login.mypurecloud.com"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 500
_VALID_ROUTING_STATUS = frozenset(
    {"IDLE", "OFFLINE", "BUSY", "AWAY", "MEAL", "TRAINING", "COMMUNICATING"}
)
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
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse: ...

    async def patch(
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
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, headers=headers, data=data, json=json)
            return _to_response(resp)

    async def patch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.patch(url, headers=headers, json=json)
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


class GenesysConnector(ConnectorPlugin):
    """Genesys Cloud CX Platform API connector (client-credentials)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="genesys",
            version="0.1.0",
            display_name="Genesys Cloud CX",
            description=(
                "Genesys Cloud CX contact-centre connector over the Platform "
                "API. list_users / list_queues page the pageNumber envelope; "
                "get_user is a single fetch; set_routing_status is the bounded "
                "action lane (agent presence). Auth is OAuth2 "
                "client-credentials. Real-time voice streaming is out of scope."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="client_id",
                        type="string",
                        required=True,
                        description="Genesys OAuth client (client-credentials) id.",
                    ),
                    ConfigField(
                        name="api_base_url",
                        type="string",
                        required=False,
                        default=DEFAULT_API_BASE_URL,
                        description=(
                            "Genesys Platform API base URL for your region, e.g. "
                            "https://api.mypurecloud.de."
                        ),
                    ),
                    ConfigField(
                        name="login_base_url",
                        type="string",
                        required=False,
                        default=DEFAULT_LOGIN_BASE_URL,
                        description=(
                            "Genesys login (token) base URL for your region, e.g. "
                            "https://login.mypurecloud.de."
                        ),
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
                        description="Genesys OAuth client secret (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_users",
                    display_name="List users",
                    description=(
                        "Enumerate Genesys users, following the pageNumber "
                        "pagination envelope."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_queues",
                    display_name="List routing queues",
                    description=(
                        "Enumerate routing queues, following the pageNumber "
                        "pagination envelope."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_user",
                    display_name="Get one user",
                    description="Fetch a single Genesys user by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="set_routing_status",
                    display_name="Set agent routing status",
                    description=(
                        "Set a user's routing status / presence (the action "
                        "lane; a bounded side-effecting write)."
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
        client_id = config.values.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise ConfigError("client_id is required")
        for key in ("api_base_url", "login_base_url"):
            url = config.values.get(
                key,
                DEFAULT_API_BASE_URL if key == "api_base_url" else DEFAULT_LOGIN_BASE_URL,
            )
            if not isinstance(url, str) or not url.startswith("https://"):
                raise ConfigError(f"{key} must be an https URL")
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
            "api_base_url": str(config.values.get("api_base_url", DEFAULT_API_BASE_URL)),
            "objects": [
                {
                    "name": "User",
                    "capabilities": ["list_users", "get_user", "set_routing_status"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Queue",
                    "capabilities": ["list_queues"],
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
        if capability in ("list_users", "list_queues"):
            resource = "users" if capability == "list_users" else "routing/queues"
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            return ExecutionPlan(
                plan_id=f"genesys-{capability}",
                capability=capability,
                partitions=(PlanPartition(key=resource, bounds={}),),
                batch_size=page_size,
                hints={
                    "resource": resource,
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "resumable": False,
                },
            )
        if capability == "get_user":
            user_id = input.get("user_id")
            if not isinstance(user_id, str) or not user_id:
                raise ConfigError("get_user requires a non-empty 'user_id'")
            return ExecutionPlan(
                plan_id=f"genesys-get-user-{user_id}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"users/{user_id}", bounds={"user_id": user_id}),
                ),
                hints={"user_id": user_id},
            )
        if capability == "set_routing_status":
            user_id = input.get("user_id")
            if not isinstance(user_id, str) or not user_id:
                raise ConfigError("set_routing_status requires a non-empty 'user_id'")
            status = input.get("status")
            if not isinstance(status, str) or status.upper() not in _VALID_ROUTING_STATUS:
                raise ConfigError(
                    f"status must be one of {sorted(_VALID_ROUTING_STATUS)}"
                )
            return ExecutionPlan(
                plan_id=f"genesys-routing-{user_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"users/{user_id}/routingstatus",
                        bounds={"user_id": user_id},
                    ),
                ),
                hints={"user_id": user_id, "status": status.upper()},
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
        base = self._api_base(config)

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability in ("list_users", "list_queues"):
            resource = str(plan.hints["resource"])
            async for rec in self._paginate(plan, f"{base}/api/v2/{resource}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_user":
            user_id = plan.hints["user_id"]
            resp = await self._http_client().get(
                f"{base}/api/v2/users/{user_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body or not body.get("id"):
                raise NotFoundError(f"genesys user {user_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "set_routing_status":
            user_id = plan.hints["user_id"]
            status = plan.hints["status"]
            resp = await self._http_client().patch(
                f"{base}/api/v2/users/{user_id}/routingstatus",
                headers={**headers, "Content-Type": "application/json"},
                json={"status": status},
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {"ok": True, "user_id": user_id, "status": status, "result": body}
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"genesys-{context.run_id}"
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

    def _api_base(self, config: ConnectionConfig) -> str:
        return str(config.values.get("api_base_url", DEFAULT_API_BASE_URL)).rstrip("/")

    async def _access_token(self, context: RunContext, config: ConnectionConfig) -> str:
        ref = config.secret_refs.get("client_secret")
        if ref is None:
            raise AuthError("client_secret secret ref is required")
        if context.secrets is None:
            raise AuthError("client_secret secret_ref supplied but no resolver injected")
        client_secret = await context.secrets.resolve(ref)
        if not isinstance(client_secret, str) or not client_secret:
            raise AuthError("resolved client_secret was empty")
        client_id = str(config.values["client_id"])
        login = str(
            config.values.get("login_base_url", DEFAULT_LOGIN_BASE_URL)
        ).rstrip("/")
        basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        resp = await self._http_client().post(
            f"{login}/oauth/token",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": f"Basic {basic}",
            },
            data={"grant_type": "client_credentials"},
        )
        _classify_http(resp, context="token")
        token = resp.body.get("access_token") if isinstance(resp.body, dict) else None
        if not isinstance(token, str) or not token:
            raise AuthError("genesys token endpoint returned no access_token")
        return token

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        cap = _cap(plan.hints.get("max_events"))
        page_number = 1
        emitted = 0
        while True:
            resp = await self._http_client().get(
                url,
                headers=headers,
                params={"pageSize": page_size, "pageNumber": page_number},
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            entities = body.get("entities")
            items = entities if isinstance(entities, list) else []
            if not items:
                return
            for item in items:
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            page_count = body.get("pageCount")
            if isinstance(page_count, int):
                # pageCount is authoritative when present: keep going until we
                # reach the last page (don't let a short page cut it short).
                if page_number >= page_count:
                    return
            elif len(items) < page_size:
                return
            page_number += 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _classify_http(resp: HTTPResponse, *, context: str = "api") -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "genesys throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"genesys auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("genesys resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"genesys upstream {resp.status_code}")
    raise TerminalError(f"genesys rejected the request: HTTP {resp.status_code}")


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
    "GenesysConnector",
    "HTTPClient",
    "HTTPResponse",
]
