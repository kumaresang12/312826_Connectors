"""MCP admin router (Phase C of the web-console API plan).

The console's MCP admin page (Web_page.md §9) needs:

* ``GET  /v1/mcp/servers``       -- registry of MCP servers the platform
  brokers for.
* ``POST /v1/mcp/servers``       -- register a new server.
* ``DELETE /v1/mcp/servers/{id}``-- de-register.
* ``GET  /v1/mcp/tools?server=`` -- list tools published by a server.
* ``GET  /v1/mcp/invocations?since=`` -- read-only audit view of
  MCP tool calls.
* ``GET  /v1/mcp/policies``      -- read-only projection of
  policy-plane bindings for MCP tools.

The server registry lives in-memory (matches the Phase B pattern for
new stores). Tool listing consults ``northbound-mcp`` via
JSON-RPC ``tools/list`` when the server has a base URL configured;
otherwise we return the ``tools`` array recorded at registration
time. Invocations are read from the shipped audit log, filtered to
actions prefixed ``mcp.``.

Wave management, DLP profiles, and PATs already established the
"in-memory store + async lock + APIRouter" idiom -- we reuse it.
"""

from __future__ import annotations

import uuid
from asyncio import Lock
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.http_errors import BAD_REQUEST, CONFLICT, NOT_FOUND, merge

from control_plane_api.deps import RepoDep

router = APIRouter(prefix="/v1/mcp", tags=["mcp-admin"])


# ---------------------------------------------------------------------------
# In-memory store
# ---------------------------------------------------------------------------


