"""Connection-registry admin routes (``/v1/connections``).

These let the control plane register a connection *at runtime* — as
part of its ``POST /v1/connectors`` flow — so a newly-created instance
is reachable without editing ``CF_NR_CONNECTIONS_FILE`` and restarting
northbound-rest. Backed by whatever ``MutableConnectionResolver`` the
composition root wired in (SQL when ``CF_NR_DATABASE_URL`` is set,
in-memory otherwise).

Note: these paths sit *alongside* the action route
``POST /v1/connections/{cid}/actions/{cap}`` in ``routes.py`` — FastAPI
disambiguates by method + path shape.
"""

from __future__ import annotations

from fastapi import APIRouter, Path, Response, status
from fastapi.responses import JSONResponse

from northbound_rest.deps import IdentityDep, ResolverDep
from northbound_rest.dispatcher import ResolvedConnection
from northbound_rest.schemas import ConnectionCreate, ConnectionOut, ProblemDetail

router = APIRouter(prefix="/v1/connections", tags=["connections"])


def _out(connection_id: str, conn: ResolvedConnection) -> ConnectionOut:
    return ConnectionOut(
        connection_id=connection_id,
        tenant=conn.tenant,
        connector=conn.connector,
        connector_version=conn.connector_version,
        secret_refs=sorted(conn.secret_refs.keys()),
    )


@router.post(
    "",
    response_model=ConnectionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Register (or update) a connection",
)
async def create_connection(
    body: ConnectionCreate,
    resolver: ResolverDep,
    _identity: IdentityDep,
) -> Response:
    conn = ResolvedConnection(
        tenant=body.tenant,
        connector=body.connector,
        connector_version=body.connector_version,
        config_values=dict(body.config_values),
        secret_refs=dict(body.secret_refs),
    )
    await resolver.create(body.connection_id, conn)
    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=_out(body.connection_id, conn).model_dump(mode="json"),
    )


@router.get(
    "",
    response_model=list[ConnectionOut],
    summary="List registered connections",
)
async def list_connections(
    resolver: ResolverDep,
    _identity: IdentityDep,
) -> Response:
    items = await resolver.list_connections()
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=[_out(cid, conn).model_dump(mode="json") for cid, conn in items],
    )


@router.delete(
    "/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"model": ProblemDetail, "description": "Connection not found."}},
    summary="Deregister a connection",
)
async def delete_connection(
    resolver: ResolverDep,
    _identity: IdentityDep,
    connection_id: str = Path(..., min_length=1, max_length=128),
) -> Response:
    deleted = await resolver.delete(connection_id)
    if not deleted:
        body = ProblemDetail(
            title="Connection not found",
            detail=f"No connection with id {connection_id!r}.",
            code="connection_not_found",
        )
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=body.model_dump(mode="json"),
            media_type="application/problem+json",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


__all__ = ["router"]
