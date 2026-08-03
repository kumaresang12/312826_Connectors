"""SapConnector — 9-method canonical contract impl (ERP lane).

Design notes
------------

* Wave 2 **SAP (ECC / S/4HANA)** connector over **OData** (the landscape's SAP
  row, R → Action). Reads query OData entity sets; a bounded write creates a
  single entity. Both OData v2 (``d.results`` / ``__next``) and v4
  (``value`` / ``@odata.nextLink``) envelopes are handled.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch a Gateway. The ``_HttpxClient`` fallback
  is only used when the runtime hasn't wired an alternative.
* **Auth is HTTP Basic** with a SAP technical/communication user (``username``
  in config + Vault-held ``password``); the optional ``sap_client`` is sent as
  the ``sap-client`` query parameter. Writes first perform the SAP
  **X-CSRF-Token handshake** (a ``Fetch`` GET yields the token, replayed on the
  POST) — the standard Gateway modifying-request protection.
* ``query_entities`` is BATCH (paginates ``$skip`` / server-driven ``__next``);
  ``get_entity`` is a single fetch. ``create_entity`` is the action lane.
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

DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 5000
CSRF_HEADER = "X-CSRF-Token"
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
        params: dict[str, Any] | None = None,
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
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, headers=headers, params=params, json=json)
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


class SapConnector(ConnectorPlugin):
    """SAP OData connector (Basic auth, reads + CSRF-guarded create)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="sap",
            version="0.1.0",
            display_name="SAP (OData)",
            description=(
                "SAP ECC / S/4HANA connector over OData. query_entities pages "
                "an entity set (OData v2 __next or v4 @odata.nextLink); "
                "get_entity is a single fetch; create_entity is the action "
                "lane, guarded by SAP's X-CSRF-Token handshake. Auth is HTTP "
                "Basic with a SAP technical/communication user."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="SAP Gateway base URL, e.g. https://sap.example.com.",
                    ),
                    ConfigField(
                        name="service_path",
                        type="string",
                        required=True,
                        description=(
                            "OData service path, e.g. "
                            "/sap/opu/odata/sap/API_BUSINESS_PARTNER."
                        ),
                    ),
                    ConfigField(
                        name="username",
                        type="string",
                        required=True,
                        description="SAP technical/communication user.",
                    ),
                    ConfigField(
                        name="sap_client",
                        type="string",
                        required=False,
                        default="",
                        description="Optional sap-client (mandant), sent as sap-client.",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Rows requested per page via $top (1..5000).",
                    ),
                    ConfigField(
                        name="password",
                        type="secret",
                        required=True,
                        description="SAP user password (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="query_entities",
                    display_name="Query entity set",
                    description=(
                        "Query an OData entity set, paging $skip / server-driven "
                        "__next (v2) or @odata.nextLink (v4)."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_entity",
                    display_name="Get one entity",
                    description="Fetch a single entity by key from an entity set.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="create_entity",
                    display_name="Create entity",
                    description=(
                        "Create a single entity in an entity set (the action "
                        "lane; guarded by the X-CSRF-Token handshake)."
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
        service_path = config.values.get("service_path")
        if not isinstance(service_path, str) or not service_path.startswith("/"):
            raise ConfigError("service_path must be an absolute path starting with /")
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
            "service_path": str(config.values.get("service_path", "")),
            "objects": [
                {
                    "name": "EntitySet",
                    "capabilities": ["query_entities", "get_entity", "create_entity"],
                    "id_field": None,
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
        entity_set = input.get("entity_set")
        if not isinstance(entity_set, str) or not entity_set:
            raise ConfigError(f"{capability} requires a non-empty 'entity_set'")

        if capability == "query_entities":
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            select = input.get("select")
            filter_ = input.get("filter")
            return ExecutionPlan(
                plan_id=f"sap-query-{entity_set}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"entity/{entity_set}", bounds={"entity_set": entity_set}),
                ),
                batch_size=page_size,
                hints={
                    "entity_set": entity_set,
                    "page_size": page_size,
                    "select": select if isinstance(select, str) else None,
                    "filter": filter_ if isinstance(filter_, str) else None,
                    "max_events": input.get("max_events"),
                    "resumable": False,
                },
            )
        if capability == "get_entity":
            key = input.get("key")
            if not isinstance(key, str) or not key:
                raise ConfigError("get_entity requires a non-empty 'key'")
            return ExecutionPlan(
                plan_id=f"sap-get-{entity_set}-{key}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"entity/{entity_set}/{key}",
                        bounds={"entity_set": entity_set, "key": key},
                    ),
                ),
                hints={"entity_set": entity_set, "key": key},
            )
        if capability == "create_entity":
            body = input.get("body")
            if not isinstance(body, dict) or not body:
                raise ConfigError("create_entity requires a non-empty 'body' object")
            return ExecutionPlan(
                plan_id=f"sap-create-{entity_set}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"entity/{entity_set}/create",
                        bounds={"entity_set": entity_set},
                    ),
                ),
                hints={"entity_set": entity_set, "body": body},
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
        base = self._service_base(config)
        entity_set = str(plan.hints["entity_set"])

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "query_entities":
            async for rec in self._paginate(
                plan, f"{base}/{entity_set}", headers, config
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_entity":
            key = str(plan.hints["key"])
            resp = await self._http_client().get(
                f"{base}/{entity_set}('{key}')",
                headers=headers,
                params=self._base_params(config),
            )
            _classify_http(resp)
            body = _unwrap_single(resp.body)
            if not body:
                raise NotFoundError(f"sap {entity_set}('{key}') not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "create_entity":
            csrf = await self._fetch_csrf(base, headers, config)
            post_headers = {**headers, "Content-Type": "application/json"}
            if csrf:
                post_headers[CSRF_HEADER] = csrf
            resp = await self._http_client().post(
                f"{base}/{entity_set}",
                headers=post_headers,
                params=self._base_params(config),
                json=plan.hints["body"],
            )
            _classify_http(resp)
            created = _unwrap_single(resp.body)
            yield {"ok": True, "entity_set": entity_set, "entity": created}
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"sap-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "entity"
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

    def _service_base(self, config: ConnectionConfig) -> str:
        base = str(config.values["base_url"]).rstrip("/")
        service = str(config.values["service_path"]).strip("/")
        return f"{base}/{service}"

    def _base_params(self, config: ConnectionConfig) -> dict[str, Any]:
        params: dict[str, Any] = {"$format": "json"}
        sap_client = config.values.get("sap_client")
        if isinstance(sap_client, str) and sap_client:
            params["sap-client"] = sap_client
        return params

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

    async def _fetch_csrf(
        self, base: str, headers: dict[str, str], config: ConnectionConfig
    ) -> str | None:
        """Run SAP's X-CSRF-Token 'Fetch' handshake (needed before writes)."""
        resp = await self._http_client().get(
            f"{base}/",
            headers={**headers, CSRF_HEADER: "Fetch"},
            params=self._base_params(config),
        )
        # A failed fetch shouldn't mask the real POST error; only auth is fatal.
        if resp.status_code in (401, 403):
            raise AuthError(f"sap auth failed (csrf fetch): HTTP {resp.status_code}")
        for key, value in resp.headers.items():
            if key.lower() == CSRF_HEADER.lower():
                return value
        return None

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
        config: ConnectionConfig,
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        cap = _cap(plan.hints.get("max_events"))
        params = self._base_params(config)
        params["$top"] = page_size
        if plan.hints.get("select"):
            params["$select"] = plan.hints["select"]
        if plan.hints.get("filter"):
            params["$filter"] = plan.hints["filter"]

        skip = 0
        emitted = 0
        next_url: str | None = None
        while True:
            if next_url:
                resp = await self._http_client().get(next_url, headers=headers)
            else:
                page_params = dict(params)
                page_params["$skip"] = skip
                resp = await self._http_client().get(
                    url, headers=headers, params=page_params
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
            next_url = _next_link(body)
            if next_url:
                continue
            if len(rows) < page_size:
                return
            skip += len(rows)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_rows(body: dict[str, Any]) -> list[Any]:
    """Return an OData page's rows from a v2 (d.results) or v4 (value) body."""
    d = body.get("d")
    if isinstance(d, dict):
        results = d.get("results")
        if isinstance(results, list):
            return results
        # A single-entity v2 body under d.
        if d:
            return [d]
    if isinstance(d, list):
        return d
    value = body.get("value")
    if isinstance(value, list):
        return value
    return []


def _next_link(body: dict[str, Any]) -> str | None:
    """Return the server-driven next link (v2 __next or v4 @odata.nextLink)."""
    d = body.get("d")
    if isinstance(d, dict):
        nxt = d.get("__next")
        if isinstance(nxt, str) and nxt:
            return nxt
    nxt = body.get("@odata.nextLink") or body.get("odata.nextLink")
    if isinstance(nxt, str) and nxt:
        return nxt
    return None


def _unwrap_single(body: Any) -> dict[str, Any]:
    """Unwrap a single-entity OData body (v2 wraps under d)."""
    if not isinstance(body, dict):
        return {}
    d = body.get("d")
    if isinstance(d, dict):
        results = d.get("results")
        if isinstance(results, list) and results and isinstance(results[0], dict):
            return dict(results[0])
        return dict(d)
    if "value" in body and isinstance(body["value"], dict):
        return dict(body["value"])
    return dict(body)


def _classify_http(resp: HTTPResponse) -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "sap throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"sap auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("sap resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"sap upstream {resp.status_code}")
    raise TerminalError(f"sap rejected the request: HTTP {resp.status_code}")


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
            f"poison record encountered: {record.get('__metadata', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "SapConnector",
]
