"""TerraformConnector — 9-method canonical contract impl (Cloud/Infra lane).

Design notes
------------

* Vendor-agnostic **Terraform / IaC** connector over an IaC control API
  (Terraform Cloud/Enterprise · Spacelift · Env0 · Scalr style) — the
  landscape's "Terraform / IaC + state backend" row (Action, W3). Reads
  enumerate workspaces and runs and fetch a single run; the one action queues a
  run (plan, or plan+apply) against a workspace.
* **Scope guardrail**: ``create_run`` is limited to plan / apply. A ``destroy``
  run (``is_destroy`` / ``destroy=true``) is rejected in ``plan``, so the
  connector can provision or re-deploy but never tear infrastructure down. It
  defaults to a *plan-only* run so the safe path is the default.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch a real backend. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is an API token** presented via a configurable header (default
  ``Authorization: Bearer <token>``), Vault-backed.
* ``list_workspaces`` / ``list_runs`` are BATCH (cursor pagination over a
  flexible envelope); ``get_run`` is a single fetch; ``create_run`` is the
  action lane.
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

DEFAULT_WORKSPACES_PATH = "/workspaces"
DEFAULT_RUNS_PATH = "/runs"
DEFAULT_KEY_HEADER = "Authorization"
DEFAULT_KEY_PREFIX = "Bearer "
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
_LIST_KEYS = ("data", "items", "results", "workspaces", "runs", "value")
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


class TerraformConnector(ConnectorPlugin):
    """Terraform / IaC connector (API token, run reads + no-destroy create_run)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="terraform",
            version="0.1.0",
            display_name="Terraform / IaC",
            description=(
                "Vendor-agnostic Terraform / IaC control API (Terraform "
                "Cloud/Enterprise · Spacelift · Env0 · Scalr style). "
                "list_workspaces and list_runs are the read side; get_run "
                "fetches one; create_run is the bounded action lane (plan or "
                "plan+apply — destroy runs are rejected). API-token auth."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="IaC control API base URL.",
                    ),
                    ConfigField(
                        name="workspaces_path",
                        type="string",
                        required=False,
                        default=DEFAULT_WORKSPACES_PATH,
                        description="Path (relative to base_url) for workspaces.",
                    ),
                    ConfigField(
                        name="runs_path",
                        type="string",
                        required=False,
                        default=DEFAULT_RUNS_PATH,
                        description="Path (relative to base_url) for runs.",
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
                        description="IaC control API token (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_workspaces",
                    display_name="List workspaces",
                    description="Enumerate IaC workspaces, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_runs",
                    display_name="List runs",
                    description=(
                        "Enumerate runs (optionally filtered by workspace), "
                        "following pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_run",
                    display_name="Get run",
                    description="Fetch a single run by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="create_run",
                    display_name="Create run",
                    description=(
                        "Queue a plan (or plan+apply) run against a workspace "
                        "(the action lane). Destroy runs are rejected; defaults "
                        "to plan-only."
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
                    "name": "Workspace",
                    "capabilities": ["list_workspaces", "create_run"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Run",
                    "capabilities": ["list_runs", "get_run"],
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
        if capability in ("list_workspaces", "list_runs"):
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            workspace_id = input.get("workspace_id")
            return ExecutionPlan(
                plan_id=f"terraform-{capability}",
                capability=capability,
                partitions=(PlanPartition(key=capability, bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "status": input.get("status"),
                    "workspace_id": (
                        workspace_id if isinstance(workspace_id, str) else None
                    ),
                    "resumable": False,
                },
            )

        if capability == "get_run":
            run_id = input.get("run_id")
            if not isinstance(run_id, str) or not run_id:
                raise ConfigError("get_run requires a non-empty 'run_id'")
            return ExecutionPlan(
                plan_id=f"terraform-get-{run_id}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"runs/{run_id}", bounds={"run_id": run_id}),
                ),
                hints={"run_id": run_id},
            )

        if capability == "create_run":
            workspace_id = input.get("workspace_id")
            if not isinstance(workspace_id, str) or not workspace_id:
                raise ConfigError("create_run requires a non-empty 'workspace_id'")
            if _is_destroy(input):
                raise ConfigError(
                    "create_run refuses destroy runs; this connector can "
                    "provision/re-deploy but never tear down infrastructure"
                )
            plan_only = bool(input.get("plan_only", True))
            return ExecutionPlan(
                plan_id=f"terraform-run-{workspace_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"runs/create/{workspace_id}",
                        bounds={"workspace_id": workspace_id},
                    ),
                ),
                hints={
                    "workspace_id": workspace_id,
                    "plan_only": plan_only,
                    "message": input.get("message"),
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

        if plan.capability == "list_workspaces":
            path = str(config.values.get("workspaces_path", DEFAULT_WORKSPACES_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_runs":
            path = str(config.values.get("runs_path", DEFAULT_RUNS_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_run":
            path = str(config.values.get("runs_path", DEFAULT_RUNS_PATH))
            run_id = plan.hints["run_id"]
            resp = await self._http_client().get(
                f"{base}{path}/{run_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"run {run_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "create_run":
            path = str(config.values.get("runs_path", DEFAULT_RUNS_PATH))
            payload: dict[str, Any] = {
                "workspace_id": plan.hints["workspace_id"],
                "plan_only": plan.hints["plan_only"],
                "is_destroy": False,
            }
            if plan.hints.get("message"):
                payload["message"] = plan.hints["message"]
            resp = await self._http_client().post(
                f"{base}{path}",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {
                "ok": True,
                "operation": "create_run",
                "workspace_id": plan.hints["workspace_id"],
                "plan_only": plan.hints["plan_only"],
                "run": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"terraform-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "list_workspaces"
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
        workspace_id = plan.hints.get("workspace_id")
        cursor: str | None = None
        emitted = 0
        while True:
            params: dict[str, Any] = {"page_size": page_size, "limit": page_size}
            if isinstance(status, str) and status:
                params["status"] = status
            if isinstance(workspace_id, str) and workspace_id:
                params["workspace_id"] = workspace_id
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


def _is_destroy(input: dict[str, Any]) -> bool:
    """True when the caller asked for a destroy run (any common spelling)."""
    for key in ("is_destroy", "destroy"):
        if bool(input.get(key)):
            return True
    return str(input.get("mode", "")).lower() in ("destroy", "teardown")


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
            "terraform throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"terraform auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("terraform resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"terraform upstream {resp.status_code}")
    raise TerminalError(f"terraform rejected the request: HTTP {resp.status_code}")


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
    "TerraformConnector",
]
