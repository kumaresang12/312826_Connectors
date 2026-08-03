"""FastAPI surface for northbound-mcp.

MCP defines a JSON-RPC 2.0 conversation. This module implements a
spec-faithful HTTP transport binding with two entry points:

- ``POST /mcp`` — a single JSON-RPC envelope in, a single envelope out.
- ``GET /mcp``  — a server-sent-events stream for server→client
  notifications (Phase 8 streamable HTTP transport).

Auth (Phase 8) is enforced by :mod:`northbound_mcp.auth`. In dev mode
(``settings.auth_mode="dev"``) the tenant comes from ``X-CF-Tenant`` and
no bearer token is required, which keeps the Phase 5.5 test surface
green. In production mode (``"keycloak"``) a valid JWT is mandatory and
``tools/call`` is gated on the ``mcp:call:<connector>__<capability>``
scope (or a matching wildcard).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing-only import
    from cf_dlp import DlpProfile, Scanner

from cf_auth import TokenVerifier, VerifiedPrincipal
from cf_http import install_problem_detail_handler
from cf_telemetry import (
    configure as configure_telemetry,
    install_asgi_middleware,
    make_metrics_asgi_app,
)
from fastapi import Depends, FastAPI, Header, Request
from pydantic import ValidationError
from runtime_worker import RunRequest

from northbound_mcp.auth import (
    AuthFailure,
    build_verifier,
    principal_can_call,
    principal_can_list_tool,
    resolve_principal,
)
from northbound_mcp.catalog import ExposedCapability, ToolCatalog
from northbound_mcp.resources import (
    RunLogStore,
    fill_prompt,
    prompts_catalog,
    read_resource,
    read_run_log,
    resources_for_tenant,
)
from northbound_mcp.dispatch import Dispatcher, InMemoryDispatcher
from northbound_mcp.jsonrpc import (
    JSONRPCErrorCode,
    JSONRPCRequest,
    JSONRPCResponse,
)
from northbound_mcp.settings import Settings
from northbound_mcp.sidekick import (
    DISCOVER_TOOL,
    ConnectionProvider,
    capabilities_discover,
    capability_details,
    is_sidekick_tool,
    sidekick_tools,
)

_DEFAULT_DEADLINE_SECONDS = 300


def _serialise_tool(entry: ExposedCapability) -> dict[str, Any]:
    """Shape a catalog entry into an MCP ``Tool`` object."""
    return {
        "name": entry.tool_name(),
        "title": entry.title,
        "description": entry.description,
        "inputSchema": entry.input_schema or {"type": "object"},
    }


def _extract_params(req: JSONRPCRequest) -> dict[str, Any]:
    """Return ``params`` as a dict.

    MCP always uses named params; JSON-RPC also allows positional
    (list) params, which we treat as invalid for the methods we serve
    since the spec pins them all as named.
    """
    if req.params is None:
        return {}
    if isinstance(req.params, dict):
        return req.params
    raise _ParamsMustBeObject


class _ParamsMustBeObject(Exception):
    """Internal signal: params were a JSON array, not an object."""


def _build_run_request(
    entry: ExposedCapability,
    *,
    tool_input: dict[str, Any],
    config_values: dict[str, Any],
    secret_refs: dict[str, str],
    idempotency_key: str | None,
    trace_id: str | None,
) -> RunRequest:
    now = datetime.now(UTC)
    return RunRequest(
        run_id=f"mcp-{uuid.uuid4().hex[:16]}",
        tenant=entry.tenant,
        connector=entry.connector,
        connector_version=entry.connector_version,
        capability=entry.capability,
        config_values=config_values,
        secret_refs=secret_refs,
        input=tool_input,
        idempotency_key=idempotency_key or f"mcp-idem-{uuid.uuid4().hex[:16]}",
        trace_id=trace_id or f"mcp-trace-{uuid.uuid4().hex[:16]}",
        deadline=now + timedelta(seconds=_DEFAULT_DEADLINE_SECONDS),
        attempt=1,
    )


# ---------------------------------------------------------------------------
# Anti-token-passthrough (Phase 8, slice 8.4)
# ---------------------------------------------------------------------------


_BEARER_LIKE_VALUES = ("bearer ", "authorization: bearer")


def _strip_passthrough_tokens(
    secret_refs: dict[str, str], *, inbound_bearer: str | None
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Return ``(clean_refs, stripped_keys)``.

    Any secret_ref value that looks like a raw bearer token — either
    starts with ``Bearer `` / ``Authorization: Bearer`` (case-insensitive)
    or equals the inbound JWT verbatim — is removed. The keys are
    returned so the caller can surface them in the audit trail.

    Rationale: the MCP layer is the anti-token-passthrough boundary. An
    agent must never smuggle its Keycloak-issued token into a downstream
    connector call disguised as a secret ref. Downstream credentials are
    always broker-minted (Phase 10).
    """
    clean: dict[str, str] = {}
    stripped: list[str] = []
    for k, v in secret_refs.items():
        if not isinstance(v, str):
            clean[k] = v  # type: ignore[assignment]
            continue
        lowered = v.strip().lower()
        looks_like_bearer = any(lowered.startswith(pfx) for pfx in _BEARER_LIKE_VALUES)
        matches_inbound = bool(inbound_bearer) and v.strip() == inbound_bearer
        if looks_like_bearer or matches_inbound:
            stripped.append(k)
            continue
        clean[k] = v
    return clean, tuple(stripped)


