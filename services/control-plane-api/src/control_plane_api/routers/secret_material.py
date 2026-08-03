"""Write-through secret storage — the only path where the control plane
touches a secret *value*, and it never keeps one.

Why this exists
---------------
``routers/secrets.py`` is a metadata-only registry: it records that a
``vault://`` reference exists, never what it points at. That is the right
posture for the durable store (ADR-0002), but it left a usability hole —
the create-connection wizard could only *prefill a placeholder* like
``vault://secret/data/tenants/dev/servicenow/<connection>#token`` and the
operator had to go write that secret into Vault by hand, out of band. Most
users don't know Vault exists, let alone its path conventions.

This router closes that hole: the wizard collects the credential in a
password field, POSTs it here, and gets back the canonical ``vault://``
refs to embed in the connection config. From that point on everything is
identical to the hand-rolled flow — the control plane still stores only
refs, and the runtime still resolves them per-run through the broker.

Posture
-------
1. **Values are transient.** They exist only in the request body and the
   outbound Vault call. Nothing is persisted, echoed back, or logged; the
   audit row records *field names* and the Vault path, never a value.
2. **Token precedence.** A caller-supplied ``X-Vault-Token`` wins, which
   preserves ``secret_rotation.py``'s stricter stance ("the framework
   never issues privileged tokens on the operator's behalf"). Only when
   the header is absent do we fall back to ``CF_CONTROL_VAULT_TOKEN`` —
   the deployment opting in to storing credentials on the user's behalf.
   Unset both and the endpoint refuses with a 401 rather than guessing.
3. **Canonical paths only.** Callers do NOT choose the Vault path. It is
   derived as ``tenants/{tenant}/connectors/{connector}/{connection}``,
   matching the platform-wide convention the runtime and ingestion
   workers already read (``runtime_worker.secrets``,
   ``ingestion.vault_secrets``). That removes the possibility of a caller
   writing outside its own tenant subtree.
4. **Read-merge-write with CAS.** A connection's fields live in one KV v2
   secret, so writing one field must not drop its siblings. We read the
   current version, merge, and write with ``options.cas`` so a concurrent
   writer loses with a 409 instead of silently clobbering.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx
from cf_http import ProblemDetail
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api import audit
from control_plane_api.authz import require_permission, require_tenant_match
from control_plane_api.deps import IdentityDep, PrincipalDep, RepoDep
from control_plane_api.http_errors import (
    BAD_REQUEST,
    NOT_FOUND,
    UNAUTHORIZED,
    UPSTREAM_RESPONSES,
    merge,
)
from control_plane_api.records import SecretRefRecord
from control_plane_api.repository import DuplicateError
from control_plane_api.routers.connectors import _secret_alias as secret_alias
from control_plane_api.routers.secret_rotation import _get_or_build_client
from control_plane_api.settings import get_settings

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/secrets", tags=["secrets"])

#: Vault path/field charsets are constrained by the platform's SecretRef
#: URI regex (``vault://[A-Za-z0-9._\-/]+(#[A-Za-z0-9._\-]+)?$``). Field
#: names feed the URI fragment, so they must match the narrower set.
_FIELD_PATTERN = r"^[A-Za-z0-9._\-]{1,64}$"
_TENANT_PATTERN = r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$"
_CONNECTOR_PATTERN = r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$"
_CONNECTION_PATTERN = r"^[a-z0-9][a-z0-9._\-]{0,126}[a-z0-9]$"

#: Sanity ceilings. A connection credential set is a handful of short
#: strings; anything larger is a client bug (or an attempt to use Vault as
#: a blob store through us).
MAX_FIELDS = 32
MAX_VALUE_BYTES = 64 * 1024


class SecretMaterialIn(BaseModel):
    """Plaintext credentials for one connection, to be written to Vault."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str = Field(..., pattern=_TENANT_PATTERN)
    connector: str = Field(
        ..., pattern=_CONNECTOR_PATTERN, description="Package name, e.g. 'servicenow'."
    )
    connection: str = Field(
        ...,
        pattern=_CONNECTION_PATTERN,
        description="Connection name the refs are scoped to.",
    )
    values: dict[str, str] = Field(
        ...,
        min_length=1,
        description=(
            "Field name -> plaintext credential. Written to Vault and "
            "immediately discarded; never persisted or returned."
        ),
    )
    #: When true, also register each ref in the metadata registry so the
    #: console's secret-refs page lists them. Best-effort, and aliased the
    #: same way ``POST /v1/connectors`` aliases the refs it finds in a
    #: config, so the two paths converge on one row per credential.
    register_refs: bool = True


