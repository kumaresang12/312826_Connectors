"""Secret-rotation view (Phase C of the web-console API plan).

Web_page.md §5 asks for ``GET /v1/secret-refs/{id}/rotation`` -- the
console renders a "next rotation" widget next to each secret ref.
The rotation clock lives in Vault (per-lease TTL); this router
adapts Vault's ``sys/leases/lookup`` endpoint to a small,
console-friendly response shape.

Endpoints
---------

* ``GET /v1/secret-refs/{id}/rotation``  -- introspect the Vault lease
  behind a shipped :class:`SecretRefRecord`, returning issue-time /
  TTL / renew-info.

Design notes
------------

1. **Vault token is caller-supplied.** The framework does not mint
   tokens on the operator's behalf. The console forwards an
   ``X-Vault-Token`` header (issued via Vault's OIDC or userpass
   auth); this router copies it into the upstream request. When the
   header is missing we return a 401 with a ``ProblemDetail`` body
   so the console prompts the operator to authenticate.
2. **Lease id lives in the ref URI.** A ``vault://<path>#<lease>``
   URI carries the lease id in the fragment (existing convention on
   :class:`SecretRefRecord`); when the fragment is missing, the ref
   is a *static* secret and we return a 204 with a code the console
   renders as "no rotation".
3. **Read-only.** Actual rotation (``sys/leases/renew``,
   ``sys/leases/revoke``) is deferred to Phase D once we have a
   full-blown Vault agent story. This router only reads.
"""

from __future__ import annotations

from typing import Any

import httpx
from cf_http import ProblemDetail
from fastapi import APIRouter, Header, HTTPException, Path, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.deps import RepoDep
from control_plane_api.http_errors import (
    NOT_FOUND,
    UNAUTHORIZED,
    UPSTREAM_RESPONSES,
    merge,
)
from control_plane_api.settings import get_settings

router = APIRouter(prefix="/v1/secret-refs", tags=["secret-rotation"])


# ---------------------------------------------------------------------------
# Wire DTOs
# ---------------------------------------------------------------------------


class RotationInfo(BaseModel):
    """Console-friendly summary of a Vault lease.

    Fields track Vault's ``sys/leases/lookup`` response but with
    stable snake_case names and Python-native types where possible.
    """

    model_config = ConfigDict(extra="ignore")

    lease_id: str
    lease_duration_seconds: int = Field(
        default=0,
        description="Original lease TTL in seconds (``lease_duration`` in Vault).",
    )
    ttl_seconds: int = Field(
        default=0,
        description="Time remaining on the current lease, in seconds.",
    )
    renewable: bool = False
    issue_time: str | None = None
    expire_time: str | None = None


# ---------------------------------------------------------------------------
# Client lifecycle
# ---------------------------------------------------------------------------


def _get_or_build_client(request: Request) -> httpx.AsyncClient | None:
    settings = get_settings()
    if not settings.vault_url:
        return None
    client: httpx.AsyncClient | None = getattr(request.app.state, "vault_client", None)
    if client is None:
        client = httpx.AsyncClient(
            base_url=settings.vault_url.rstrip("/"),
            timeout=httpx.Timeout(10.0, connect=3.0),
            follow_redirects=False,
        )
        request.app.state.vault_client = client
    return client


async def close_vault_client(app: Any) -> None:
    client = getattr(app.state, "vault_client", None)
    if client is not None:
        try:
            await client.aclose()
        except Exception:  # pragma: no cover
            pass


def _unconfigured() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content=ProblemDetail(
            title="Service Unavailable",
            detail="Vault URL is not configured (set CF_CONTROL_VAULT_URL).",
            code="vault_not_configured",
        ).model_dump(mode="json"),
    )


def _upstream_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, httpx.TimeoutException):
        return JSONResponse(
            status_code=504,
            content=ProblemDetail(
                title="Gateway Timeout",
                detail="Vault did not respond in time.",
                code="vault_timeout",
            ).model_dump(mode="json"),
        )
    return JSONResponse(
        status_code=502,
        content=ProblemDetail(
            title="Bad Gateway",
            detail=f"Cannot reach Vault: {exc}",
            code="vault_unreachable",
        ).model_dump(mode="json"),
    )


# ---------------------------------------------------------------------------
# Lease-id extraction from the ref URI
# ---------------------------------------------------------------------------


def _lease_id_from_uri(uri: str) -> str | None:
    """Parse the lease id out of a ``vault://path#lease`` URI.

    Static secrets (``vault://kv/foo`` with no fragment) return ``None``
    -- the caller renders "no rotation" for them. Dynamic secrets
    (database creds, PKI leases, etc.) carry the lease id in the
    fragment so the router can look it up without extra state.
    """

    if "#" not in uri:
        return None
    _, _, tail = uri.partition("#")
    tail = tail.strip()
    return tail or None


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.get(
    "/{ref_id}/rotation",
    response_model=RotationInfo,
    responses=merge(
        {204: {"description": "Static secret; no rotation clock."}},
        UNAUTHORIZED,
        NOT_FOUND,
        UPSTREAM_RESPONSES,
        # Vault answered but rejected the token: forwarded as 403.
        {403: {"description": "X-Vault-Token lacks permission on sys/leases/lookup."}},
    ),
    summary="Look up the Vault lease clock for a secret ref",
)
async def get_rotation(
    ref_id: str = Path(..., min_length=1, max_length=128),
    *,
    request: Request,
    repo: RepoDep,
    x_vault_token: str | None = Header(default=None, alias="X-Vault-Token"),
) -> Any:
    """Fetch lease metadata for one secret ref.

    Returns 204 (no content) for static refs so the console can render
    "no rotation" without a special code path.
    """

    # Look up the ref record so we can (a) verify it exists and
    # (b) extract the lease id from its URI. We deliberately don't
    # forward the ref's URI as the lease -- the fragment is the
    # canonical lease id per the framework convention.
    refs = await repo.list_secret_refs(tenant_id=None)
    match = next((r for r in refs if r.id == ref_id), None)
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="secret ref not found"
        )

    lease_id = _lease_id_from_uri(match.uri)
    if lease_id is None:
        # Static secret: no rotation clock. 204 is deliberate --
        # a JSON body would imply "here's the info you asked for".
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    if not x_vault_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="X-Vault-Token header is required",
        )

    client = _get_or_build_client(request)
    if client is None:
        return _unconfigured()

    try:
        resp = await client.put(
            "/v1/sys/leases/lookup",
            headers={"X-Vault-Token": x_vault_token},
            json={"lease_id": lease_id},
        )
    except httpx.HTTPError as exc:
        return _upstream_error(exc)

    if resp.status_code == 404:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="lease not found in Vault",
        )
    if resp.status_code == 403:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="X-Vault-Token lacks sys/leases/lookup permission",
        )
    if resp.status_code >= 400:
        return JSONResponse(
            status_code=502,
            content=ProblemDetail(
                title="Bad Gateway",
                detail=f"Vault returned {resp.status_code}",
                code="vault_error",
                extra={"upstream_status": resp.status_code},
            ).model_dump(mode="json"),
        )

    body = resp.json() or {}
    data = body.get("data") or {}
    return RotationInfo(
        lease_id=str(data.get("id") or lease_id),
        lease_duration_seconds=int(data.get("lease_duration") or 0),
        ttl_seconds=int(data.get("ttl") or 0),
        renewable=bool(data.get("renewable") or False),
        issue_time=data.get("issue_time"),
        expire_time=data.get("expire_time"),
    ).model_dump(mode="json")


__all__ = ["RotationInfo", "close_vault_client", "router"]