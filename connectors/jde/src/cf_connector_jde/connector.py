"""JdeConnector — 9-method canonical contract impl (ERP lane).

Design notes
------------

* A **JD Edwards EnterpriseOne** connector over **AIS** (Application Interface
  Services) REST — the landscape's JDE row (R / W). Reads query tables via the
  Data Service; a bounded write submits a form via the Form Service.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch an AIS server. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is the AIS token-request flow**: POST ``username`` + Vault-held
  ``password`` (+ ``device_name``) to ``token_path``; the returned token is then
  carried *in the JSON body* of every Data/Form Service call (``"token": …``),
  which is how AIS authenticates requests.
* ``query_table`` is BATCH (paginates the Data Service rowset via an
  incrementing sequence/offset over a flexible envelope). ``get_form`` is a
  single Form Service read. ``submit_form`` is the *action* lane — a bounded,
  side-effecting Form Service write.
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

DEFAULT_TOKEN_PATH = "/jderest/v2/tokenrequest"
DEFAULT_DATASERVICE_PATH = "/jderest/v2/dataservice"
DEFAULT_FORMSERVICE_PATH = "/jderest/v2/formservice"
DEFAULT_DEVICE_NAME = "cf-connector"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
#: Response keys under which a Data Service page's rows may appear.
_ROW_KEYS = ("rowset", "rows", "data", "items", "gridData")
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
    """Async HTTP client Protocol so tests can inject a fake. AIS is POST-only."""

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


class JdeConnector(ConnectorPlugin):
    """JD Edwards EnterpriseOne AIS connector (token flow, reads + submit)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="jde",
            version="0.1.0",
            display_name="JD Edwards EnterpriseOne (AIS)",
            description=(
                "JD Edwards EnterpriseOne connector over AIS REST. query_table "
                "pages the Data Service rowset; get_form reads a Form Service "
                "form; submit_form writes one (the action lane). Auth is the AIS "
                "token-request flow — the token is carried in each request body."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="AIS server base URL, e.g. https://ais.example.com.",
                    ),
                    ConfigField(
                        name="username",
                        type="string",
                        required=True,
                        description="AIS/EnterpriseOne technical user.",
                    ),
                    ConfigField(
                        name="device_name",
                        type="string",
                        required=False,
                        default=DEFAULT_DEVICE_NAME,
                        description="Device name presented on tokenrequest.",
                    ),
                    ConfigField(
                        name="token_path",
                        type="string",
                        required=False,
                        default=DEFAULT_TOKEN_PATH,
                        description="AIS token-request path.",
                    ),
                    ConfigField(
                        name="dataservice_path",
                        type="string",
                        required=False,
                        default=DEFAULT_DATASERVICE_PATH,
                        description="AIS Data Service path (query_table).",
                    ),
                    ConfigField(
                        name="formservice_path",
                        type="string",
                        required=False,
                        default=DEFAULT_FORMSERVICE_PATH,
                        description="AIS Form Service path (get_form / submit_form).",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Rows requested per Data Service page (1..1000).",
                    ),
                    ConfigField(
                        name="password",
                        type="secret",
                        required=True,
                        description="AIS/EnterpriseOne password (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="query_table",
                    display_name="Query table",
                    description=(
                        "Query a table/view via the Data Service, paging the "
                        "rowset over a flexible envelope."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_form",
                    display_name="Get form",
                    description="Read a Form Service form (a single request/response).",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="submit_form",
                    display_name="Submit form",
                    description=(
                        "Submit a Form Service form to create/update (the action "
                        "lane; a bounded side-effecting write)."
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
                    "name": "Table",
                    "capabilities": ["query_table"],
                    "id_field": None,
                    "cursor_field": None,
                },
                {
                    "name": "Form",
                    "capabilities": ["get_form", "submit_form"],
                    "id_field": "formName",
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
        if capability == "query_table":
            table = input.get("table")
            if not isinstance(table, str) or not table:
                raise ConfigError("query_table requires a non-empty 'table' (e.g. F0101)")
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            columns = input.get("columns", [])
            if not isinstance(columns, list):
                raise ConfigError("columns must be a list of strings")
            return ExecutionPlan(
                plan_id=f"jde-query-{table}",
                capability=capability,
                partitions=(PlanPartition(key=f"table/{table}", bounds={"table": table}),),
                batch_size=page_size,
                hints={
                    "table": table,
                    "columns": columns,
                    "query": input.get("query"),
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "resumable": False,
                },
            )

        if capability in ("get_form", "submit_form"):
            form_name = input.get("form_name")
            if not isinstance(form_name, str) or not form_name:
                raise ConfigError(f"{capability} requires a non-empty 'form_name'")
            fsr = input.get("fsr", {})
            if not isinstance(fsr, dict):
                raise ConfigError("fsr (form service request payload) must be an object")
            return ExecutionPlan(
                plan_id=f"jde-{capability}-{form_name}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"form/{form_name}", bounds={"form_name": form_name}),
                ),
                hints={"form_name": form_name, "fsr": fsr},
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        token = await self._token(context, config)
        base = self._base_url(config)

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "query_table":
            path = str(config.values.get("dataservice_path", DEFAULT_DATASERVICE_PATH))
            async for rec in self._paginate(plan, f"{base}{path}", token):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability in ("get_form", "submit_form"):
            path = str(config.values.get("formservice_path", DEFAULT_FORMSERVICE_PATH))
            payload = {
                "token": token,
                "formName": plan.hints["form_name"],
                **plan.hints["fsr"],
            }
            resp = await self._http_client().post(
                f"{base}{path}",
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if plan.capability == "get_form" and not body:
                raise NotFoundError(f"jde form {plan.hints['form_name']} returned nothing")
            _guard_poison(body)
            if plan.capability == "submit_form":
                yield {"ok": True, "form_name": plan.hints["form_name"], "result": body}
            else:
                yield body
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"jde-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "table"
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

    async def _token(self, context: RunContext, config: ConnectionConfig) -> str:
        ref = config.secret_refs.get("password")
        if ref is None:
            raise AuthError("password secret ref is required")
        if context.secrets is None:
            raise AuthError("password secret_ref supplied but no resolver injected")
        password = await context.secrets.resolve(ref)
        if not isinstance(password, str) or not password:
            raise AuthError("resolved password was empty")
        base = self._base_url(config)
        token_path = str(config.values.get("token_path", DEFAULT_TOKEN_PATH))
        resp = await self._http_client().post(
            f"{base}{token_path}",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json={
                "username": str(config.values["username"]),
                "password": password,
                "deviceName": str(config.values.get("device_name", DEFAULT_DEVICE_NAME)),
            },
        )
        _classify_http(resp, context="token")
        token = _extract_token(resp.body)
        if not token:
            raise AuthError("jde tokenrequest returned no token")
        return token

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        token: str,
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        cap = _cap(plan.hints.get("max_events"))
        columns = [c for c in plan.hints.get("columns", []) if isinstance(c, str)]
        sequence = 0
        emitted = 0
        while True:
            payload: dict[str, Any] = {
                "token": token,
                "targetName": plan.hints["table"],
                "targetType": "table",
                "maxPageSize": page_size,
                "sequenceNumber": sequence,
            }
            if columns:
                payload["columns"] = columns
            if plan.hints.get("query"):
                payload["query"] = plan.hints["query"]
            resp = await self._http_client().post(
                url,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            rows = _extract_rows(body)
            if not rows:
                return
            for row in rows:
                if not isinstance(row, dict):
                    continue
                yield dict(row)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            if not _more_records(body) or len(rows) < page_size:
                return
            sequence += len(rows)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_token(body: Any) -> str | None:
    """Pull the AIS token from a tokenrequest response (a few known shapes)."""
    if not isinstance(body, dict):
        return None
    user_info = body.get("userInfo")
    if isinstance(user_info, dict):
        token = user_info.get("token")
        if isinstance(token, str) and token:
            return token
    for key in ("token", "userAuthenticationToken"):
        token = body.get(key)
        if isinstance(token, str) and token:
            return token
    return None


def _extract_rows(body: dict[str, Any]) -> list[Any]:
    """Return a Data Service page's rows from a flexible envelope."""
    for key in _ROW_KEYS:
        value = body.get(key)
        if isinstance(value, list):
            return value
    # AIS nests the rowset under fs_.../data/gridData/rowset — walk one level.
    for value in body.values():
        if isinstance(value, dict):
            nested = _extract_rows(value)
            if nested:
                return nested
    return []


def _more_records(body: dict[str, Any]) -> bool:
    """Best-effort 'more pages?' probe over common AIS/summary shapes."""
    if isinstance(body.get("moreRecords"), bool):
        return body["moreRecords"]
    summary = body.get("summary")
    if isinstance(summary, dict) and isinstance(summary.get("moreRecords"), bool):
        return summary["moreRecords"]
    # No explicit signal: rely on the short-page check in the paginator.
    return True


def _classify_http(resp: HTTPResponse, *, context: str = "api") -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "jde throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"jde auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("jde resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"jde upstream {resp.status_code}")
    raise TerminalError(f"jde rejected the request: HTTP {resp.status_code}")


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
            f"poison record encountered: {record.get('rowIndex', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "JdeConnector",
]