# ---------------------------------------------------------------------------
# Method handlers
# ---------------------------------------------------------------------------


async def _handle_initialize(
    req: JSONRPCRequest, settings: Settings
) -> JSONRPCResponse:
    # MCP's initialize handshake: echo the client's requested protocol
    # version if we support it, else return ours. We advertise ``tools``
    # capability; resources/prompts are added by slice 8.6.
    return JSONRPCResponse.ok(
        id=req.id,
        result={
            "protocolVersion": settings.protocol_version,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"listChanged": False, "subscribe": False},
                "prompts": {"listChanged": False},
            },
            "serverInfo": {
                "name": settings.server_name,
                "version": settings.server_version,
            },
        },
    )


async def _handle_tools_list(
    req: JSONRPCRequest,
    catalog: ToolCatalog,
    principal: VerifiedPrincipal,
    settings: Settings,
) -> JSONRPCResponse:
    entries = catalog.list_for_tenant(principal.tenant)
    # Filter out tools the caller couldn't invoke anyway. In dev mode
    # (or when scope enforcement is off) every entry passes through.
    if settings.require_scope_for_tools_call and settings.auth_mode != "dev":
        entries = tuple(
            e for e in entries
            if principal_can_list_tool(principal, e.tool_name())
        )
    tools = [_serialise_tool(e) for e in entries]
    # Always advertise the embedded cf-sidekick discovery tools (B-D2). They
    # carry no connection and are safe to call by any authenticated tenant
    # member; their results are tenant-scoped.
    tools.extend(sidekick_tools())
    return JSONRPCResponse.ok(id=req.id, result={"tools": tools})


async def _handle_sidekick_call(
    req: JSONRPCRequest,
    params: dict[str, Any],
    catalog: ToolCatalog,
    principal: VerifiedPrincipal,
    connection_provider: ConnectionProvider | None,
) -> JSONRPCResponse:
    """Handle a ``cf-sidekick__*`` meta-tool call (B-D2).

    No connector dispatch, no scope gate (there is no connector to
    authorize) — just a tenant-scoped read of the catalog + the tenant's
    exposed connections.
    """
    name = params["name"]
    arguments = params.get("arguments", {}) or {}
    if not isinstance(arguments, dict):
        return JSONRPCResponse.err(
            id=req.id,
            code=JSONRPCErrorCode.INVALID_PARAMS,
            message="tools/call 'arguments' must be an object",
        )

    if name == DISCOVER_TOOL:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return JSONRPCResponse.err(
                id=req.id,
                code=JSONRPCErrorCode.INVALID_PARAMS,
                message="capabilities_discover requires a non-empty 'query' string",
            )
        raw_limit = arguments.get("limit", 5)
        limit = raw_limit if isinstance(raw_limit, int) and raw_limit > 0 else 5
        result = await capabilities_discover(
            catalog=catalog,
            tenant=principal.tenant,
            query=query,
            limit=limit,
            connection_provider=connection_provider,
        )
    else:  # DETAILS_TOOL
        tools = arguments.get("tools")
        if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
            return JSONRPCResponse.err(
                id=req.id,
                code=JSONRPCErrorCode.INVALID_PARAMS,
                message="capability_details requires a 'tools' array of strings",
            )
        result = await capability_details(
            catalog=catalog,
            tenant=principal.tenant,
            tools=tools,
            connection_provider=connection_provider,
        )

    return JSONRPCResponse.ok(
        id=req.id,
        result={
            "content": [{"type": "json", "json": result}],
            "isError": False,
        },
    )