class SecretMaterialOut(BaseModel):
    """The refs to embed in a connection config. Carries no secret values."""

    path: str = Field(..., description="Vault KV v2 path written (no mount prefix).")
    mount: str
    version: int = Field(default=0, description="KV v2 version created by this write.")
    refs: dict[str, str] = Field(
        default_factory=dict, description="Field name -> vault:// URI."
    )


def _unconfigured() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content=ProblemDetail(
            title="Service Unavailable",
            detail="Vault URL is not configured (set CF_CONTROL_VAULT_URL).",
            code="vault_not_configured",
        ).model_dump(mode="json"),
    )


def _upstream_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, httpx.TimeoutException):
        return JSONResponse(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            content=ProblemDetail(
                title="Gateway Timeout",
                detail="Vault did not respond in time.",
                code="vault_timeout",
            ).model_dump(mode="json"),
        )
    return JSONResponse(
        status_code=status.HTTP_502_BAD_GATEWAY,
        content=ProblemDetail(
            title="Bad Gateway",
            detail=f"Cannot reach Vault: {exc}",
            code="vault_unreachable",
        ).model_dump(mode="json"),
    )


def secret_path(tenant: str, connector: str, connection: str) -> str:
    """Canonical KV v2 path for one connection's credentials.

    Mirrors the URI convention the runtime + ingestion workers resolve:
    ``vault://<mount>/data/tenants/{tenant}/connectors/{connector}/{connection}#field``.
    """
    return f"tenants/{tenant}/connectors/{connector}/{connection}"


def build_ref(mount: str, path: str, field: str) -> str:
    """Return the ``vault://`` URI for one field of a stored secret."""
    return f"vault://{mount}/data/{path}#{field}"


def _validate_values(values: dict[str, str]) -> None:
    """Reject credential maps that are schema-valid but unusable.

    These answer 400, not 422: 422 is FastAPI's own request-schema code
    (its documented body is an *array* of validation errors), whereas
    these are semantic rules about the map's contents — the same
    distinction the rest of the control plane draws.
    """
    if len(values) > MAX_FIELDS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"too many fields ({len(values)} > {MAX_FIELDS})",
        )
    pattern = re.compile(_FIELD_PATTERN)
    for name, value in values.items():
        if not pattern.match(name):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"field name {name!r} is not usable in a vault:// URI "
                    "fragment (allowed: letters, digits, '.', '_', '-')"
                ),
            )
        if value == "":
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail=f"field {name!r} has an empty value",
            )
        if len(value.encode("utf-8")) > MAX_VALUE_BYTES:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail=f"field {name!r} exceeds {MAX_VALUE_BYTES} bytes",
            )


async def _read_existing(
    client: httpx.AsyncClient, token: str, mount: str, path: str
) -> tuple[dict[str, Any], int]:
    """Return ``(data, version)`` for an existing secret, or ``({}, 0)``.

    A 404 means "nothing written here yet" — the normal first-write case.
    A 403 is surfaced so the caller learns their token lacks read access
    rather than getting a confusing CAS failure later.
    """
    resp = await client.get(
        f"/v1/{mount}/data/{path}", headers={"X-Vault-Token": token}
    )
    if resp.status_code == httpx.codes.NOT_FOUND:
        return {}, 0
    if resp.status_code == httpx.codes.FORBIDDEN:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Vault token lacks read permission on the connection secret path",
        )
    if resp.status_code >= httpx.codes.BAD_REQUEST:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail=f"Vault returned {resp.status_code} reading the existing secret",
        )
    body = resp.json() or {}
    payload = body.get("data") or {}
    data = payload.get("data") or {}
    metadata = payload.get("metadata") or {}
    version = int(metadata.get("version") or 0)
    return (data if isinstance(data, dict) else {}), version


