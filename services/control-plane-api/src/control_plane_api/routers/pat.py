"""Personal Access Tokens (Phase B of the web-console API plan).

PATs are opaque bearer tokens issued to a subject (a human or a
service account) with a bounded scope + optional TTL. The wire
protocol is:

- ``POST /v1/pats``          issue: returns ``PATIssued`` (plaintext once)
- ``GET  /v1/pats``          list (filter by tenant): PATOut rows only
- ``GET  /v1/pats/{id}``     fetch metadata (never the plaintext)
- ``POST /v1/pats/{id}:revoke``  revoke (idempotent)

Storage
-------

* The plaintext token is a URL-safe 32-byte random string ("cfp_" +
  ``secrets.token_urlsafe(32)``) and is **never** persisted.
* We store a SHA-256 hex digest of the plaintext (``token_hash``). The
  ``cf-auth`` PAT verifier (Cross-cutting workstream in the plan)
  hashes an incoming bearer with the same function and looks it up by
  hash \u2014 no plaintext ever leaves the issuer.

Rotation is out of scope for this router (Phase C's
``secret_rotation`` picks it up); a caller who needs a new token
revokes and re-issues.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status

from control_plane_api import audit
from control_plane_api.authz import (
    ScopedTenantDep,
    require_permission,
    require_tenant_match,
)
from control_plane_api.deps import IdentityDep, PrincipalDep, RepoDep
from control_plane_api.http_errors import CREATE_WITH_FK_RESPONSES, NOT_FOUND, merge
from control_plane_api.records import PATRecord
from control_plane_api.repository import DuplicateError
from control_plane_api.schemas import PATCreate, PATIssued, PATOut

router = APIRouter(prefix="/v1/pats", tags=["pats"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_TOKEN_PREFIX = "cfp_"


def _mint_plaintext() -> str:
    """Return a freshly minted plaintext PAT.

    The ``cfp_`` prefix is a visible affordance so an operator who sees
    a leaked token in a log knows exactly what it is (matches the
    convention popularised by GitHub PATs).
    """

    return f"{_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"


def _hash_token(plaintext: str) -> str:
    """Return the hex SHA-256 of ``plaintext``.

    Matches the digest the ``cf-auth`` PAT verifier computes so the
    hashes line up on lookup.
    """

    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post(
    "",
    response_model=PATIssued,
    status_code=status.HTTP_201_CREATED,
    responses=CREATE_WITH_FK_RESPONSES,
    summary="Issue a personal access token",
    dependencies=[Depends(require_permission("pats:write"))],
)
async def issue_pat(
    body: PATCreate,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
) -> PATIssued:
    """Create a PAT and return the plaintext exactly once.

    The plaintext is never persisted. Callers must capture it from the
    response body \u2014 lost, they must revoke and reissue.
    """

    require_tenant_match(principal, body.tenant_id)
    if await repo.get_tenant(body.tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tenant not found")

    plaintext = _mint_plaintext()
    token_hash = _hash_token(plaintext)
    now = datetime.now(UTC)
    expires_at: datetime | None = None
    if body.ttl_seconds is not None:
        expires_at = now + timedelta(seconds=body.ttl_seconds)

    record = PATRecord(
        tenant_id=body.tenant_id,
        subject=body.subject,
        name=body.name,
        token_hash=token_hash,
        scopes=list(body.scopes),
        created_at=now,
        expires_at=expires_at,
    )
    try:
        created = await repo.create_pat(record)
    except DuplicateError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e

    # Audit records the *fact* of issuance and the identity (subject +
    # scopes), never the plaintext or the hash.
    await audit.record(
        repo,
        actor=actor,
        action="pat.issue",
        resource_type="pat",
        resource_id=created.id,
        detail={
            "tenant_id": created.tenant_id,
            "subject": created.subject,
            "name": created.name,
            "scopes": list(created.scopes),
        },
    )
    return PATIssued(
        id=created.id,
        tenant_id=created.tenant_id,
        subject=created.subject,
        name=created.name,
        scopes=list(created.scopes),
        created_at=created.created_at,
        expires_at=created.expires_at,
        revoked_at=created.revoked_at,
        plaintext=plaintext,
    )


@router.get(
    "",
    response_model=list[PATOut],
    summary="List PATs (metadata only; plaintext is never returned)",
)
async def list_pats(
    repo: RepoDep,
    tenant_id: ScopedTenantDep,
) -> list[PATRecord]:
    return await repo.list_pats(tenant_id=tenant_id)


@router.get(
    "/{pat_id}",
    response_model=PATOut,
    responses=merge(NOT_FOUND),
    summary="Get PAT metadata",
)
async def get_pat(
    pat_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]+$")],
    repo: RepoDep,
) -> PATRecord:
    pat = await repo.get_pat(pat_id)
    if pat is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="pat not found")
    return pat


@router.post(
    "/{pat_id}:revoke",
    response_model=PATOut,
    responses=merge(NOT_FOUND),
    summary="Revoke a PAT (idempotent)",
    dependencies=[Depends(require_permission("pats:write"))],
)
async def revoke_pat(
    pat_id: str,
    repo: RepoDep,
    actor: IdentityDep,
) -> PATRecord:
    revoked = await repo.revoke_pat(pat_id)
    if revoked is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="pat not found")
    await audit.record(
        repo,
        actor=actor,
        action="pat.revoke",
        resource_type="pat",
        resource_id=revoked.id,
        detail={"tenant_id": revoked.tenant_id, "subject": revoked.subject},
    )
    return revoked


__all__ = ["router"]