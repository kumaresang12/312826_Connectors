"""SoftwareDistConnector — 9-method canonical contract impl (Endpoint/EUC lane).

Design notes
------------

* A vendor-agnostic **Software distribution / imaging** connector over a
  management REST API (SCCM/MECM · Intune Win32 · Tanium Deploy · BigFix style)
  — the landscape's "Software distribution / imaging" row (~5,000 packages,
  Action, W2). Reads enumerate the package catalog and their deployments; the
  single action deploys a package to a target collection/device group.
* **Scope guardrail**: the action surface is just ``deploy_package`` — a bounded,
  staged rollout. There is no uninstall / retire / wipe / imaging-reflash
  capability, so the connector can't remove software or re-image a fleet.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch a distribution point. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is an API key / token** presented via a configurable header (default
  ``Authorization: Bearer <key>``), Vault-backed.
* ``list_packages`` / ``list_deployments`` are BATCH (paginate a flexible
  envelope); ``get_package`` is a single fetch; ``deploy_package`` is the
  *action* lane.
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

DEFAULT_PACKAGES_PATH = "/packages"
DEFAULT_DEPLOYMENTS_PATH = "/deployments"
DEFAULT_KEY_HEADER = "Authorization"
DEFAULT_KEY_PREFIX = "Bearer "
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
_LIST_KEYS = ("data", "items", "results", "packages", "deployments", "value")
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


class SoftwareDistConnector(ConnectorPlugin):
    """Software distribution connector (API key, catalog reads + deploy)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="software-dist",
            version="0.1.0",
            display_name="Software Distribution",
            description=(
                "Vendor-agnostic software distribution / imaging (SCCM/MECM · "
                "Intune Win32 · Tanium Deploy · BigFix style). list_packages "
                "and list_deployments are the read side; get_package fetches "
                "one; deploy_package is the bounded action lane (staged rollout "
                "to a target). No uninstall/retire/imaging-reflash."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="Software-distribution management API base URL.",
                    ),
                    ConfigField(
                        name="packages_path",
                        type="string",
                        required=False,
                        default=DEFAULT_PACKAGES_PATH,
                        description="Path (relative to base_url) for packages.",
                    ),
                    ConfigField(
                        name="deployments_path",
                        type="string",
                        required=False,
                        default=DEFAULT_DEPLOYMENTS_PATH,
                        description="Path (relative to base_url) for deployments.",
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
                        description="Distribution API key / token (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_packages",
                    display_name="List packages",
                    description="Enumerate the software catalog, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_package",
                    display_name="Get package",
                    description="Fetch a single package by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="list_deployments",
                    display_name="List deployments",
                    description=(
                        "Enumerate deployments (optionally filtered by package), "
                        "following pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="deploy_package",
                    display_name="Deploy package",
                    description=(
                        "Deploy a package to a target collection/device group "
                        "(the action lane; a bounded, staged rollout). No "
                        "uninstall/retire."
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
                    "name": "Package",
                    "capabilities": ["list_packages", "get_package", "deploy_package"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Deployment",
                    "capabilities": ["list_deployments"],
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
        if capability in ("list_packages", "list_deployments"):
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            package_id = input.get("package_id")
            return ExecutionPlan(
                plan_id=f"swdist-{capability}",
                capability=capability,
                partitions=(PlanPartition(key=capability, bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "status": input.get("status"),
                    "package_id": package_id if isinstance(package_id, str) else None,
                    "resumable": False,
                },
            )

        if capability == "get_package":
            package_id = input.get("package_id")
            if not isinstance(package_id, str) or not package_id:
                raise ConfigError("get_package requires a non-empty 'package_id'")
            return ExecutionPlan(
                plan_id=f"swdist-get-{package_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"packages/{package_id}", bounds={"package_id": package_id}
                    ),
                ),
                hints={"package_id": package_id},
            )

        if capability == "deploy_package":
            package_id = input.get("package_id")
            if not isinstance(package_id, str) or not package_id:
                raise ConfigError("deploy_package requires a non-empty 'package_id'")
            target = input.get("target")
            if not isinstance(target, str) or not target:
                raise ConfigError(
                    "deploy_package requires a non-empty 'target' "
                    "(collection/device group)"
                )
            return ExecutionPlan(
                plan_id=f"swdist-deploy-{package_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"deployments/{package_id}",
                        bounds={"package_id": package_id},
                    ),
                ),
                hints={
                    "package_id": package_id,
                    "target": target,
                    "schedule": input.get("schedule"),
                    "purpose": input.get("purpose"),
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

        if plan.capability == "list_packages":
            path = str(config.values.get("packages_path", DEFAULT_PACKAGES_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_deployments":
            path = str(config.values.get("deployments_path", DEFAULT_DEPLOYMENTS_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_package":
            path = str(config.values.get("packages_path", DEFAULT_PACKAGES_PATH))
            package_id = plan.hints["package_id"]
            resp = await self._http_client().get(
                f"{base}{path}/{package_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"package {package_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "deploy_package":
            path = str(config.values.get("deployments_path", DEFAULT_DEPLOYMENTS_PATH))
            payload: dict[str, Any] = {
                "package_id": plan.hints["package_id"],
                "target": plan.hints["target"],
            }
            if plan.hints.get("schedule"):
                payload["schedule"] = plan.hints["schedule"]
            if plan.hints.get("purpose"):
                payload["purpose"] = plan.hints["purpose"]
            resp = await self._http_client().post(
                f"{base}{path}",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {
                "ok": True,
                "operation": "deploy",
                "package_id": plan.hints["package_id"],
                "target": plan.hints["target"],
                "deployment": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"swdist-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "list_packages"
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
        package_id = plan.hints.get("package_id")
        cursor: str | None = None
        emitted = 0
        while True:
            params: dict[str, Any] = {"page_size": page_size, "limit": page_size}
            if isinstance(status, str) and status:
                params["status"] = status
            if isinstance(package_id, str) and package_id:
                params["package_id"] = package_id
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
            "software-dist throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"software-dist auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("software-dist resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"software-dist upstream {resp.status_code}")
    raise TerminalError(f"software-dist rejected the request: HTTP {resp.status_code}")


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
    "SoftwareDistConnector",
]