@router.post(
    "/material",
    response_model=SecretMaterialOut,
    status_code=status.HTTP_201_CREATED,
    responses=merge(
        BAD_REQUEST,
        UNAUTHORIZED,
        NOT_FOUND,
        UPSTREAM_RESPONSES,
        {
            403: {"description": "Vault token lacks write permission on the path."},
            409: {"description": "Concurrent write to the same connection secret."},
            503: {"description": "Vault is not configured on the control plane."},
        },
    ),
    dependencies=[Depends(require_permission("secrets:write"))],
    summary="Store connection credentials in Vault and return vault:// refs",
)
async def store_secret_material(
    body: SecretMaterialIn,
    request: Request,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
    x_vault_token: str | None = Header(default=None, alias="X-Vault-Token"),
) -> Any:
    """Write ``body.values`` into Vault; respond with refs, never values."""
    require_tenant_match(principal, body.tenant_id)
    if await repo.get_tenant(body.tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tenant not found")
    _validate_values(body.values)

    settings = get_settings()
    client = _get_or_build_client(request)
    if client is None:
        return _unconfigured()

    token = x_vault_token or settings.vault_token
    if not token:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            detail=(
                "no Vault token available: supply X-Vault-Token or configure "
                "CF_CONTROL_VAULT_TOKEN to let the control plane store "
                "credentials on the caller's behalf"
            ),
        )

    mount = settings.vault_kv_mount
    path = secret_path(body.tenant_id, body.connector, body.connection)

    try:
        existing, version = await _read_existing(client, token, mount, path)
        # Merge so writing one field never drops its siblings; CAS makes a
        # concurrent writer fail loudly instead of clobbering.
        merged = {**existing, **body.values}
        resp = await client.post(
            f"/v1/{mount}/data/{path}",
            headers={"X-Vault-Token": token},
            json={"data": merged, "options": {"cas": version}},
        )
    except httpx.HTTPError as exc:
        return _upstream_error(exc)

    if resp.status_code == httpx.codes.FORBIDDEN:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Vault token lacks write permission on the connection secret path",
        )
    if resp.status_code == httpx.codes.BAD_REQUEST:
        # KV v2 returns 400 on a check-and-set mismatch.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=(
                "the connection secret changed while this write was in flight; "
                "retry"
            ),
        )
    if resp.status_code >= httpx.codes.BAD_REQUEST:
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content=ProblemDetail(
                title="Bad Gateway",
                detail=f"Vault returned {resp.status_code}",
                code="vault_error",
                extra={"upstream_status": resp.status_code},
            ).model_dump(mode="json"),
        )

    written_version = _version_of(resp, fallback=version + 1)
    refs = {name: build_ref(mount, path, name) for name in sorted(body.values)}

    if body.register_refs:
        await _register_refs(
            repo,
            tenant_id=body.tenant_id,
            connection=body.connection,
            refs=refs,
        )

    await audit.record(
        repo,
        actor=actor,
        action="secret_material.store",
        resource_type="secret_material",
        resource_id=path,
        # Field NAMES only — never a value, and never the URI fragment of
        # a resolved secret (same defence-in-depth as secrets.py).
        detail={
            "tenant_id": body.tenant_id,
            "connector": body.connector,
            "connection": body.connection,
            "fields": sorted(body.values),
            "version": written_version,
        },
    )
    log.info(
        "stored %d credential field(s) for %s/%s (tenant %s)",
        len(body.values),
        body.connector,
        body.connection,
        body.tenant_id,
    )
    return SecretMaterialOut(
        path=path, mount=mount, version=written_version, refs=refs
    ).model_dump(mode="json")


def _version_of(resp: httpx.Response, *, fallback: int) -> int:
    try:
        payload = (resp.json() or {}).get("data") or {}
        return int(payload.get("version") or fallback)
    except (ValueError, TypeError, AttributeError):
        return fallback


async def _register_refs(
    repo: Any, *, tenant_id: str, connection: str, refs: dict[str, str]
) -> None:
    """Best-effort mirror of the new refs into the metadata registry.

    Makes stored credentials visible on the console's secret-refs page
    without a second user action. A duplicate alias means the ref is
    already registered (an overwrite of the same field) — not an error.

    Deliberately reuses ``connectors.py``'s alias builder rather than
    inventing a scheme: creating a connection registers its own
    ``vault://`` config values too, so matching aliases makes whichever
    call lands second a no-op instead of a second row for one credential.
    """
    for field, uri in refs.items():
        record = SecretRefRecord(
            tenant_id=tenant_id, alias=secret_alias(connection, field), uri=uri
        )
        try:
            await repo.create_secret_ref(record)
        except DuplicateError:
            continue
        except Exception:  # pragma: no cover - registry is a convenience
            log.debug(
                "could not register secret ref alias %r", record.alias, exc_info=True
            )


__all__ = [
    "SecretMaterialIn",
    "SecretMaterialOut",
    "build_ref",
    "router",
    "secret_path",
]