async def _handle_tools_call(
    req: JSONRPCRequest,
    catalog: ToolCatalog,
    dispatcher: Dispatcher,
    principal: VerifiedPrincipal,
    settings: Settings,
    idempotency_key: str | None,
    trace_id: str | None,
    inbound_bearer: str | None,
    connection_provider: ConnectionProvider | None = None,
) -> JSONRPCResponse:
    tenant = principal.tenant
    try:
        params = _extract_params(req)
    except _ParamsMustBeObject:
        return JSONRPCResponse.err(
            id=req.id,
            code=JSONRPCErrorCode.INVALID_PARAMS,
            message="params must be an object",
        )

    name = params.get("name")
    if not isinstance(name, str) or not name:
        return JSONRPCResponse.err(
            id=req.id,
            code=JSONRPCErrorCode.INVALID_PARAMS,
            message="tools/call requires a string 'name' param",
        )

    # cf-sidekick meta-tools (B-D2) short-circuit before the connector
    # catalog/scope/dispatch path — they carry no connection.
    if is_sidekick_tool(name):
        return await _handle_sidekick_call(
            req, params, catalog, principal, connection_provider
        )

    arguments = params.get("arguments", {}) or {}
    if not isinstance(arguments, dict):
        return JSONRPCResponse.err(
            id=req.id,
            code=JSONRPCErrorCode.INVALID_PARAMS,
            message="tools/call 'arguments' must be an object",
        )

    entry = catalog.find(tenant=tenant, tool_name=name)
    if entry is None:
        # -32002 (implementation-defined): distinct from "method not
        # found" so LLM clients can react differently to "unknown MCP
        # method" vs. "unknown tool".
        return JSONRPCResponse.err(
            id=req.id,
            code=JSONRPCErrorCode.CAPABILITY_NOT_EXPOSED,
            message=f"tool {name!r} is not exposed to tenant {tenant!r}",
        )

    # Scope check — skipped in dev mode so existing tests keep passing
    # without minting a token. In production the token must carry
    # ``mcp:call:{connector}__{cap}`` (or a wildcard).
    if settings.require_scope_for_tools_call and settings.auth_mode != "dev":
        if not principal_can_call(principal, name, connector=entry.connector):
            required = f"mcp:call:{entry.connector}__{entry.capability}"
            return JSONRPCResponse.err(
                id=req.id,
                code=JSONRPCErrorCode.FORBIDDEN,
                message=f"token does not carry required scope {required!r}",
                data={"required_scope": required},
            )

    # ``config_values``/``secret_refs`` are optional overrides — normally
    # the runtime resolves them from the connection record keyed by
    # (tenant, connector). Passing them explicitly is helpful for tests.
    config_values = params.get("config_values", {}) or {}
    secret_refs = params.get("secret_refs", {}) or {}
    if not isinstance(config_values, dict) or not isinstance(secret_refs, dict):
        return JSONRPCResponse.err(
            id=req.id,
            code=JSONRPCErrorCode.INVALID_PARAMS,
            message="config_values and secret_refs must be objects when provided",
        )

    # Anti-token-passthrough: strip any secret_ref that looks like a
    # bearer token echoed from the caller. Downstream calls always get
    # broker-minted credentials.
    secret_refs, stripped = _strip_passthrough_tokens(
        secret_refs, inbound_bearer=inbound_bearer
    )
    passthrough_data: dict[str, Any] = {}
    if stripped:
        passthrough_data["stripped_secret_refs"] = list(stripped)

    try:
        run_request = _build_run_request(
            entry,
            tool_input=arguments,
            config_values=config_values,
            secret_refs=secret_refs,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
        )
    except ValidationError as exc:
        return JSONRPCResponse.err(
            id=req.id,
            code=JSONRPCErrorCode.INVALID_PARAMS,
            message="failed to build RunRequest",
            data={"errors": exc.errors()},
        )

    result = await dispatcher.dispatch(run_request)
    if not result.ok:
        return JSONRPCResponse.err(
            id=req.id,
            code=JSONRPCErrorCode.TOOL_DISPATCH_FAILED,
            message=result.error_message or "tool dispatch failed",
            data={
                "run_id": result.run_id,
                "error_type": result.error_type,
                **passthrough_data,
            },
        )

    # MCP's Tool result shape: ``content`` is a list of typed content
    # blocks. We wrap the records list in a single ``json`` block so
    # LLM clients can render it verbatim. Streaming lands in slice 8.5.
    ok_result: dict[str, Any] = {
        "content": [
            {
                "type": "json",
                "json": {"records": list(result.records)},
            }
        ],
        "isError": False,
        "runId": result.run_id,
    }
    if stripped:
        ok_result["warnings"] = [
            {
                "code": "passthrough_secret_stripped",
                "message": (
                    "Refusing to forward bearer-like secret refs to the "
                    "connector. Use a Vault-brokered auth profile."
                ),
                "keys": list(stripped),
            }
        ]
    return JSONRPCResponse.ok(id=req.id, result=ok_result)


