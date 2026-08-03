"""SlackConnector — 9-method canonical contract impl (collaboration lane).

Design notes
------------

* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol, so
  unit tests inject a fake and never touch Slack. The ``_HttpxClient`` fallback
  is only used when the runtime hasn't wired an alternative.
* **Auth is a Slack bot token** (``xoxb-…``) presented as
  ``Authorization: Bearer <token>``. The token is a Vault-backed secret.
* Slack's Web API is unusual: it returns **HTTP 200 with a JSON body carrying
  ``{"ok": false, "error": "..."}``** for logical failures, and uses
  **cursor pagination** via ``response_metadata.next_cursor`` (empty ⇒ done).
  :func:`_classify_slack` maps *both* the HTTP status and the ``ok``/``error``
  body onto the SDK error taxonomy (ADR-0003).
* Read capabilities: ``list_channels``, ``list_users``, ``get_channel_history``
  (all cursor-paginated). ``post_message`` is the single *action* capability
  (``chat.postMessage``) — a bounded side-effecting write.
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

DEFAULT_BASE_URL = "https://slack.com/api"
DEFAULT_PAGE_SIZE = 100
#: Slack caps ``limit`` at 1000 on most cursor-paginated methods.
MAX_PAGE_SIZE = 1000
_HTTP_SERVER_ERROR_MIN = 500
_HTTP_SERVER_ERROR_MAX = 600

#: Slack ``error`` codes we treat as auth failures.
_AUTH_ERRORS = frozenset(
    {"invalid_auth", "not_authed", "account_inactive", "token_revoked",
     "token_expired", "no_permission", "missing_scope", "not_allowed_token_type"}
)
#: Slack ``error`` codes we treat as not-found.
_NOT_FOUND_ERRORS = frozenset(
    {"channel_not_found", "user_not_found", "users_not_found", "not_in_channel",
     "message_not_found", "unknown_method"}
)
#: Slack ``error`` codes we treat as retryable rate-limit signals.
_RATE_LIMIT_ERRORS = frozenset({"ratelimited", "rate_limited"})
#: Slack ``error`` codes we treat as transient.
_TRANSIENT_ERRORS = frozenset({"service_unavailable", "internal_error", "fatal_error"})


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


class SlackConnector(ConnectorPlugin):
    """Slack Web API connector (bot token, read + post)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="slack",
            version="0.1.0",
            display_name="Slack",
            description=(
                "Slack Web API connector. list_channels / list_users / "
                "get_channel_history page over Slack's cursor pagination; "
                "post_message (chat.postMessage) is the action lane. Auth is a "
                "Slack bot token (xoxb-…)."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=False,
                        default=DEFAULT_BASE_URL,
                        description="Slack Web API base URL.",
                    ),
                    ConfigField(
                        name="default_channel",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "Default channel id for post_message/"
                            "get_channel_history when the caller omits one."
                        ),
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per page (limit, 1..1000).",
                    ),
                    ConfigField(
                        name="bot_token",
                        type="secret",
                        required=True,
                        description="Slack bot token xoxb-… (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_channels",
                    display_name="List channels",
                    description=(
                        "Enumerate conversations (conversations.list), following "
                        "Slack cursor pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_users",
                    display_name="List users",
                    description=(
                        "Enumerate workspace users (users.list), following "
                        "Slack cursor pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_channel_history",
                    display_name="Get channel history",
                    description=(
                        "Page a channel's messages (conversations.history) by "
                        "channel id, following Slack cursor pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="post_message",
                    display_name="Post message",
                    description=(
                        "Post a message to a channel (chat.postMessage) — the "
                        "action lane; a bounded side-effecting write."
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
        page_size = config.values.get("page_size", DEFAULT_PAGE_SIZE)
        try:
            ps = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ConfigError("page_size must be an integer") from exc
        if not (1 <= ps <= MAX_PAGE_SIZE):
            raise ConfigError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if "bot_token" not in config.secret_refs:
            raise ConfigError("bot_token secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "default_channel": str(config.values.get("default_channel", "")),
            "objects": [
                {
                    "name": "Channel",
                    "capabilities": ["list_channels", "get_channel_history"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "User",
                    "capabilities": ["list_users"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Message",
                    "capabilities": ["get_channel_history", "post_message"],
                    "id_field": "ts",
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
        if capability in ("list_channels", "list_users"):
            resource = "channels" if capability == "list_channels" else "users"
            return ExecutionPlan(
                plan_id=f"slack-{resource}",
                capability=capability,
                partitions=(PlanPartition(key=resource, bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )
        if capability == "get_channel_history":
            channel = str(
                input.get("channel", config.values.get("default_channel", "")) or ""
            )
            if not channel:
                raise ConfigError(
                    "get_channel_history requires a 'channel' (or a "
                    "default_channel in config)"
                )
            return ExecutionPlan(
                plan_id=f"slack-history-{channel}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"history/{channel}", bounds={"channel": channel}),
                ),
                batch_size=page_size,
                hints={
                    "channel": channel,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )
        if capability == "post_message":
            channel = str(
                input.get("channel", config.values.get("default_channel", "")) or ""
            )
            text = input.get("text")
            if not channel:
                raise ConfigError(
                    "post_message requires a 'channel' (or a default_channel in config)"
                )
            if not isinstance(text, str) or not text:
                raise ConfigError("post_message requires a non-empty 'text'")
            return ExecutionPlan(
                plan_id=f"slack-post-{channel}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"post/{channel}", bounds={"channel": channel}),
                ),
                hints={
                    "channel": channel,
                    "text": text,
                    "thread_ts": input.get("thread_ts"),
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
        token = await self._resolve_token(context, config)
        headers = {"Authorization": f"Bearer {token}"}
        base = self._base_url(config)

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_channels":
            async for rec in self._paginate(
                plan, f"{base}/conversations.list", headers, "channels"
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_users":
            async for rec in self._paginate(
                plan, f"{base}/users.list", headers, "members"
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_channel_history":
            channel = str(plan.hints["channel"])
            async for rec in self._paginate(
                plan,
                f"{base}/conversations.history",
                headers,
                "messages",
                extra_params={"channel": channel},
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "post_message":
            payload = {"channel": plan.hints["channel"], "text": plan.hints["text"]}
            thread_ts = plan.hints.get("thread_ts")
            if isinstance(thread_ts, str) and thread_ts:
                payload["thread_ts"] = thread_ts
            resp = await self._http_client().post(
                f"{base}/chat.postMessage",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            body = _classify_slack(resp)
            yield {
                "ok": True,
                "channel": body.get("channel", plan.hints["channel"]),
                "ts": body.get("ts", ""),
                "message": body.get("message", {}),
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"slack-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "channels"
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

    async def _resolve_token(
        self, context: RunContext, config: ConnectionConfig
    ) -> str:
        ref = config.secret_refs.get("bot_token")
        if ref is None:
            raise AuthError("bot_token secret ref is required")
        if context.secrets is None:
            raise AuthError("bot_token secret_ref supplied but no resolver injected")
        value = await context.secrets.resolve(ref)
        if not isinstance(value, str) or not value:
            raise AuthError("resolved bot_token was empty")
        return value

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
        list_key: str,
        *,
        extra_params: dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        cap = _cap(plan.hints.get("max_events"))
        params: dict[str, Any] = {"limit": page_size}
        if extra_params:
            params.update(extra_params)

        cursor: str | None = None
        emitted = 0
        while True:
            call_params = dict(params)
            if cursor:
                call_params["cursor"] = cursor
            resp = await self._http_client().get(url, headers=headers, params=call_params)
            body = _classify_slack(resp)
            values = body.get(list_key)
            items = values if isinstance(values, list) else []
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


def _next_cursor(body: dict[str, Any]) -> str | None:
    meta = body.get("response_metadata")
    if isinstance(meta, dict):
        cur = meta.get("next_cursor")
        if isinstance(cur, str) and cur:
            return cur
    return None


def _classify_slack(resp: HTTPResponse) -> dict[str, Any]:
    """Map a Slack response (HTTP status + ``ok`` body) to the taxonomy.

    Returns the JSON body on success. Slack answers HTTP 200 with
    ``{"ok": false, "error": ...}`` for logical failures, so both layers are
    checked (ADR-0003).
    """
    status = resp.status_code
    if status == 429:
        raise RateLimitedError(
            "slack throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if status in (401, 403):
        raise AuthError(f"slack auth failed: HTTP {status}")
    if _HTTP_SERVER_ERROR_MIN <= status < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"slack upstream {status}")
    if status >= 400:
        raise TerminalError(f"slack rejected the request: HTTP {status}")

    body = resp.body if isinstance(resp.body, dict) else {}
    if body.get("ok") is True:
        return body

    error = str(body.get("error", "unknown_error"))
    if error in _RATE_LIMIT_ERRORS:
        raise RateLimitedError(f"slack throttled: {error}")
    if error in _AUTH_ERRORS:
        raise AuthError(f"slack auth failed: {error}")
    if error in _NOT_FOUND_ERRORS:
        raise NotFoundError(f"slack resource not found: {error}")
    if error in _TRANSIENT_ERRORS:
        raise TransientTargetError(f"slack transient: {error}")
    raise TerminalError(f"slack rejected the request: {error}")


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
            f"poison record encountered: {record.get('id', record.get('ts', '<unknown>'))!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "SlackConnector",
]
