"""RpaConnector — 9-method canonical contract impl (Automation / legacy bridge).

Design notes
------------

* A vendor-agnostic **RPA platform** connector over a management REST API
  (UiPath Orchestrator / Automation Anywhere Control Room / Blue Prism style) —
  the landscape's "RPA platform (legacy bridge)" row (Action, W2). Its role is
  the *fallback* automation path for no-API / legacy systems: reads enumerate
  processes and job runs; the single action starts a job (bot run).
* **Scope guardrail**: the action surface is just ``start_job`` — a bounded
  dispatch. There is no stop-all / delete / schedule-mutation capability, so the
  connector can't be turned into a fleet controller. RPA is "brittle — fallback
  only; prefer APIs" per the landscape, so the surface stays intentionally thin.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch an Orchestrator. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is OAuth2 client-credentials**: the Vault-held ``client_secret`` is
  resolved at run time and exchanged at ``token_url`` (form-encoded
  ``grant_type=client_credentials``); every API call then carries
  ``Authorization: Bearer <token>``.
* ``list_processes`` / ``list_jobs`` are BATCH (offset-paginate a flexible
  envelope); ``start_job`` is the action lane.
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

DEFAULT_PROCESSES_PATH = "/processes"
DEFAULT_JOBS_PATH = "/jobs"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
_LIST_KEYS = ("data", "items", "results", "value", "processes", "jobs")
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


class RpaConnector(ConnectorPlugin):
    """RPA platform connector (OAuth2 client-credentials, reads + start_job)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="rpa",
            version="0.1.0",
            display_name="RPA Platform",
            description=(
                "Vendor-agnostic RPA platform (UiPath / Automation Anywhere / "
                "Blue Prism style) — the legacy-bridge fallback for no-API "
                "systems. list_processes and list_jobs are the read side; "
                "start_job is the bounded action lane (dispatch a bot run). "
                "Auth is OAuth2 client-credentials."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="RPA management API base URL.",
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
                        name="processes_path",
                        type="string",
                        required=False,
                        default=DEFAULT_PROCESSES_PATH,
                        description="Path (relative to base_url) for processes.",
                    ),
                    ConfigField(
                        name="jobs_path",
                        type="string",
                        required=False,
                        default=DEFAULT_JOBS_PATH,
                        description="Path (relative to base_url) for job runs.",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per page (1..1000).",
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
                    name="list_processes",
                    display_name="List processes",
                    description="Enumerate automations/processes, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_jobs",
                    display_name="List jobs",
                    description=(
                        "Enumerate job runs (optionally filtered by state), "
                        "following pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="start_job",
                    display_name="Start job",
                    description=(
                        "Dispatch a bot run for a process (the action lane; a "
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
                    "name": "Process",
                    "capabilities": ["list_processes", "start_job"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Job",
                    "capabilities": ["list_jobs"],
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
        if capability in ("list_processes", "list_jobs"):
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            return ExecutionPlan(
                plan_id=f"rpa-{capability}",
                capability=capability,
                partitions=(PlanPartition(key=capability, bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "state": input.get("state"),
                    "resumable": False,
                },
            )

        if capability == "start_job":
            process_id = input.get("process_id")
            if not isinstance(process_id, str) or not process_id:
                raise ConfigError("start_job requires a non-empty 'process_id'")
            inputs = input.get("inputs")
            if inputs is not None and not isinstance(inputs, dict):
                raise ConfigError("start_job 'inputs' must be an object when provided")
            return ExecutionPlan(
                plan_id=f"rpa-start-{process_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"jobs/start/{process_id}",
                        bounds={"process_id": process_id},
                    ),
                ),
                hints={
                    "process_id": process_id,
                    "inputs": inputs if isinstance(inputs, dict) else {},
                    "robot": input.get("robot"),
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
        base = self._base_url(config)

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_processes":
            path = str(config.values.get("processes_path", DEFAULT_PROCESSES_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_jobs":
            path = str(config.values.get("jobs_path", DEFAULT_JOBS_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "start_job":
            path = str(config.values.get("jobs_path", DEFAULT_JOBS_PATH))
            payload: dict[str, Any] = {
                "process_id": plan.hints["process_id"],
                "inputs": plan.hints.get("inputs", {}),
            }
            if plan.hints.get("robot"):
                payload["robot"] = plan.hints["robot"]
            resp = await self._http_client().post(
                f"{base}{path}",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {
                "ok": True,
                "operation": "start_job",
                "process_id": plan.hints["process_id"],
                "job": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"rpa-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "list_processes"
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
            raise AuthError("rpa token endpoint returned no access_token")
        return token

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        cap = _cap(plan.hints.get("max_events"))
        state = plan.hints.get("state")
        offset = 0
        emitted = 0
        while True:
            params: dict[str, Any] = {"limit": page_size, "offset": offset}
            if isinstance(state, str) and state:
                params["state"] = state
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
    for key in ("total", "totalCount", "total_count", "@odata.count"):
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
            "rpa throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"rpa auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("rpa resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"rpa upstream {resp.status_code}")
    raise TerminalError(f"rpa rejected the request: HTTP {resp.status_code}")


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
    "RpaConnector",
]