class McpServerRecord(BaseModel):
    """One MCP server the platform brokers for.

    ``tools`` is a snapshot taken at registration time; live discovery
    is done on ``GET /v1/mcp/tools?server=`` by calling upstream when
    a ``base_url`` is configured.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    display_name: str = ""
    description: str = ""
    base_url: str | None = None
    tools: tuple[str, ...] = ()
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class McpServerStore:
    """Async-safe in-process store. Test-friendly, single-node only."""

    def __init__(self) -> None:
        self._by_id: dict[str, McpServerRecord] = {}
        self._lock = Lock()

    async def register(self, record: McpServerRecord) -> McpServerRecord:
        async with self._lock:
            # Names must be unique so the console can address a server
            # by its short name in URLs -- matches the northbound-mcp
            # server-key convention.
            for existing in self._by_id.values():
                if existing.name == record.name:
                    raise ValueError(
                        f"mcp server with name {record.name!r} already registered"
                    )
            self._by_id[record.id] = record
            return record

    async def deregister(self, server_id: str) -> bool:
        async with self._lock:
            return self._by_id.pop(server_id, None) is not None

    async def get(self, server_id: str) -> McpServerRecord | None:
        return self._by_id.get(server_id)

    async def get_by_name(self, name: str) -> McpServerRecord | None:
        for rec in self._by_id.values():
            if rec.name == name:
                return rec
        return None

    async def list_all(self) -> list[McpServerRecord]:
        return sorted(self._by_id.values(), key=lambda r: r.created_at)


def _get_store(request: Request) -> McpServerStore:
    """Fetch (or lazily create) the app-scoped :class:`McpServerStore`.

    Kept lazy so ``create_app`` doesn't allocate the store when the
    router is never touched (embedded / stripped-down deployments).
    """

    store: McpServerStore | None = getattr(request.app.state, "mcp_server_store", None)
    if store is None:
        store = McpServerStore()
        request.app.state.mcp_server_store = store
    return store


# ---------------------------------------------------------------------------
# Wire DTOs
# ---------------------------------------------------------------------------


class McpServerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$")
    display_name: str = ""
    description: str = ""
    base_url: str | None = None
    tools: list[str] = Field(default_factory=list)


class McpServerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    name: str
    display_name: str
    description: str
    base_url: str | None
    tools: list[str]
    created_at: datetime


class McpToolOut(BaseModel):
    """One tool the server publishes.

    Shape is deliberately narrow (name + description + input schema);
    the MCP spec allows richer metadata but the console only needs
    these three fields.
    """

    model_config = ConfigDict(extra="ignore")

    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)


class McpToolCallRequest(BaseModel):
    """Invoke one tool on a registered MCP server (live JSON-RPC).

    ``server`` is the id or short name of a registered server;
    ``name`` is the tool name as published by ``tools/list`` (e.g.
    ``servicenow__list_incidents``); ``arguments`` is the tool input.
    For platform tools the routing key ``connection`` usually travels
    inside ``arguments`` — we forward it verbatim, the northbound-mcp
    gateway strips it before dispatch.
    """

    model_config = ConfigDict(extra="forbid")

    server: str = Field(..., min_length=1, max_length=128)
    name: str = Field(..., min_length=1, max_length=256)
    arguments: dict[str, Any] = Field(default_factory=dict)


class McpToolCallResult(BaseModel):
    """Normalised result of a live ``tools/call`` round-trip.

    ``ok`` is ``False`` when the server returned a JSON-RPC ``error``
    or a tool result flagged ``isError``. ``result`` carries the raw
    JSON-RPC ``result`` member (``content`` blocks + optional
    ``structuredContent``); ``error`` carries the JSON-RPC error object.
    """

    model_config = ConfigDict(extra="ignore")

    ok: bool
    is_error: bool = False
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


class McpInvocationOut(BaseModel):
    """One MCP tool invocation, projected from the audit log."""

    model_config = ConfigDict(extra="forbid")

    id: str
    at: datetime
    actor: str
    action: str
    server: str | None = None
    tool: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class McpPolicyBinding(BaseModel):
    """One row of the MCP policy view.

    We shape this after OpenFGA tuples but do not couple to the
    policy-plane at runtime; the concrete row source is deferred to
    Phase D. For Phase C we return an empty list unless the policy
    engine exposes an ``mcp_bindings()`` iterator.
    """

    model_config = ConfigDict(extra="forbid")

    subject: str
    tool: str
    server: str
    granted: bool = True


# ---------------------------------------------------------------------------
# Servers CRUD
# ---------------------------------------------------------------------------


@router.get(
    "/servers",
    response_model=list[McpServerOut],
    summary="List registered MCP servers",
)
async def list_servers(request: Request) -> list[McpServerOut]:
    store = _get_store(request)
    return [
        McpServerOut(
            id=r.id,
            name=r.name,
            display_name=r.display_name,
            description=r.description,
            base_url=r.base_url,
            tools=list(r.tools),
            created_at=r.created_at,
        )
        for r in await store.list_all()
    ]


@router.post(
    "/servers",
    response_model=McpServerOut,
    status_code=status.HTTP_201_CREATED,
    responses=merge(BAD_REQUEST, CONFLICT),
    summary="Register an MCP server",
)
async def register_server(
    body: McpServerCreate, request: Request
) -> McpServerOut:
    store = _get_store(request)
    record = McpServerRecord(
        name=body.name,
        display_name=body.display_name or body.name,
        description=body.description,
        base_url=body.base_url,
        tools=tuple(body.tools),
    )
    try:
        saved = await store.register(record)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return McpServerOut(
        id=saved.id,
        name=saved.name,
        display_name=saved.display_name,
        description=saved.description,
        base_url=saved.base_url,
        tools=list(saved.tools),
        created_at=saved.created_at,
    )


@router.delete(
    "/servers/{server_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
    summary="De-register an MCP server",
)
async def deregister_server(
    server_id: str = Path(..., min_length=1, max_length=128),
    *,
    request: Request,
) -> None:
    store = _get_store(request)
    ok = await store.deregister(server_id)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="mcp server not found"
        )


# ---------------------------------------------------------------------------
# Tools list -- optional live JSON-RPC round-trip
# ---------------------------------------------------------------------------


async def _fetch_tools_live(
    base_url: str,
    *,
    tenant: str | None = None,
    authorization: str | None = None,
) -> list[McpToolOut] | None:
    """Try MCP JSON-RPC ``tools/list`` against ``base_url``.

    Returns ``None`` if the upstream is unreachable, the response
    doesn't parse, or the server answers with a JSON-RPC ``error``
    (e.g. ``missing_bearer`` when it runs in keycloak mode) -- the
    caller then falls back to the registered snapshot. This keeps the
    console's MCP page responsive even when a server is momentarily
    down or refuses an unauthenticated probe.

    ``tools/list`` is tenant-scoped on northbound-mcp (each tenant sees
    only its whitelisted tools). In dev mode the tenant travels as
    ``X-CF-Tenant``; in keycloak mode the server derives the tenant from
    the caller's JWT, so we forward the caller's ``Authorization`` header
    (the console's token carries the ``cf-mcp`` audience). Without one of
    these the server rejects the call and the page shows an empty set.
    """

    headers: dict[str, str] = {}
    if tenant:
        headers["X-CF-Tenant"] = tenant
    if authorization:
        headers["Authorization"] = authorization
    try:
        async with httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(5.0, connect=2.0),
            follow_redirects=False,
        ) as client:
            resp = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "1",
                    "method": "tools/list",
                },
            )
            if resp.status_code >= 400:
                return None
            payload = resp.json() or {}
            # A JSON-RPC error (HTTP 200 with an ``error`` member) means
            # the probe was rejected -- treat it like an unreachable
            # upstream so the caller falls back to the snapshot.
            if payload.get("error") is not None:
                return None
            result = payload.get("result") or {}
            tools_raw = result.get("tools") or []
            out: list[McpToolOut] = []
            for item in tools_raw:
                out.append(
                    McpToolOut(
                        name=str(item.get("name", "")),
                        description=str(item.get("description", "")),
                        input_schema=item.get("inputSchema") or {},
                    )
                )
            return out
    except (httpx.HTTPError, ValueError):
        return None


@router.get(
    "/tools",
    response_model=list[McpToolOut],
    responses=NOT_FOUND,
    summary="List tools published by an MCP server",
)
async def list_tools(
    request: Request,
    server: str = Query(..., min_length=1, max_length=128),
) -> list[McpToolOut]:
    """Resolve ``server`` (id or name) and return its tool set.

    If the server has a ``base_url``, we try a live ``tools/list``
    JSON-RPC call; on failure we fall back to the snapshot recorded
    at registration time.
    """

    store = _get_store(request)
    rec = await store.get(server) or await store.get_by_name(server)
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="mcp server not found"
        )
    if rec.base_url:
        # The console sends the active tenant as ``X-Tenant-Id``; accept
        # ``X-CF-Tenant`` too (what northbound-mcp itself expects) so
        # either caller works. Header lookup is case-insensitive.
        tenant = request.headers.get("X-Tenant-Id") or request.headers.get(
            "X-CF-Tenant"
        )
        # Forward the caller's bearer so a keycloak-mode gateway can
        # authenticate the probe and scope tools to the caller's tenant.
        authorization = request.headers.get("Authorization")
        live = await _fetch_tools_live(
            rec.base_url, tenant=tenant, authorization=authorization
        )
        if live is not None:
            return live
    return [
        McpToolOut(name=name, description="", input_schema={})
        for name in rec.tools
    ]


# ---------------------------------------------------------------------------
# Tools call -- live JSON-RPC invocation proxy (the "test it" path)
# ---------------------------------------------------------------------------


async def _call_tool_live(
    base_url: str,
    *,
    name: str,
    arguments: dict[str, Any],
    tenant: str | None = None,
    authorization: str | None = None,
) -> McpToolCallResult:
    """Round-trip a JSON-RPC ``tools/call`` against ``base_url``.

    Mirrors :func:`_fetch_tools_live` (same header-forwarding contract:
    ``X-CF-Tenant`` in dev, the caller's bearer in keycloak mode) but
    for the mutating ``tools/call`` method. A longer timeout is used
    because a tool call dispatches a real connector run upstream and
    polls it to completion. Transport / decode failures raise
    ``HTTPException`` so the console shows a concrete error rather than
    a silent empty result.
    """

    headers: dict[str, str] = {}
    if tenant:
        headers["X-CF-Tenant"] = tenant
    if authorization:
        headers["Authorization"] = authorization
    try:
        async with httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(60.0, connect=3.0),
            follow_redirects=False,
        ) as client:
            resp = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "1",
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"mcp server unreachable: {exc}",
        ) from exc
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"mcp server returned HTTP {resp.status_code}",
        )
    try:
        payload = resp.json() or {}
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="mcp server returned a non-JSON response",
        ) from exc
    if payload.get("error") is not None:
        return McpToolCallResult(ok=False, is_error=True, error=payload["error"])
    result = payload.get("result") or {}
    is_error = bool(result.get("isError", False))
    return McpToolCallResult(ok=not is_error, is_error=is_error, result=result)


@router.post(
    "/tools:call",
    response_model=McpToolCallResult,
    responses=merge(BAD_REQUEST, NOT_FOUND),
    summary="Invoke a tool on an MCP server (live JSON-RPC tools/call)",
)
async def call_tool(body: McpToolCallRequest, request: Request) -> McpToolCallResult:
    """Resolve ``server`` (id or name) and proxy a live ``tools/call``.

    This is the control tower's "test it" path: the console never talks
    to northbound-mcp directly (no CORS surface, no second base URL),
    it calls the control plane which forwards the JSON-RPC request with
    the caller's tenant + bearer. Requires the server to have a
    reachable ``base_url``; a snapshot-only server can't be invoked.
    """

    store = _get_store(request)
    rec = await store.get(body.server) or await store.get_by_name(body.server)
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="mcp server not found"
        )
    if not rec.base_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "server has no base_url; live tool calls require a reachable "
                "MCP endpoint"
            ),
        )
    tenant = request.headers.get("X-Tenant-Id") or request.headers.get("X-CF-Tenant")
    authorization = request.headers.get("Authorization")
    return await _call_tool_live(
        rec.base_url,
        name=body.name,
        arguments=body.arguments,
        tenant=tenant,
        authorization=authorization,
    )


# ---------------------------------------------------------------------------
# Invocations (audit-backed)
# ---------------------------------------------------------------------------


@router.get(
    "/invocations",
    response_model=list[McpInvocationOut],
    summary="Recent MCP tool invocations",
)
async def list_invocations(
    repo: RepoDep,
    since: datetime | None = None,
    server: str | None = None,
    tool: str | None = None,
    limit: int = Query(100, ge=1, le=500),
) -> list[McpInvocationOut]:
    """Read the shipped audit log, filtered to MCP invocations.

    The audit log stores every mutation with a stable ``action``
    string. ``northbound-mcp`` writes ``mcp.tool.invoked`` (Phase 8);
    this router only projects those rows so the console has a
    zero-cost invocation feed.
    """

    rows = await repo.list_audit()
    out: list[McpInvocationOut] = []
    for row in reversed(rows):  # newest first
        if not row.action.startswith("mcp."):
            continue
        if since is not None and row.at < since:
            continue
        detail = dict(row.detail or {})
        row_server = detail.get("server") or detail.get("mcp_server")
        row_tool = detail.get("tool") or detail.get("tool_name")
        if server is not None and row_server != server:
            continue
        if tool is not None and row_tool != tool:
            continue
        out.append(
            McpInvocationOut(
                id=row.id,
                at=row.at,
                actor=row.actor,
                action=row.action,
                server=str(row_server) if row_server is not None else None,
                tool=str(row_tool) if row_tool is not None else None,
                detail=detail,
            )
        )
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# Policy view (read-only; empty until the policy-plane grows an iterator)
# ---------------------------------------------------------------------------


@router.get(
    "/policies",
    response_model=list[McpPolicyBinding],
    summary="MCP tool policy bindings (read-only view)",
)
async def list_policies(request: Request) -> list[McpPolicyBinding]:
    """Return the current MCP subject -> tool grants.

    The policy plane owns the actual store; when a real iterator
    lands we call it here. Until then we return an empty list --
    the console renders a "no bindings yet" empty state.
    """

    engine = getattr(request.app.state, "policy_engine", None)
    iterator = getattr(engine, "mcp_bindings", None) if engine is not None else None
    if not callable(iterator):
        return []
    try:
        raw = iterator()  # sync iterable per convention
    except Exception:  # pragma: no cover - defensive
        return []
    out: list[McpPolicyBinding] = []
    for row in raw or ():
        out.append(
            McpPolicyBinding(
                subject=str(row.get("subject", "")),
                tool=str(row.get("tool", "")),
                server=str(row.get("server", "")),
                granted=bool(row.get("granted", True)),
            )
        )
    return out


__all__ = [
    "McpInvocationOut",
    "McpPolicyBinding",
    "McpServerCreate",
    "McpServerOut",
    "McpServerRecord",
    "McpServerStore",
    "McpToolCallRequest",
    "McpToolCallResult",
    "McpToolOut",
    "router",
]