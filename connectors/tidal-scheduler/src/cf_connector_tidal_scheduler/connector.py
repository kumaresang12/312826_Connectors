"""TidalSchedulerConnector — 9-method canonical contract impl (batch-ops lane).

Design notes
------------

* A **job scheduler** connector for Tidal (Redwood) — the landscape's
  "batch job monitoring & restart" row. Vendor is client-confirmable; the REST
  shape here (jobs + job runs + rerun) is generic enough to retarget via
  configurable paths.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so
  unit tests inject a fake and never touch the scheduler. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is HTTP Basic** (``username`` config + Vault-held ``password``),
  encoded as ``Authorization: Basic base64(user:pass)`` — Tidal's Transporter
  REST API pattern.
* Read capabilities: ``list_jobs``, ``list_job_runs`` (both page-number
  paginated over a flexible envelope), ``get_job`` (single fetch).
  ``rerun_job`` is the *action* capability — restart/rerun a job (a bounded
  side-effecting write).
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

DEFAULT_JOBS_PATH = "/jobs"
DEFAULT_JOBRUNS_PATH = "/jobruns"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
_LIST_KEYS = ("data", "items", "results", "jobs", "jobruns", "runs")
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


class TidalSchedulerConnector(ConnectorPlugin):
    """Tidal job-scheduler connector (HTTP Basic, read + rerun)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="tidal-scheduler",
            version="0.1.0",
            display_name="Tidal (Job Scheduler)",
            description=(
                "Tidal (Redwood) job-scheduler connector — batch job monitoring "
                "& restart. list_jobs / list_job_runs page over a flexible "
                "envelope; get_job is a single fetch; rerun_job restarts a job "
                "(the action lane). Auth is HTTP Basic (username + Vault "
                "password)."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="Scheduler REST API base URL.",
                    ),
                    ConfigField(
                        name="username",
                        type="string",
                        required=True,
                        description="HTTP Basic username (service account).",
                    ),
                    ConfigField(
                        name="jobs_path",
                        type="string",
                        required=False,
                        default=DEFAULT_JOBS_PATH,
                        description="Path (relative to base_url) that lists jobs.",
                    ),
                    ConfigField(
                        name="jobruns_path",
                        type="string",
                        required=False,
                        default=DEFAULT_JOBRUNS_PATH,
                        description="Path that lists job runs.",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per page (1..1000).",
                    ),
                    ConfigField(
                        name="password",
                        type="secret",
                        required=True,
                        description="HTTP Basic password (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_jobs",
                    display_name="List jobs",
                    description="Enumerate scheduled jobs, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_job_runs",
                    display_name="List job runs",
                    description=(
                        "Enumerate job run/execution history, following "
                        "pagination. Filter by 'job_id' when supplied."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_job",
                    display_name="Get job",
                    description="Fetch a single job definition by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="rerun_job",
                    display_name="Rerun job",
                    description=(
                        "Restart/rerun a job by id (the action lane; a bounded "
                        "side-effecting write)."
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
                    "name": "Job",
                    "capabilities": ["list_jobs", "get_job", "rerun_job"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "JobRun",
                    "capabilities": ["list_job_runs"],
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

        if capability == "list_jobs":
            return ExecutionPlan(
                plan_id="tidal-jobs",
                capability=capability,
                partitions=(PlanPartition(key="jobs", bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                    "status": input.get("status"),
                },
            )

        if capability == "list_job_runs":
            job_id = input.get("job_id")
            return ExecutionPlan(
                plan_id=f"tidal-jobruns-{job_id or 'all'}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"jobruns/{job_id or 'all'}",
                        bounds={"job_id": job_id} if job_id else {},
                    ),
                ),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                    "job_id": job_id if isinstance(job_id, str) else None,
                },
            )

        if capability == "get_job":
            job_id = input.get("job_id")
            if not isinstance(job_id, str) or not job_id:
                raise ConfigError("get_job requires a non-empty 'job_id'")
            return ExecutionPlan(
                plan_id=f"tidal-get-job-{job_id}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"jobs/{job_id}", bounds={"job_id": job_id}),
                ),
                hints={"job_id": job_id},
            )

        if capability == "rerun_job":
            job_id = input.get("job_id")
            if not isinstance(job_id, str) or not job_id:
                raise ConfigError("rerun_job requires a non-empty 'job_id'")
            return ExecutionPlan(
                plan_id=f"tidal-rerun-{job_id}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"rerun/{job_id}", bounds={"job_id": job_id}),
                ),
                hints={"job_id": job_id, "parameters": input.get("parameters", {})},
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
        jobs_path = str(config.values.get("jobs_path", DEFAULT_JOBS_PATH))
        jobruns_path = str(config.values.get("jobruns_path", DEFAULT_JOBRUNS_PATH))

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_jobs":
            extra: dict[str, Any] = {}
            if isinstance(plan.hints.get("status"), str) and plan.hints["status"]:
                extra["status"] = plan.hints["status"]
            async for rec in self._paginate(plan, f"{base}{jobs_path}", headers, extra):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_job_runs":
            extra = {}
            if plan.hints.get("job_id"):
                extra["jobId"] = plan.hints["job_id"]
            async for rec in self._paginate(
                plan, f"{base}{jobruns_path}", headers, extra
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_job":
            job_id = plan.hints["job_id"]
            resp = await self._http_client().get(
                f"{base}{jobs_path}/{job_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"tidal job {job_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "rerun_job":
            job_id = plan.hints["job_id"]
            resp = await self._http_client().post(
                f"{base}{jobs_path}/{job_id}/rerun",
                headers={**headers, "Content-Type": "application/json"},
                json={"parameters": plan.hints.get("parameters", {})},
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {"ok": True, "job_id": job_id, "result": body}
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"tidal-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "jobs"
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
        token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        return {"Accept": "application/json", "Authorization": f"Basic {token}"}

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
        extra_params: dict[str, Any],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None

        page = 1
        emitted = 0
        while True:
            params: dict[str, Any] = {"page": page, "limit": page_size}
            params.update(extra_params)
            resp = await self._http_client().get(url, headers=headers, params=params)
            _classify_http(resp)
            items = _extract_list(resp.body)
            if not items:
                return
            for item in items:
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            if len(items) < page_size:
                return
            page += 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_list(raw: Any) -> list[Any]:
    """Return a page's records from a flexible envelope (or a bare array)."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in _LIST_KEYS:
            value = raw.get(key)
            if isinstance(value, list):
                return value
    return []


def _classify_http(resp: HTTPResponse) -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "tidal throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"tidal auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("tidal resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"tidal upstream {resp.status_code}")
    raise TerminalError(f"tidal rejected the request: HTTP {resp.status_code}")


def _retry_after(headers: dict[str, str]) -> float | None:
    retry = headers.get("Retry-After") or headers.get("retry-after")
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
    "TidalSchedulerConnector",
]