# ---------------------------------------------------------------------------
# Streamable HTTP (Phase 8, slice 8.5)
# ---------------------------------------------------------------------------


async def _sse_stream(session_id: str):
    """Yield the initial SSE frame(s) for a new streaming session.

    MCP's streamable HTTP transport is a hybrid: clients keep a long-
    lived ``GET /mcp`` open for server→client notifications, and use
    ``POST /mcp`` for request/response. Slice 8.5 wires the transport
    framing; per-session outbound queues arrive in a follow-up when
    approvals (Phase 11) need to push progress events.
    """
    # SSE frame: "event:" then "data:" then a blank line.
    yield (
        f"event: session\ndata: {{\"sessionId\": \"{session_id}\"}}\n\n"
    ).encode()


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_app(
    *,
    settings: Settings | None = None,
    catalog: ToolCatalog | None = None,
    dispatcher: Dispatcher | None = None,
    verifier: TokenVerifier | None = None,
    run_log_store: RunLogStore | None = None,
    dlp_scanner: "Scanner | None" = None,
    dlp_profile_for: "Callable[[str | None], DlpProfile] | None" = None,
    connection_provider: ConnectionProvider | None = None,
) -> FastAPI:
    settings = settings if settings is not None else Settings()
    catalog = catalog if catalog is not None else ToolCatalog()
    dispatcher = dispatcher if dispatcher is not None else InMemoryDispatcher()
    verifier = verifier if verifier is not None else build_verifier(settings)

    configure_telemetry("northbound-mcp")

    app = FastAPI(
        title="northbound-mcp",
        version="0.1.0",
        description="MCP JSON-RPC surface over HTTP.",
    )
    app.state.settings = settings
    app.state.catalog = catalog
    app.state.dispatcher = dispatcher
    app.state.verifier = verifier
    app.state.run_log_store = run_log_store
    app.state.connection_provider = connection_provider

    def get_settings(request: Request) -> Settings:
        return request.app.state.settings  # type: ignore[no-any-return]

    def get_catalog(request: Request) -> ToolCatalog:
        return request.app.state.catalog  # type: ignore[no-any-return]

    def get_dispatcher(request: Request) -> Dispatcher:
        return request.app.state.dispatcher  # type: ignore[no-any-return]

    def get_verifier(request: Request) -> TokenVerifier:
        return request.app.state.verifier  # type: ignore[no-any-return]

    def _err_response(
        id: Any, failure: AuthFailure
    ) -> JSONRPCResponse:
        return JSONRPCResponse.err(
            id=id,
            code=failure.code,
            message=failure.message,
            data={"reason": failure.reason},
        )

    @app.get("/v1/mcp/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/mcp")
    async def mcp_stream(
        request: Request,
        mcp_session_id: str | None = Header(default=None, alias="Mcp-Session-Id"),
    ) -> Any:
        # Deferred import so importing this module doesn't force starlette.
        from starlette.responses import StreamingResponse  # noqa: PLC0415

        session_id = mcp_session_id or uuid.uuid4().hex
        response = StreamingResponse(
            _sse_stream(session_id),
            media_type="text/event-stream",
        )
        # Echo the session id back so a client can correlate GET and
        # POST calls (MCP spec §Transport).
        response.headers["Mcp-Session-Id"] = session_id
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.post("/mcp")
    async def mcp_endpoint(
        request: Request,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_cf_tenant: str | None = Header(default=None, alias="X-CF-Tenant"),
        x_cf_idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        x_cf_trace_id: str | None = Header(default=None, alias="Traceparent"),
        mcp_session_id: str | None = Header(default=None, alias="Mcp-Session-Id"),
        settings: Settings = Depends(get_settings),  # noqa: B008
        catalog: ToolCatalog = Depends(get_catalog),  # noqa: B008
        dispatcher: Dispatcher = Depends(get_dispatcher),  # noqa: B008
        verifier: TokenVerifier = Depends(get_verifier),  # noqa: B008
    ) -> JSONRPCResponse:
        try:
            body = await request.json()
        except Exception:
            # -32700 per the JSON-RPC 2.0 spec: parse error.
            return JSONRPCResponse.err(
                id=None,
                code=JSONRPCErrorCode.PARSE_ERROR,
                message="request body is not valid JSON",
            )

        try:
            rpc = JSONRPCRequest.model_validate(body)
        except ValidationError as exc:
            # -32600 for shape violations; keep the details in ``data``
            # so a caller can pinpoint the offending field.
            return JSONRPCResponse.err(
                id=body.get("id") if isinstance(body, dict) else None,
                code=JSONRPCErrorCode.INVALID_REQUEST,
                message="malformed JSON-RPC envelope",
                data={"errors": exc.errors()},
            )

        # Notifications are ack-only per MCP; no auth check.
        if rpc.method.startswith("notifications/"):
            return JSONRPCResponse.ok(id=rpc.id, result={})

        # ``initialize`` is auth-optional so a client can negotiate the
        # protocol version before it has minted the right token. In
        # production auth_mode this still requires a valid token — the
        # requirements doc says every MCP call sits behind OAuth 2.1 —
        # so only dev-mode short-circuits.
        if rpc.method == "initialize" and settings.auth_mode == "dev":
            return await _handle_initialize(rpc, settings)

        # Everything else goes through the resource-server check.
        principal_or_failure = await resolve_principal(
            verifier=verifier,
            settings=settings,
            authorization_header=authorization,
            tenant_header=x_cf_tenant,
        )
        if isinstance(principal_or_failure, AuthFailure):
            return _err_response(rpc.id, principal_or_failure)
        principal = principal_or_failure

        # Extract the raw bearer once so the anti-passthrough check has
        # a reference value to compare secret_refs against.
        inbound_bearer: str | None = None
        if authorization:
            parts = authorization.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                inbound_bearer = parts[1].strip()

        if rpc.method == "initialize":
            return await _handle_initialize(rpc, settings)
        if rpc.method == "tools/list":
            return await _handle_tools_list(rpc, catalog, principal, settings)
        if rpc.method == "resources/list":
            resources = resources_for_tenant(catalog, principal.tenant)
            return JSONRPCResponse.ok(
                id=rpc.id,
                result={"resources": [r.to_wire() for r in resources]},
            )
        if rpc.method == "resources/read":
            try:
                params = _extract_params(rpc)
            except _ParamsMustBeObject:
                return JSONRPCResponse.err(
                    id=rpc.id,
                    code=JSONRPCErrorCode.INVALID_PARAMS,
                    message="params must be an object",
                )
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri:
                return JSONRPCResponse.err(
                    id=rpc.id,
                    code=JSONRPCErrorCode.INVALID_PARAMS,
                    message="resources/read requires a string 'uri' param",
                )
            content = read_resource(catalog=catalog, tenant=principal.tenant, uri=uri)
            if content is None:
                content = await read_run_log(
                    store=app.state.run_log_store,
                    tenant=principal.tenant,
                    uri=uri,
                )
            if content is None:
                return JSONRPCResponse.err(
                    id=rpc.id,
                    code=JSONRPCErrorCode.CAPABILITY_NOT_EXPOSED,
                    message=f"resource {uri!r} is not available to tenant {principal.tenant!r}",
                )
            return JSONRPCResponse.ok(
                id=rpc.id, result={"contents": [content]}
            )
        if rpc.method == "prompts/list":
            return JSONRPCResponse.ok(
                id=rpc.id,
                result={"prompts": [p.to_list_wire() for p in prompts_catalog()]},
            )
        if rpc.method == "prompts/get":
            try:
                params = _extract_params(rpc)
            except _ParamsMustBeObject:
                return JSONRPCResponse.err(
                    id=rpc.id,
                    code=JSONRPCErrorCode.INVALID_PARAMS,
                    message="params must be an object",
                )
            name = params.get("name")
            if not isinstance(name, str) or not name:
                return JSONRPCResponse.err(
                    id=rpc.id,
                    code=JSONRPCErrorCode.INVALID_PARAMS,
                    message="prompts/get requires a string 'name' param",
                )
            arguments = params.get("arguments", {}) or {}
            if not isinstance(arguments, dict):
                return JSONRPCResponse.err(
                    id=rpc.id,
                    code=JSONRPCErrorCode.INVALID_PARAMS,
                    message="prompts/get 'arguments' must be an object",
                )
            match = next((p for p in prompts_catalog() if p.name == name), None)
            if match is None:
                return JSONRPCResponse.err(
                    id=rpc.id,
                    code=JSONRPCErrorCode.CAPABILITY_NOT_EXPOSED,
                    message=f"prompt {name!r} is not defined",
                )
            try:
                filled = fill_prompt(match, arguments)
            except KeyError as exc:
                return JSONRPCResponse.err(
                    id=rpc.id,
                    code=JSONRPCErrorCode.INVALID_PARAMS,
                    message=f"prompt {name!r} is missing required arguments: {exc.args[0]}",
                )
            return JSONRPCResponse.ok(
                id=rpc.id,
                result=match.to_get_wire(filled_messages=filled),
            )
        if rpc.method == "tools/call":
            return await _handle_tools_call(
                rpc,
                catalog,
                dispatcher,
                principal,
                settings,
                x_cf_idempotency_key,
                x_cf_trace_id,
                inbound_bearer,
                connection_provider=request.app.state.connection_provider,
            )

        return JSONRPCResponse.err(
            id=rpc.id,
            code=JSONRPCErrorCode.METHOD_NOT_FOUND,
            message=f"method {rpc.method!r} is not implemented",
        )

    install_asgi_middleware(app, service_name="northbound-mcp")

    # Phase 12 (P-16): inline DLP on JSON responses (opt-in).
    if dlp_scanner is not None or dlp_profile_for is not None:
        from cf_dlp import PROFILE_STRICT, RegexScanner, install_dlp_middleware

        install_dlp_middleware(
            app,
            scanner=dlp_scanner or RegexScanner(),
            profile_for=dlp_profile_for or (lambda _t: PROFILE_STRICT),
        )

    metrics_app = make_metrics_asgi_app()
    if metrics_app is not None:  # pragma: no cover - only when prom is installed
        app.mount("/metrics", metrics_app)

    # JSON-RPC responses carry their own error envelope, but HTTP-level
    # failures (auth 401/403, method not allowed) still need to match
    # the console gateway shape.
    install_problem_detail_handler(app)

    return app


    __all__ = ["create_app"]
