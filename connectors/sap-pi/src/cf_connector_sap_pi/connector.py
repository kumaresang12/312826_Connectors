"""SapPiConnector — 9-method canonical contract impl (ERP integration lane).

Design notes
------------

* Wave 2 **SAP PI / PO** (Process Integration / Process Orchestration) connector
  for **interface message monitoring** (the landscape's SAP PI/PO row, R →
  Action). Reads enumerate integration messages from the Adapter Message
  Monitoring surface and fetch a single message; the one action *reprocesses*
  (resend / restart) a failed message.
* **Scope guardrail**: the action is limited to non-destructive reprocessing —
  ``resend`` or ``restart`` only. ``cancel`` / ``delete`` / ``expire`` are
  rejected in ``plan``, so the connector can't purge or cancel messages.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch a PI/PO domain. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is HTTP Basic** with a PI/PO technical user (``username`` in config +
  Vault-held ``password``).
* ``list_messages`` is BATCH (time-windowed, cursor pagination); ``get_message``
  is a single fetch; ``reprocess_message`` is the action lane.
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

DEFAULT_MESSAGES_PATH = "/mdt/messages"
DEFAULT_REPROCESS_PATH = "/mdt/messages/reprocess"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
ALLOWED_ACTIONS = ("resend", "restart")
_LIST_KEYS = ("messages", "data", "items", "results", "value")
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


class SapPiConnector(ConnectorPlugin):
    """SAP PI/PO message-monitoring connector (Basic auth, reads + reprocess)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="sap-pi",
            version="0.1.0",
            display_name="SAP PI/PO (Message Monitoring)",
            description=(
                "SAP Process Integration / Orchestration interface monitoring. "
                "list_messages enumerates integration messages over a time "
                "window (cursor pagination); get_message fetches one; "
                "reprocess_message is the action lane (resend/restart only — no "
                "cancel/delete). Auth is HTTP Basic with a PI/PO technical user."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="PI/PO domain base URL, e.g. https://po.example.com.",
                    ),
                    ConfigField(
                        name="messages_path",
                        type="string",
                        required=False,
                        default=DEFAULT_MESSAGES_PATH,
                        description="Message-monitoring path (default /mdt/messages).",
                    ),
                    ConfigField(
                        name="reprocess_path",
                        type="string",
                        required=False,
                        default=DEFAULT_REPROCESS_PATH,
                        description="Reprocess action path (default /mdt/messages/reprocess).",
                    ),
                    ConfigField(
                        name="username",
                        type="string",
                        required=True,
                        description="PI/PO technical/monitoring user.",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Messages requested per page (1..1000).",
                    ),
                    ConfigField(
                        name="password",
                        type="secret",
                        required=True,
                        description="PI/PO user password (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_messages",
                    display_name="List messages",
                    description=(
                        "Enumerate integration messages over a time window, "
                        "following cursor pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_message",
                    display_name="Get message",
                    description="Fetch a single message by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="reprocess_message",
                    display_name="Reprocess message",
                    description=(
                        "Resend or restart a failed message (the action lane). "
                        "No cancel/delete."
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
        username = config.values.get("username")
        if not isinstance(username, str) or not username:
            raise ConfigError("username is required")
        page_size = config.values.get("page_size", DEFAULT_PAGE_SIZE)
        try:
            ps = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ConfigError("page_size must be an integer") from exc
        if not (1 <= ps <= MAX_PAGE_SIZE):
            raise ConfigError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if "password" not in config.secret_refs:
            raise ConfigError("password secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "base_url": str(config.values.get("base_url", "")),
            "objects": [
                {
                    "name": "Message",
                    "capabilities": [
                        "list_messages",
                        "get_message",
                        "reprocess_message",
                    ],
                    "id_field": "message_id",
                    "cursor_field": "log_end_time",
                }
            ],
        }

    # ---------------- 4. plan ----------------

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        if capability == "list_messages":
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            return ExecutionPlan(
                plan_id="sap-pi-list-messages",
                capability=capability,
                partitions=(PlanPartition(key="messages", bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "status": input.get("status"),
                    "interface": input.get("interface"),
                    "from_time": input.get("from_time"),
                    "to_time": input.get("to_time"),
                    "max_events": input.get("max_events"),
                    "resumable": False,
                },
            )

        if capability == "get_message":
            message_id = input.get("message_id")
            if not isinstance(message_id, str) or not message_id:
                raise ConfigError("get_message requires a non-empty 'message_id'")
            return ExecutionPlan(
                plan_id=f"sap-pi-get-{message_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"messages/{message_id}",
                        bounds={"message_id": message_id},
                    ),
                ),
                hints={"message_id": message_id},
            )

        if capability == "reprocess_message":
            message_id = input.get("message_id")
            if not isinstance(message_id, str) or not message_id:
                raise ConfigError("reprocess_message requires a non-empty 'message_id'")
            action = str(input.get("action", "resend")).lower()
            if action not in ALLOWED_ACTIONS:
                raise ConfigError(
                    f"reprocess_message action must be one of {ALLOWED_ACTIONS}; "
                    f"destructive actions (cancel/delete) are not allowed"
                )
            return ExecutionPlan(
                plan_id=f"sap-pi-reprocess-{message_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"reprocess/{message_id}",
                        bounds={"message_id": message_id},
                    ),
                ),
                hints={
                    "message_id": message_id,
                    "action": action,
                    "note": input.get("note"),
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
        headers = await self._auth_headers(context, config)
        base = self._base_url(config)

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_messages":
            path = str(config.values.get("messages_path", DEFAULT_MESSAGES_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_message":
            path = str(config.values.get("messages_path", DEFAULT_MESSAGES_PATH))
            message_id = plan.hints["message_id"]
            resp = await self._http_client().get(
                f"{base}{path}/{message_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"message {message_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "reprocess_message":
            path = str(config.values.get("reprocess_path", DEFAULT_REPROCESS_PATH))
            payload: dict[str, Any] = {
                "message_id": plan.hints["message_id"],
                "action": plan.hints["action"],
            }
            if plan.hints.get("note"):
                payload["note"] = plan.hints["note"]
            resp = await self._http_client().post(
                f"{base}{path}",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {
                "ok": True,
                "operation": "reprocess",
                "action": plan.hints["action"],
                "message_id": plan.hints["message_id"],
                "result": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"sap-pi-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "messages"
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
        ref = config.secret_refs.get("password")
        if ref is None:
            raise AuthError("password secret ref is required")
        if context.secrets is None:
            raise AuthError("password secret_ref supplied but no resolver injected")
        password = await context.secrets.resolve(ref)
        if not isinstance(password, str) or not password:
            raise AuthError("resolved password was empty")
        username = str(config.values["username"])
        basic = base64.b64encode(f"{username}:{password}".encode()).decode()
        return {"Accept": "application/json", "Authorization": f"Basic {basic}"}

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        cap = _cap(plan.hints.get("max_events"))
        cursor: str | None = None
        emitted = 0
        while True:
            params: dict[str, Any] = {"page_size": page_size, "limit": page_size}
            for key, hint in (
                ("status", "status"),
                ("interface", "interface"),
                ("from_time", "from_time"),
                ("to_time", "to_time"),
            ):
                value = plan.hints.get(hint)
                if isinstance(value, str) and value:
                    params[key] = value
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
            "sap-pi throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"sap-pi auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("sap-pi resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"sap-pi upstream {resp.status_code}")
    raise TerminalError(f"sap-pi rejected the request: HTTP {resp.status_code}")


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
            f"poison record encountered: {record.get('message_id', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "SapPiConnector",
]
