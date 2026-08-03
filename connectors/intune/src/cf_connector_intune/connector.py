"""IntuneConnector — 9-method canonical contract impl (Endpoint / EUC lane).

Design notes
------------

* Wave 2 **Endpoint management** connector for **Microsoft Intune** over
  Microsoft Graph ``deviceManagement`` (the landscape's "Endpoint management
  (SCCM/Intune-class)" row, R / Action). Reads enumerate managed devices and
  compliance policies; the action lane triggers a device **sync** — the safe,
  non-destructive remote action. Deliberately no ``wipe`` / ``retire`` (those
  are destructive and out of scope).
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch Graph. The ``_HttpxClient`` fallback is
  only used when the runtime hasn't wired an alternative.
* **Auth is Microsoft Entra client-credentials** (application permissions:
  ``DeviceManagementManagedDevices.Read.All`` /
  ``DeviceManagementConfiguration.Read.All``, plus
  ``DeviceManagementManagedDevices.PrivilegedOperations.All`` for sync) — the
  same app-only flow the ``entra-id`` / ``sharepoint`` connectors use.
* ``list_managed_devices`` / ``list_compliance_policies`` are BATCH (paginate
  Graph's ``@odata.nextLink``); ``get_managed_device`` is a single fetch.
  ``sync_device`` is the action lane.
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
DEFAULT_PAGE_SIZE = 100
#: Graph caps $top on deviceManagement collections at 1000.
MAX_PAGE_SIZE = 1000
DEFAULT_DEVICE_SELECT = (
    "id,deviceName,operatingSystem,osVersion,complianceState,"
    "managedDeviceOwnerType,userPrincipalName,lastSyncDateTime,serialNumber"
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


class IntuneConnector(ConnectorPlugin):
    """Microsoft Intune endpoint connector (Entra app-only, reads + sync)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="intune",
            version="0.1.0",
            display_name="Microsoft Intune (Endpoint)",
            description=(
                "Microsoft Intune endpoint management over Graph "
                "deviceManagement. list_managed_devices / "
                "list_compliance_policies page Graph's @odata.nextLink; "
                "get_managed_device is a single fetch; sync_device is the safe "
                "action lane (no wipe/retire). Auth is Entra client-credentials."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="tenant_id",
                        type="string",
                        required=True,
                        description=(
                            "Entra (Azure AD) tenant id — a GUID or verified "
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
                        name="device_select",
                        type="string",
                        required=False,
                        default=DEFAULT_DEVICE_SELECT,
                        description=(
                            "Comma-separated Graph $select projection for device "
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
                    name="list_managed_devices",
                    display_name="List managed devices",
                    description=(
                        "Enumerate Intune managed devices with a bounded $select "
                        "projection, following Graph's @odata.nextLink."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_compliance_policies",
                    display_name="List compliance policies",
                    description=(
                        "Enumerate device compliance policies, following Graph's "
                        "@odata.nextLink pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_managed_device",
                    display_name="Get one managed device",
                    description="Fetch a single managed device by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="sync_device",
                    display_name="Sync a managed device",
                    description=(
                        "Trigger a device check-in / policy sync (the safe "
                        "action lane; no wipe/retire)."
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
                    "name": "ManagedDevice",
                    "capabilities": [
                        "list_managed_devices",
                        "get_managed_device",
                        "sync_device",
                    ],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "CompliancePolicy",
                    "capabilities": ["list_compliance_policies"],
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
        if capability == "list_managed_devices":
            return ExecutionPlan(
                plan_id="intune-managed-devices",
                capability=capability,
                partitions=(PlanPartition(key="managedDevices", bounds={}),),
                batch_size=page_size,
                hints={
                    "resource": "deviceManagement/managedDevices",
                    "page_size": page_size,
                    "max_events": max_events,
                    "select": True,
                    "resumable": False,
                },
            )
        if capability == "list_compliance_policies":
            return ExecutionPlan(
                plan_id="intune-compliance-policies",
                capability=capability,
                partitions=(PlanPartition(key="deviceCompliancePolicies", bounds={}),),
                batch_size=page_size,
                hints={
                    "resource": "deviceManagement/deviceCompliancePolicies",
                    "page_size": page_size,
                    "max_events": max_events,
                    "select": False,
                    "resumable": False,
                },
            )
        if capability == "get_managed_device":
            device_id = input.get("device_id")
            if not isinstance(device_id, str) or not device_id:
                raise ConfigError("get_managed_device requires a non-empty 'device_id'")
            return ExecutionPlan(
                plan_id=f"intune-get-device-{device_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"managedDevices/{device_id}",
                        bounds={"device_id": device_id},
                    ),
                ),
                hints={"device_id": device_id},
            )
        if capability == "sync_device":
            device_id = input.get("device_id")
            if not isinstance(device_id, str) or not device_id:
                raise ConfigError("sync_device requires a non-empty 'device_id'")
            return ExecutionPlan(
                plan_id=f"intune-sync-{device_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"managedDevices/{device_id}/sync",
                        bounds={"device_id": device_id},
                    ),
                ),
                hints={"device_id": device_id},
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

        if plan.capability in ("list_managed_devices", "list_compliance_policies"):
            resource = str(plan.hints["resource"])
            extra: dict[str, Any] | None = None
            if plan.hints.get("select"):
                extra = {"$select": str(config.values.get("device_select", DEFAULT_DEVICE_SELECT))}
            async for rec in self._paginate(
                plan, f"{base}/{resource}", headers, extra_params=extra
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_managed_device":
            device_id = plan.hints["device_id"]
            select = str(config.values.get("device_select", DEFAULT_DEVICE_SELECT))
            resp = await self._http_client().get(
                f"{base}/deviceManagement/managedDevices/{device_id}",
                headers=headers,
                params={"$select": select},
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body or not body.get("id"):
                raise NotFoundError(f"intune device {device_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "sync_device":
            device_id = plan.hints["device_id"]
            resp = await self._http_client().post(
                f"{base}/deviceManagement/managedDevices/{device_id}/syncDevice",
                headers={**headers, "Content-Type": "application/json"},
                json={},
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {"ok": True, "action": "sync", "device_id": device_id, "result": body}
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"intune-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "managedDevices"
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

    async def _access_token(self, context: RunContext, config: ConnectionConfig) -> str:
        ref = config.secret_refs.get("client_secret")
        if ref is None:
            raise AuthError("client_secret secret ref is required")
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
        cap = _cap(plan.hints.get("max_events"))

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
        raise AuthError(f"intune auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("intune resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"graph upstream {resp.status_code}")
    raise TerminalError(f"graph rejected the request: HTTP {resp.status_code}")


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
    "IntuneConnector",
]
