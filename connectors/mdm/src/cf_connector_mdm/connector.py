"""MdmConnector — 9-method canonical contract impl (Endpoint / MDM lane).

Design notes
------------

* A vendor-agnostic **Mobile Device Management** connector over a management
  REST API (Workspace ONE / Jamf / SOTI / Ivanti style) — the landscape's MDM
  row (R / Action). Reads enumerate the managed mobile estate; the single
  action sends a **bounded, non-destructive device command** (lock, sync,
  clear-passcode, restart, locate) — never a wipe/enterprise-wipe/retire.
* **Scope guardrail**: destructive commands (WIPE / ERASE / RETIRE / UNENROLL)
  are explicitly rejected in ``plan`` so a caller can't turn this into a fleet
  kill-switch.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch an MDM server. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is OAuth2 client-credentials**: the Vault-held ``client_secret`` is
  resolved at run time and exchanged at ``token_url`` (form-encoded
  ``grant_type=client_credentials`` with ``client_id`` / ``client_secret`` in
  the body); every API call then carries ``Authorization: Bearer <token>``.
* ``list_devices`` is BATCH (offset-paginates a flexible envelope);
  ``get_device`` is a single fetch. ``send_device_command`` is the action lane.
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

DEFAULT_DEVICES_PATH = "/devices"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
_LIST_KEYS = ("data", "items", "results", "devices", "Devices")
_VALID_COMMANDS = frozenset(
    {"LOCK", "CLEAR_PASSCODE", "SYNC", "RESTART", "LOCATE", "SHUT_DOWN"}
)
# Explicitly forbidden even if a caller upper-cases them differently.
_FORBIDDEN_COMMANDS = frozenset(
    {"WIPE", "ENTERPRISE_WIPE", "ERASE", "RETIRE", "UNENROLL", "FULL_WIPE"}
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


class MdmConnector(ConnectorPlugin):
    """MDM connector (OAuth2 client-credentials, reads + bounded command)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="mdm",
            version="0.1.0",
            display_name="MDM (Mobile Device Management)",
            description=(
                "Vendor-agnostic MDM connector (Workspace ONE / Jamf / SOTI / "
                "Ivanti style). list_devices and get_device are the read side; "
                "send_device_command is the bounded action lane (lock, sync, "
                "clear-passcode, restart, locate) — wipe/retire are refused. "
                "Auth is OAuth2 client-credentials."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="MDM management API base URL.",
                    ),
                    ConfigField(
                        name="token_url",
                        type="string",
                        required=True,
                        description="OAuth2 token endpoint (client-credentials).",
                    ),
                    ConfigField(
                        name="client_id",
                        type="string",
                        required=True,
                        description="OAuth client id.",
                    ),
                    ConfigField(
                        name="scope",
                        type="string",
                        required=False,
                        default="",
                        description="Optional OAuth scope requested at the token endpoint.",
                    ),
                    ConfigField(
                        name="devices_path",
                        type="string",
                        required=False,
                        default=DEFAULT_DEVICES_PATH,
                        description="Path (relative to base_url) for device resources.",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Devices requested per page (1..1000).",
                    ),
                    ConfigField(
                        name="client_secret",
                        type="secret",
                        required=True,
                        description="OAuth client secret (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_devices",
                    display_name="List devices",
                    description="Enumerate managed devices, following offset pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_device",
                    display_name="Get device",
                    description="Fetch a single managed device by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="send_device_command",
                    display_name="Send device command",
                    description=(
                        "Send a bounded, non-destructive command to a device "
                        "(LOCK, CLEAR_PASSCODE, SYNC, RESTART, LOCATE, "
                        "SHUT_DOWN). Wipe/retire are refused."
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
        for key in ("base_url", "token_url"):
            url = config.values.get(key)
            if not isinstance(url, str) or not url.startswith("https://"):
                raise ConfigError(f"{key} must be an https URL")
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
            "base_url": str(config.values.get("base_url", "")),
            "objects": [
                {
                    "name": "Device",
                    "capabilities": [
                        "list_devices",
                        "get_device",
                        "send_device_command",
                    ],
                    "id_field": "id",
                    "cursor_field": None,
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
        if capability == "list_devices":
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            return ExecutionPlan(
                plan_id="mdm-list-devices",
                capability=capability,
                partitions=(PlanPartition(key="devices", bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "platform": input.get("platform"),
                    "compliance": input.get("compliance"),
                    "resumable": False,
                },
            )

        if capability == "get_device":
            device_id = input.get("device_id")
            if not isinstance(device_id, str) or not device_id:
                raise ConfigError("get_device requires a non-empty 'device_id'")
            return ExecutionPlan(
                plan_id=f"mdm-get-{device_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"devices/{device_id}", bounds={"device_id": device_id}
                    ),
                ),
                hints={"device_id": device_id},
            )

        if capability == "send_device_command":
            device_id = input.get("device_id")
            if not isinstance(device_id, str) or not device_id:
                raise ConfigError("send_device_command requires a non-empty 'device_id'")
            command = input.get("command")
            if not isinstance(command, str) or not command:
                raise ConfigError("send_device_command requires a 'command'")
            normalized = command.strip().upper()
            if normalized in _FORBIDDEN_COMMANDS:
                raise ConfigError(
                    f"command {command!r} is a destructive operation and is refused"
                )
            if normalized not in _VALID_COMMANDS:
                raise ConfigError(
                    f"command must be one of {sorted(_VALID_COMMANDS)}"
                )
            return ExecutionPlan(
                plan_id=f"mdm-command-{device_id}-{normalized}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"devices/{device_id}/commands",
                        bounds={"device_id": device_id},
                    ),
                ),
                hints={"device_id": device_id, "command": normalized},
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
        devices_path = str(config.values.get("devices_path", DEFAULT_DEVICES_PATH))

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_devices":
            async for rec in self._paginate(plan, f"{base}{devices_path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_device":
            device_id = plan.hints["device_id"]
            resp = await self._http_client().get(
                f"{base}{devices_path}/{device_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"mdm device {device_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "send_device_command":
            device_id = plan.hints["device_id"]
            command = plan.hints["command"]
            resp = await self._http_client().post(
                f"{base}{devices_path}/{device_id}/commands",
                headers={**headers, "Content-Type": "application/json"},
                json={"command": command},
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {
                "ok": True,
                "device_id": device_id,
                "command": command,
                "result": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"mdm-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "devices"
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
        token_url = str(config.values["token_url"])
        form: dict[str, Any] = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
        scope = config.values.get("scope")
        if isinstance(scope, str) and scope:
            form["scope"] = scope
        resp = await self._http_client().post(
            token_url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=form,
        )
        _classify_http(resp, context="token")
        token = resp.body.get("access_token") if isinstance(resp.body, dict) else None
        if not isinstance(token, str) or not token:
            raise AuthError("mdm token endpoint returned no access_token")
        return token

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        cap = _cap(plan.hints.get("max_events"))
        platform = plan.hints.get("platform")
        compliance = plan.hints.get("compliance")
        offset = 0
        emitted = 0
        while True:
            params: dict[str, Any] = {"limit": page_size, "offset": offset}
            if isinstance(platform, str) and platform:
                params["platform"] = platform
            if isinstance(compliance, str) and compliance:
                params["compliance"] = compliance
            resp = await self._http_client().get(url, headers=headers, params=params)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            items = _extract_list(body)
            if not items:
                return
            for item in items:
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            total = _total(body)
            offset += len(items)
            if total is not None:
                if offset >= total:
                    return
            elif len(items) < page_size:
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


def _total(body: dict[str, Any]) -> int | None:
    for key in ("total", "totalCount", "total_count", "totalResults"):
        value = body.get(key)
        if isinstance(value, int):
            return value
    meta = body.get("meta")
    if isinstance(meta, dict):
        for key in ("total", "totalCount", "total_count"):
            value = meta.get(key)
            if isinstance(value, int):
                return value
    return None


def _classify_http(resp: HTTPResponse, *, context: str = "api") -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "mdm throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"mdm auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("mdm resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"mdm upstream {resp.status_code}")
    raise TerminalError(f"mdm rejected the request: HTTP {resp.status_code}")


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
    "MdmConnector",
]
