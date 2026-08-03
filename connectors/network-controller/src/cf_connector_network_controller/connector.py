"""NetworkControllerConnector — 9-method canonical contract impl (Network lane).

Design notes
------------

* Vendor-agnostic **network management / controller** connector over a
  controller REST API (Cisco Catalyst Center/DNA-C · Meraki Dashboard · Arista
  CloudVision · Juniper Mist style) — the landscape's "Network management /
  controller" row (R / Action, W3). This is the **highest blast-radius** lane
  ("graduates last"), so the action surface is deliberately tiny.
* Reads enumerate managed devices, fetch one device, and list a device's
  interfaces. The single action toggles a **single interface's admin state**
  (``up`` / ``down``) — nothing fleet-wide, no config push, no reload/reboot,
  no firmware ops.
* **Scope guardrail**: ``set_interface_admin_state`` accepts only ``up`` or
  ``down`` for exactly one (device, interface) pair; any other verb is rejected
  in ``plan``.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch a controller. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is an API key / token** presented via a configurable header (default
  ``Authorization: Bearer <key>``), Vault-backed.
* ``list_devices`` / ``list_interfaces`` are BATCH (cursor pagination);
  ``get_device`` is a single fetch; ``set_interface_admin_state`` is the action
  lane.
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
DEFAULT_KEY_HEADER = "Authorization"
DEFAULT_KEY_PREFIX = "Bearer "
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
ALLOWED_ADMIN_STATES = ("up", "down")
_LIST_KEYS = ("data", "items", "results", "devices", "interfaces", "value")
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


class NetworkControllerConnector(ConnectorPlugin):
    """Network controller connector (API key, device reads + bounded port toggle)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="network-controller",
            version="0.1.0",
            display_name="Network Controller",
            description=(
                "Vendor-agnostic network management / controller (Cisco "
                "Catalyst Center · Meraki · Arista CloudVision · Juniper Mist "
                "style). list_devices, get_device, and list_interfaces are the "
                "read side; set_interface_admin_state is the bounded action "
                "lane (toggle one port up/down — no config push, reload, or "
                "firmware ops). Highest blast radius; graduates last."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="Network controller API base URL.",
                    ),
                    ConfigField(
                        name="devices_path",
                        type="string",
                        required=False,
                        default=DEFAULT_DEVICES_PATH,
                        description="Path (relative to base_url) for devices.",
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
                        description="Network controller API key / token (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_devices",
                    display_name="List devices",
                    description="Enumerate managed network devices, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_device",
                    display_name="Get device",
                    description="Fetch a single device by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="list_interfaces",
                    display_name="List interfaces",
                    description=(
                        "Enumerate a device's interfaces, following pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="set_interface_admin_state",
                    display_name="Set interface admin state",
                    description=(
                        "Toggle a single interface up/down (the action lane). "
                        "No config push, reload, or firmware ops."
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
                    "name": "Device",
                    "capabilities": ["list_devices", "get_device"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Interface",
                    "capabilities": [
                        "list_interfaces",
                        "set_interface_admin_state",
                    ],
                    "id_field": "name",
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
        if capability == "list_devices":
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            return ExecutionPlan(
                plan_id="network-controller-list-devices",
                capability=capability,
                partitions=(PlanPartition(key="devices", bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "status": input.get("status"),
                    "site": input.get("site"),
                    "max_events": input.get("max_events"),
                    "resumable": False,
                },
            )

        if capability == "get_device":
            device_id = input.get("device_id")
            if not isinstance(device_id, str) or not device_id:
                raise ConfigError("get_device requires a non-empty 'device_id'")
            return ExecutionPlan(
                plan_id=f"network-controller-get-{device_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"devices/{device_id}", bounds={"device_id": device_id}
                    ),
                ),
                hints={"device_id": device_id},
            )

        if capability == "list_interfaces":
            device_id = input.get("device_id")
            if not isinstance(device_id, str) or not device_id:
                raise ConfigError("list_interfaces requires a non-empty 'device_id'")
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            return ExecutionPlan(
                plan_id=f"network-controller-interfaces-{device_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"devices/{device_id}/interfaces",
                        bounds={"device_id": device_id},
                    ),
                ),
                batch_size=page_size,
                hints={
                    "device_id": device_id,
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "resumable": False,
                },
            )

        if capability == "set_interface_admin_state":
            device_id = input.get("device_id")
            if not isinstance(device_id, str) or not device_id:
                raise ConfigError(
                    "set_interface_admin_state requires a non-empty 'device_id'"
                )
            interface = input.get("interface")
            if not isinstance(interface, str) or not interface:
                raise ConfigError(
                    "set_interface_admin_state requires a non-empty 'interface'"
                )
            admin_state = str(input.get("admin_state", "")).lower()
            if admin_state not in ALLOWED_ADMIN_STATES:
                raise ConfigError(
                    "set_interface_admin_state admin_state must be one of "
                    f"{ALLOWED_ADMIN_STATES}"
                )
            return ExecutionPlan(
                plan_id=f"network-controller-admin-{device_id}-{interface}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"devices/{device_id}/interfaces/{interface}",
                        bounds={"device_id": device_id, "interface": interface},
                    ),
                ),
                hints={
                    "device_id": device_id,
                    "interface": interface,
                    "admin_state": admin_state,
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
                raise NotFoundError(f"device {device_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "list_interfaces":
            device_id = plan.hints["device_id"]
            url = f"{base}{devices_path}/{device_id}/interfaces"
            async for rec in self._paginate(plan, url, headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "set_interface_admin_state":
            device_id = plan.hints["device_id"]
            interface = plan.hints["interface"]
            url = f"{base}{devices_path}/{device_id}/interfaces/{interface}/admin-state"
            payload: dict[str, Any] = {"admin_state": plan.hints["admin_state"]}
            if plan.hints.get("note"):
                payload["note"] = plan.hints["note"]
            resp = await self._http_client().post(
                url,
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {
                "ok": True,
                "operation": "set_interface_admin_state",
                "device_id": device_id,
                "interface": interface,
                "admin_state": plan.hints["admin_state"],
                "result": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"network-controller-{context.run_id}"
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
        site = plan.hints.get("site")
        cursor: str | None = None
        emitted = 0
        while True:
            params: dict[str, Any] = {"page_size": page_size, "limit": page_size}
            if isinstance(status, str) and status:
                params["status"] = status
            if isinstance(site, str) and site:
                params["site"] = site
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
            "network-controller throttled",
            retry_after_seconds=_retry_after(resp.headers),
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"network-controller auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("network-controller resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"network-controller upstream {resp.status_code}")
    raise TerminalError(
        f"network-controller rejected the request: HTTP {resp.status_code}"
    )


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
    "NetworkControllerConnector",
]
