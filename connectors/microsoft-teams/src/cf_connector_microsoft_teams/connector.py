"""MicrosoftTeamsConnector — 9-method canonical contract impl (collaboration lane).

Design notes
------------

* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol, so
  unit tests inject a fake and never touch Microsoft Graph. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is Microsoft Entra client-credentials** (application permissions) —
  the *same* app-only flow the Entra ID / SharePoint connectors use: the
  Vault-held ``client_secret`` is resolved at run time, an app-only token is
  fetched from ``{login}/{tenant_id}/oauth2/v2.0/token`` with the
  ``https://graph.microsoft.com/.default`` scope, and every Graph call carries
  ``Authorization: Bearer <token>``.
* Read capabilities: ``list_teams``, ``list_channels`` (per team),
  ``list_channel_messages`` (per team+channel) — all paginated over Graph's
  ``@odata.nextLink``. ``post_message`` is the single *action* capability
  (``POST …/channels/{id}/messages``) — a bounded side-effecting write.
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

DEFAULT_GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
DEFAULT_LOGIN_BASE_URL = "https://login.microsoftonline.com"
DEFAULT_GRAPH_SCOPE = "https://graph.microsoft.com/.default"
DEFAULT_PAGE_SIZE = 50
#: Graph caps ``$top`` on messages at 50; teams/channels tolerate more but 50
#: is a safe universal ceiling for this connector.
MAX_PAGE_SIZE = 50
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

    ``post`` accepts *either* ``data`` (form-encoded — the OAuth token call) or
    ``json`` (the Graph message body), mirroring how the connector uses it.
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


class MicrosoftTeamsConnector(ConnectorPlugin):
    """Microsoft Teams connector (Entra app-only, read + post)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="microsoft-teams",
            version="0.1.0",
            display_name="Microsoft Teams",
            description=(
                "Microsoft Teams connector over Graph. list_teams / "
                "list_channels / list_channel_messages page over Graph's "
                "@odata.nextLink; post_message posts to a channel (the action "
                "lane). Auth is Entra client-credentials (application "
                "permissions: Team.ReadBasic.All, Channel.ReadBasic.All, "
                "ChannelMessage.Read.All, ChannelMessage.Send)."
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
                        name="default_team_id",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "Default team (group) id for channel/message "
                            "capabilities when the caller omits one."
                        ),
                    ),
                    ConfigField(
                        name="default_channel_id",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "Default channel id for message capabilities when "
                            "the caller omits one."
                        ),
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per Graph page ($top, 1..50).",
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
                    name="list_teams",
                    display_name="List teams",
                    description=(
                        "Enumerate teams, following Graph's @odata.nextLink "
                        "pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_channels",
                    display_name="List channels",
                    description=(
                        "Enumerate a team's channels by team id, following "
                        "Graph's @odata.nextLink pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_channel_messages",
                    display_name="List channel messages",
                    description=(
                        "Page a channel's messages by team+channel id, "
                        "following Graph's @odata.nextLink pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="post_message",
                    display_name="Post message",
                    description=(
                        "Post a message to a channel (the action lane; a "
                        "bounded side-effecting write)."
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
                    "name": "Team",
                    "capabilities": ["list_teams"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Channel",
                    "capabilities": ["list_channels"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Message",
                    "capabilities": ["list_channel_messages", "post_message"],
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

        if capability == "list_teams":
            return ExecutionPlan(
                plan_id="teams-list",
                capability=capability,
                partitions=(PlanPartition(key="teams", bounds={}),),
                batch_size=page_size,
                hints={"page_size": page_size, "max_events": max_events, "resumable": False},
            )

        if capability == "list_channels":
            team_id = self._resolve_team(config, input)
            return ExecutionPlan(
                plan_id=f"teams-channels-{team_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"teams/{team_id}/channels", bounds={"team_id": team_id}
                    ),
                ),
                batch_size=page_size,
                hints={
                    "team_id": team_id,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )

        if capability == "list_channel_messages":
            team_id = self._resolve_team(config, input)
            channel_id = self._resolve_channel(config, input)
            return ExecutionPlan(
                plan_id=f"teams-messages-{team_id}-{channel_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"teams/{team_id}/channels/{channel_id}/messages",
                        bounds={"team_id": team_id, "channel_id": channel_id},
                    ),
                ),
                batch_size=page_size,
                hints={
                    "team_id": team_id,
                    "channel_id": channel_id,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )

        if capability == "post_message":
            team_id = self._resolve_team(config, input)
            channel_id = self._resolve_channel(config, input)
            text = input.get("text")
            if not isinstance(text, str) or not text:
                raise ConfigError("post_message requires a non-empty 'text'")
            content_type = str(input.get("content_type", "text"))
            if content_type not in ("text", "html"):
                raise ConfigError("content_type must be 'text' or 'html'")
            return ExecutionPlan(
                plan_id=f"teams-post-{team_id}-{channel_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"teams/{team_id}/channels/{channel_id}/post",
                        bounds={"team_id": team_id, "channel_id": channel_id},
                    ),
                ),
                hints={
                    "team_id": team_id,
                    "channel_id": channel_id,
                    "text": text,
                    "content_type": content_type,
                },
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

        if plan.capability == "list_teams":
            async for rec in self._paginate(plan, f"{base}/teams", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_channels":
            team_id = plan.hints["team_id"]
            async for rec in self._paginate(
                plan, f"{base}/teams/{team_id}/channels", headers
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_channel_messages":
            team_id = plan.hints["team_id"]
            channel_id = plan.hints["channel_id"]
            async for rec in self._paginate(
                plan,
                f"{base}/teams/{team_id}/channels/{channel_id}/messages",
                headers,
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "post_message":
            team_id = plan.hints["team_id"]
            channel_id = plan.hints["channel_id"]
            payload = {
                "body": {
                    "contentType": plan.hints["content_type"],
                    "content": plan.hints["text"],
                }
            }
            resp = await self._http_client().post(
                f"{base}/teams/{team_id}/channels/{channel_id}/messages",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {
                "ok": True,
                "id": body.get("id", ""),
                "team_id": team_id,
                "channel_id": channel_id,
                "message": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"teams-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "teams"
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

    def _resolve_team(self, config: ConnectionConfig, input: dict[str, Any]) -> str:
        team_id = str(
            input.get("team_id", config.values.get("default_team_id", "")) or ""
        )
        if not team_id:
            raise ConfigError(
                "a 'team_id' is required (or set default_team_id in config)"
            )
        return team_id

    def _resolve_channel(self, config: ConnectionConfig, input: dict[str, Any]) -> str:
        channel_id = str(
            input.get("channel_id", config.values.get("default_channel_id", "")) or ""
        )
        if not channel_id:
            raise ConfigError(
                "a 'channel_id' is required (or set default_channel_id in config)"
            )
        return channel_id

    async def _access_token(self, context: RunContext, config: ConnectionConfig) -> str:
        ref = config.secret_refs.get("client_secret")
        if ref is None:
            raise AuthError("client_secret is required")
        if context.secrets is None:
            raise AuthError("client_secret secret_ref supplied but no resolver injected")
        client_secret = await context.secrets.resolve(ref)
        if not isinstance(client_secret, str) or not client_secret:
            raise AuthError("resolved client_secret was empty")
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
        raise AuthError(f"teams auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("teams resource not found")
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
    "HTTPClient",
    "HTTPResponse",
    "MicrosoftTeamsConnector",
]
