"""BackupConnector — 9-method canonical contract impl (Data Protection lane).

Design notes
------------

* A vendor-agnostic **Backup / Data-Protection** connector over a management
  REST API (Veeam / Commvault / Rubrik / Cohesity / NetBackup style) — the
  landscape's backup row (R / Action). Reads enumerate backup jobs and the
  restore points they produced; the single action triggers a **restore *test***
  (a validation/verify job), never a live production restore.
* **Scope guardrail**: there is deliberately no destructive capability — no
  delete-backup, no in-place restore, no policy mutation. The only side effect
  is a governed restore-verification job, which is how you prove recoverability
  without touching production data.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch a backup server. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is an API key / token** presented via a configurable header (default
  ``Authorization: Bearer <key>``), Vault-backed.
* ``list_backup_jobs`` and ``list_restore_points`` are BATCH (paginate a
  flexible envelope); ``get_backup_job`` is a single fetch;
  ``trigger_restore_test`` is the *action* lane.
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

DEFAULT_JOBS_PATH = "/backup/jobs"
DEFAULT_RESTORE_POINTS_PATH = "/restore-points"
DEFAULT_RESTORE_TESTS_PATH = "/restore-tests"
DEFAULT_KEY_HEADER = "Authorization"
DEFAULT_KEY_PREFIX = "Bearer "
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
_LIST_KEYS = ("data", "items", "results", "jobs", "restorePoints", "restore_points")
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


class BackupConnector(ConnectorPlugin):
    """Backup / Data-Protection connector (API key, reads + restore-test)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="backup",
            version="0.1.0",
            display_name="Backup / Data Protection",
            description=(
                "Vendor-agnostic backup management (Veeam / Commvault / Rubrik / "
                "Cohesity / NetBackup style). list_backup_jobs and "
                "list_restore_points are the read side; get_backup_job fetches "
                "one job; trigger_restore_test starts a governed restore-"
                "verification job (never a live production restore)."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="Backup management API base URL.",
                    ),
                    ConfigField(
                        name="jobs_path",
                        type="string",
                        required=False,
                        default=DEFAULT_JOBS_PATH,
                        description="Path (relative to base_url) for backup jobs.",
                    ),
                    ConfigField(
                        name="restore_points_path",
                        type="string",
                        required=False,
                        default=DEFAULT_RESTORE_POINTS_PATH,
                        description="Path (relative to base_url) for restore points.",
                    ),
                    ConfigField(
                        name="restore_tests_path",
                        type="string",
                        required=False,
                        default=DEFAULT_RESTORE_TESTS_PATH,
                        description="Path used to trigger restore-verification jobs.",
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
                        description="Backup API key / token (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_backup_jobs",
                    display_name="List backup jobs",
                    description="Enumerate backup jobs, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_backup_job",
                    display_name="Get backup job",
                    description="Fetch a single backup job by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="list_restore_points",
                    display_name="List restore points",
                    description=(
                        "Enumerate restore points (optionally filtered by "
                        "backup job), following pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="trigger_restore_test",
                    display_name="Trigger restore test",
                    description=(
                        "Start a restore-verification job for a restore point "
                        "(the action lane; a bounded, non-destructive write). "
                        "Never performs a live production restore."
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
                    "name": "BackupJob",
                    "capabilities": ["list_backup_jobs", "get_backup_job"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "RestorePoint",
                    "capabilities": ["list_restore_points", "trigger_restore_test"],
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
        if capability in ("list_backup_jobs", "list_restore_points"):
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            job_id = input.get("backup_job_id")
            return ExecutionPlan(
                plan_id=f"backup-{capability}",
                capability=capability,
                partitions=(PlanPartition(key=capability, bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "status": input.get("status"),
                    "backup_job_id": job_id if isinstance(job_id, str) else None,
                    "resumable": False,
                },
            )

        if capability == "get_backup_job":
            job_id = input.get("backup_job_id")
            if not isinstance(job_id, str) or not job_id:
                raise ConfigError("get_backup_job requires a non-empty 'backup_job_id'")
            return ExecutionPlan(
                plan_id=f"backup-get-{job_id}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"jobs/{job_id}", bounds={"backup_job_id": job_id}),
                ),
                hints={"backup_job_id": job_id},
            )

        if capability == "trigger_restore_test":
            rp_id = input.get("restore_point_id")
            if not isinstance(rp_id, str) or not rp_id:
                raise ConfigError(
                    "trigger_restore_test requires a non-empty 'restore_point_id'"
                )
            return ExecutionPlan(
                plan_id=f"backup-restore-test-{rp_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"restore-tests/{rp_id}",
                        bounds={"restore_point_id": rp_id},
                    ),
                ),
                hints={
                    "restore_point_id": rp_id,
                    "target": input.get("target"),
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

        if plan.capability == "list_backup_jobs":
            jobs_path = str(config.values.get("jobs_path", DEFAULT_JOBS_PATH))
            async for rec in self._paginate(plan, f"{base}{jobs_path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_restore_points":
            rp_path = str(
                config.values.get("restore_points_path", DEFAULT_RESTORE_POINTS_PATH)
            )
            async for rec in self._paginate(plan, f"{base}{rp_path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_backup_job":
            jobs_path = str(config.values.get("jobs_path", DEFAULT_JOBS_PATH))
            job_id = plan.hints["backup_job_id"]
            resp = await self._http_client().get(
                f"{base}{jobs_path}/{job_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"backup job {job_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "trigger_restore_test":
            tests_path = str(
                config.values.get("restore_tests_path", DEFAULT_RESTORE_TESTS_PATH)
            )
            payload: dict[str, Any] = {
                "restore_point_id": plan.hints["restore_point_id"],
                "mode": "verify",
            }
            if plan.hints.get("target"):
                payload["target"] = plan.hints["target"]
            if plan.hints.get("note"):
                payload["note"] = plan.hints["note"]
            resp = await self._http_client().post(
                f"{base}{tests_path}",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {
                "ok": True,
                "operation": "restore_test",
                "restore_point_id": plan.hints["restore_point_id"],
                "job": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"backup-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "list_backup_jobs"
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
        job_id = plan.hints.get("backup_job_id")
        cursor: str | None = None
        emitted = 0
        while True:
            params: dict[str, Any] = {"page_size": page_size, "limit": page_size}
            if isinstance(status, str) and status:
                params["status"] = status
            if isinstance(job_id, str) and job_id:
                params["backup_job_id"] = job_id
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
            "backup throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"backup auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("backup resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"backup upstream {resp.status_code}")
    raise TerminalError(f"backup rejected the request: HTTP {resp.status_code}")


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
    "BackupConnector",
    "HTTPClient",
    "HTTPResponse",
]
