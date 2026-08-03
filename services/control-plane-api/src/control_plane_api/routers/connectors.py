"""Connector-instance CRUD + lifecycle (Phase B of the web-console API plan).

A *connector instance* is a tenant-owned, configured incarnation of a
published connector package. The console lists, creates, updates, and
retires them here; the runtime worker (via ``northbound-rest``) is the
one that actually invokes ``validate`` / ``discover`` / ``plan`` /
``execute`` / ``upgrade`` / ``teardown`` on the connector's Python
package.

Design invariants
-----------------

1. **Persistence lives on the control plane.** The row lives in
   ``repository.list_connector_instances`` — same DB as the package
   registry — so the console never learns runtime plane DNS names.
2. **Runtime hooks are proxied.** ``validate``, ``discover``, ``plan``,
   ``upgrade``, ``teardown``, ``health`` are forwarded to
   ``northbound-rest`` when :attr:`Settings.northbound_rest_url` is
   configured; otherwise the endpoint returns a ``ProblemDetail`` 503
   with the same shape the proxy router uses so the console can
   degrade gracefully.
3. **Execute is a thin alias.** ``POST /v1/connectors/{id}:execute``
   resolves ``default_capability`` on the persisted instance, then
   forwards to ``POST /v1/connections/{name}/actions/{capability}`` on
   northbound-rest. The console never has to remember the capability
   for an instance.
4. **Checkpoints are inspected, not mutated.** The console reads
   ``GET /v1/connectors/{id}/checkpoints`` to display the latest
   sequence per capability; the runtime plane owns writes.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from cf_core.capability import Gate
from cf_http import ProblemDetail
from fastapi import APIRouter, Depends, HTTPException, Request, status

from control_plane_api import audit
from control_plane_api.authz import (
    ScopedTenantDep,
    require_permission,
    require_tenant_match,
)
from control_plane_api.deps import IdentityDep, PrincipalDep, RepoDep
from control_plane_api.handles import to_handle
from control_plane_api.http_errors import (
    CREATE_WITH_FK_RESPONSES,
    NOT_FOUND,
    merge,
)
from control_plane_api.records import ConnectorInstanceRecord
from control_plane_api.repository import DuplicateError, NotFoundError, Repository
from control_plane_api.schemas import (
    CheckpointOut,
    ConnectorActionRequest,
    ConnectorInstanceCreate,
    ConnectorInstanceOut,
    ConnectorInstanceUpdate,
)

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/v1/connectors", tags=["connectors"])


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


@router.post(
    "",
    response_model=ConnectorInstanceOut,
    status_code=status.HTTP_201_CREATED,
    responses=CREATE_WITH_FK_RESPONSES,
    summary="Create a connector instance",
    dependencies=[Depends(require_permission("connectors:write"))],
)
async def create_instance(
    body: ConnectorInstanceCreate,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
    request: Request,
) -> ConnectorInstanceRecord:
    """Persist a new instance row.

    Validation is deliberately shallow here: we confirm the tenant and
    package version exist, then hand the row to the repository. The
    runtime-side ``validate`` hook — which owns the config schema —
    runs through :func:`validate_instance` when the console asks for
    it (or when the runtime dispatches the first action).
    """

    require_tenant_match(principal, body.tenant_id)
    if await repo.get_tenant(body.tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tenant not found")
    if await repo.get_version(body.package_name, body.package_version) is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=(
                f"package {body.package_name}=={body.package_version} not found; "
                "publish it first via /v1/packages"
            ),
        )

    record = ConnectorInstanceRecord(
        tenant_id=body.tenant_id,
        name=body.name,
        package_name=body.package_name,
        package_version=body.package_version,
        display_name=body.display_name or body.name,
        default_capability=body.default_capability,
        config=dict(body.config),
    )
    try:
        created = await repo.create_connector_instance(record)
    except DuplicateError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e

    await audit.record(
        repo,
        actor=actor,
        action="connector_instance.create",
        resource_type="connector_instance",
        resource_id=created.id,
        detail={
            "tenant_id": created.tenant_id,
            "name": created.name,
            "package": f"{created.package_name}=={created.package_version}",
        },
    )

    # Surface any ``vault://`` config values in the console's Secrets
    # section by registering them as secret-reference metadata rows.
    # Best-effort + idempotent: the value never leaves Vault, and a
    # duplicate alias (re-create of the same-named connection) is fine.
    await _register_secret_refs(repo, created)

    # Register-on-create (B.M5): make the new instance reachable by the
    # runtime plane immediately — no JSON-file edit + restart of
    # northbound-rest. Best-effort by design: the control-plane row is
    # the source of truth, so a transient northbound-rest outage must not
    # fail instance creation. The connection can be re-registered later
    # (the northbound endpoint is idempotent on ``connection_id``).
    await _register_connection(request, created)

    return created


def _secret_alias(name: str, key: str) -> str:
    """Build a registry alias that satisfies the SecretRefCreate pattern.

    ``^[a-z][a-z0-9_\\-]{0,62}[a-z0-9]$`` — lowercase, alnum/``-``/``_``,
    must start with a letter and end alphanumeric. We slugify
    ``{connection}-{configKey}`` and clamp length.
    """
    import re

    raw = f"{name}-{key}".lower()
    slug = re.sub(r"[^a-z0-9_-]+", "-", raw).strip("-_")
    if not slug or not slug[0].isalpha():
        slug = f"s-{slug}" if slug else "secret"
    if not slug[-1].isalnum():
        slug = f"{slug}0"
    return slug[:64]


async def _register_secret_refs(
    repo: Repository, inst: ConnectorInstanceRecord
) -> None:
    """Register each ``vault://`` config value as a secret-reference row.

    Idempotent and non-fatal: swallows ``DuplicateError`` (alias already
    registered) and logs anything else so instance creation never fails
    on secret bookkeeping.
    """

    from control_plane_api.records import SecretRefRecord

    _, secret_refs = _partition_secret_refs(inst.config)
    for key, uri in secret_refs.items():
        ref = SecretRefRecord(
            tenant_id=inst.tenant_id,
            alias=_secret_alias(inst.name, key),
            uri=uri,
        )
        try:
            await repo.create_secret_ref(ref)
        except DuplicateError:
            continue
        except Exception as exc:  # pragma: no cover - bookkeeping only
            logger.warning(
                "failed to register secret ref for instance %s key %s: %s",
                inst.name,
                key,
                exc,
            )


@router.get(
    "",
    response_model=list[ConnectorInstanceOut],
    summary="List connector instances",
)
async def list_instances(
    repo: RepoDep,
    tenant_id: ScopedTenantDep,
    package_name: str | None = None,
    state: str | None = None,
) -> list[ConnectorInstanceRecord]:
    """List connector instances, optionally scoped.

    The console's connector-detail page passes ``package_name`` so it
    only shows instances of *that* connector (otherwise every tenant's
    instances of every connector leak into the list). ``state`` narrows
    to active/paused/disabled; ``tenant_id`` scopes to one tenant.
    """
    return await repo.list_connector_instances(
        tenant_id=tenant_id,
        package_name=package_name,
        state=state,
    )


@router.get(
    "/{instance_id}",
    response_model=ConnectorInstanceOut,
    responses=merge(NOT_FOUND),
    summary="Get a connector instance by id",
)
async def get_instance(
    instance_id: str,
    repo: RepoDep,
) -> ConnectorInstanceRecord:
    inst = await repo.get_connector_instance(instance_id)
    if inst is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="instance not found")
    return inst


@router.patch(
    "/{instance_id}",
    response_model=ConnectorInstanceOut,
    responses=merge(NOT_FOUND),
    summary="Update a connector instance",
    dependencies=[Depends(require_permission("connectors:write"))],
)
async def update_instance(
    instance_id: str,
    body: ConnectorInstanceUpdate,
    repo: RepoDep,
    actor: IdentityDep,
) -> ConnectorInstanceRecord:
    inst = await repo.get_connector_instance(instance_id)
    if inst is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="instance not found")

    from datetime import UTC, datetime

    changes: dict[str, Any] = {"updated_at": datetime.now(UTC)}
    if body.display_name is not None:
        changes["display_name"] = body.display_name
    if body.default_capability is not None:
        changes["default_capability"] = body.default_capability
    if body.config is not None:
        changes["config"] = dict(body.config)
    if body.state is not None:
        changes["state"] = body.state

    updated = inst.model_copy(update=changes)
    try:
        result = await repo.update_connector_instance(updated)
    except NotFoundError as e:  # pragma: no cover - guarded above
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(e)) from e

    await audit.record(
        repo,
        actor=actor,
        action="connector_instance.update",
        resource_type="connector_instance",
        resource_id=result.id,
        detail={k: v for k, v in changes.items() if k != "updated_at"},
    )
    return result


@router.delete(
    "/{instance_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=merge(NOT_FOUND),
    summary="Delete a connector instance (teardown row)",
    dependencies=[Depends(require_permission("connectors:write"))],
)
async def delete_instance(
    instance_id: str,
    repo: RepoDep,
    actor: IdentityDep,
    request: Request,
) -> None:
    # Grab the name before deleting so we can deregister the matching
    # northbound connection (B.M5). Missing instance -> 404 as before.
    inst = await repo.get_connector_instance(instance_id)
    ok = await repo.delete_connector_instance(instance_id)
    if not ok:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="instance not found")
    await audit.record(
        repo,
        actor=actor,
        action="connector_instance.delete",
        resource_type="connector_instance",
        resource_id=instance_id,
        detail={},
    )
    if inst is not None:
        await _deregister_connection(request, inst.name)
    return None



# ---------------------------------------------------------------------------
# Runtime lifecycle hooks (forwarded to northbound-rest when configured).
# ---------------------------------------------------------------------------


def _northbound_client(request: Request) -> httpx.AsyncClient | None:
    """Return the shared ``httpx.AsyncClient`` for the northbound plane.

    Reuses the same ``app.state.proxy_clients`` dict the proxy router
    manages so a single connection pool serves all forwarded traffic.
    """

    clients: dict[str, httpx.AsyncClient] = getattr(
        request.app.state, "proxy_clients", {}
    ) or {}
    return clients.get("northbound_rest_url")


def _partition_secret_refs(
    config: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Split ``config`` into (non-secret values, ``vault://`` secret refs).

    A value is treated as a secret reference when it is a string that
    starts with ``vault://`` — the only scheme the runtime accepts for a
    ``secret_refs`` entry. Everything else stays in ``config_values``.
    """
    config_values: dict[str, Any] = {}
    secret_refs: dict[str, str] = {}
    for key, value in config.items():
        if isinstance(value, str) and value.startswith("vault://"):
            secret_refs[key] = value
        else:
            config_values[key] = value
    return config_values, secret_refs


async def _register_connection(
    request: Request, inst: ConnectorInstanceRecord
) -> None:
    """Best-effort register the instance as a northbound connection.

    Maps a connector instance to the ``ResolvedConnection`` shape the
    runtime plane needs: ``connection_id`` is the instance ``name`` (the
    same id used by ``/v1/connections/{name}/actions/{capability}``),
    ``connector`` / ``connector_version`` come from the pinned package.

    Any config value that is a ``vault://`` URI is moved out of
    ``config_values`` and into ``secret_refs`` (keyed by the same field
    name). The runtime executor requires every ``secret_refs`` entry to
    be a ``vault://`` URI and refuses to run otherwise, and connectors
    read their credentials from ``config.secret_refs`` — so a secret
    typed into the create-connection wizard as ``field:
    "vault://…"`` only reaches the connector if it lands in
    ``secret_refs``. Non-secret config is left in ``config_values``.

    Silently skips when northbound-rest is not configured (many test /
    dev deployments) and swallows transient errors with a warning — the
    control-plane row remains the source of truth.
    """

    client = _northbound_client(request)
    if client is None:
        logger.debug(
            "northbound-rest not configured; skipping connection registration "
            "for instance %s",
            inst.name,
        )
        return

    headers: dict[str, str] = {"x-cf-forwarded-by": "control-plane-api"}
    for key in ("x-cf-principal", "authorization"):
        val = request.headers.get(key)
        if val is not None:
            headers[key] = val

    config_values, secret_refs = _partition_secret_refs(inst.config)
    payload: dict[str, Any] = {
        "connection_id": inst.name,
        "tenant": inst.tenant_id,
        "connector": inst.package_name,
        "connector_version": inst.package_version,
        "config_values": config_values,
        "secret_refs": secret_refs,
    }

    try:
        resp = await client.request(
            "POST", "/v1/connections", headers=headers, json=payload
        )
    except httpx.HTTPError as exc:  # pragma: no cover - network flake
        logger.warning(
            "connection registration for instance %s failed to reach "
            "northbound-rest: %s",
            inst.name,
            exc,
        )
        return

    if resp.status_code >= 400:
        logger.warning(
            "northbound-rest rejected connection registration for instance "
            "%s: %s %s",
            inst.name,
            resp.status_code,
            resp.text,
        )


def _lineage_dataset(package_name: str, connection_name: str):
    """Build the ``(namespace, name)`` dataset ref for a connection.

    Uses the connector package as the namespace and the connection name
    as the dataset name — the logical dataset a run of this connection
    reads/writes. Returns ``None`` if either fails the collector's
    ``DatasetRef`` validation (defensive; keeps lineage best-effort).
    """

    try:
        from control_plane_api.routers.lineage import DatasetRef

        return DatasetRef(namespace=package_name, name=connection_name)
    except Exception:  # pragma: no cover - odd package/connection names
        return None


async def _record_run_lineage(
    request: Request,
    *,
    run_id: str,
    inst: ConnectorInstanceRecord,
    capability: str,
    event_type: str,
) -> None:
    """Best-effort: record a coarse lineage event for a run.

    The lineage collector lives in-process on this control-plane app, and
    nothing in the runtime plane emits OpenLineage events yet — so without
    this the console's per-run lineage tab is always empty (404). We emit
    a connection-level event keyed by the *console* ``run_id`` (the id the
    run-detail page holds), so ``GET /v1/lineage/run/{run_id}`` resolves.

    ``START`` is emitted at dispatch, ``COMPLETE`` when the run finishes.
    Coarse by design (dataset = ``{package}:{connection}``); richer
    per-dataset lineage from the worker is a follow-up. Never raises.
    """

    try:
        from control_plane_api.routers.lineage import (
            DatasetRef,
            LineageEventRecord,
            _get_collector,
        )

        dataset = _lineage_dataset(inst.package_name, inst.name)
        if dataset is None:
            return
        job = DatasetRef(namespace="cf", name=f"{inst.package_name}.{capability}")
        coll = _get_collector(request)
        await coll.record(
            LineageEventRecord(
                event_type=event_type,  # type: ignore[arg-type]
                job=job,
                run_id=run_id,
                outputs=(dataset,),
                producer="control-plane-api",
            )
        )
    except Exception:  # pragma: no cover - lineage is best-effort telemetry
        logger.debug("lineage emit skipped for run %s", run_id, exc_info=True)


async def _deregister_connection(request: Request, name: str) -> None:
    """Best-effort remove the northbound connection for a deleted instance.

    Same failure posture as :func:`_register_connection`: skip silently
    when northbound-rest is unconfigured, warn (don't raise) on error. A
    404 from the runtime plane is fine — the connection was already gone.
    """

    client = _northbound_client(request)
    if client is None:
        return

    headers: dict[str, str] = {"x-cf-forwarded-by": "control-plane-api"}
    for key in ("x-cf-principal", "authorization"):
        val = request.headers.get(key)
        if val is not None:
            headers[key] = val

    try:
        resp = await client.request(
            "DELETE", f"/v1/connections/{name}", headers=headers
        )
    except httpx.HTTPError as exc:  # pragma: no cover - network flake
        logger.warning(
            "connection deregistration for %s failed to reach "
            "northbound-rest: %s",
            name,
            exc,
        )
        return

    if resp.status_code >= 400 and resp.status_code != status.HTTP_404_NOT_FOUND:
        logger.warning(
            "northbound-rest rejected connection deregistration for %s: %s %s",
            name,
            resp.status_code,
            resp.text,
        )


def _upstream_unavailable() -> HTTPException:
    """Uniform 503 when ``northbound-rest`` is not configured.

    Kept as an ``HTTPException`` (rather than a raw ``JSONResponse``)
    so the shared ``ProblemDetail`` handler renders it — one wire
    shape for every gateway error.
    """

    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=(
            "northbound-rest is not configured; set CF_CONTROL_NORTHBOUND_REST_URL "
            "to enable runtime lifecycle hooks"
        ),
    )


async def _forward_runtime(
    request: Request,
    *,
    method: str,
    path: str,
    json_body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Forward a runtime lifecycle call to northbound-rest.

    Returns the parsed JSON body. Non-2xx responses are surfaced as
    ``HTTPException`` so the shared problem-detail handler frames them
    consistently. ``extra_headers`` lets callers pass protocol headers
    the runtime plane expects out-of-body (e.g. ``Idempotency-Key``).
    """

    client = _northbound_client(request)
    if client is None:
        raise _upstream_unavailable()

    # Preserve the caller identity + tenant claim by forwarding
    # ``X-CF-Principal`` and ``Authorization`` verbatim; the runtime
    # plane's own auth layer will validate.
    headers: dict[str, str] = {}
    for key in ("x-cf-principal", "authorization"):
        val = request.headers.get(key)
        if val is not None:
            headers[key] = val
    headers["x-cf-forwarded-by"] = "control-plane-api"
    if extra_headers:
        headers.update(extra_headers)

    try:
        resp = await client.request(method, path, headers=headers, json=json_body)
    except httpx.ConnectError as exc:  # pragma: no cover - network flake
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"cannot reach northbound-rest: {exc}",
        ) from exc
    except httpx.TimeoutException as exc:  # pragma: no cover
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="northbound-rest timed out",
        ) from exc

    if resp.status_code >= 400:
        # Surface the upstream error verbatim inside a ProblemDetail
        # so the console sees exactly what the runtime plane said.
        try:
            upstream_body: Any = resp.json()
        except ValueError:
            upstream_body = {"raw": resp.text}
        raise HTTPException(
            status_code=resp.status_code,
            detail={"upstream": upstream_body},
        )

    try:
        return resp.json()  # type: ignore[no-any-return]
    except ValueError:  # pragma: no cover - runtime plane always JSONs
        return {"raw": resp.text}


async def _load_instance(
    repo: Any, instance_id: str
) -> ConnectorInstanceRecord:
    """Fetch an instance or raise 404. Used by every lifecycle route."""

    inst = await repo.get_connector_instance(instance_id)
    if inst is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="instance not found")
    return inst  # type: ignore[no-any-return]


#: Gates that mean "a human must see this before it runs". A capability
#: declaring one of them cannot be driven from ``:execute``, because
#: nothing on that path can obtain the approval — see
#: :func:`_assert_gate_permits_direct_execute`.
_APPROVAL_GATES = frozenset({Gate.HUMAN, Gate.JIT})


async def _assert_gate_permits_direct_execute(
    repo: Any, inst: ConnectorInstanceRecord, capability: str
) -> None:
    """Refuse a direct run of a capability whose manifest demands an approval.

    ``:execute`` dispatches straight to the runtime plane, and nothing on
    that path asks ``services/approvals`` for anything: the runtime
    ``GateResolver`` is never wired at boot and no producer populates
    ``RunRequest.gate_requirement``. So a ``human``/``jit`` capability
    reached this way would run *unattended* — the gate its author declared
    silently doing nothing.

    Refusing rather than waiting is deliberate. The resolver that could
    wait holds the run open in one process and does not survive a worker
    restart (it says so itself), whereas the pipeline write sink already
    has a durable two-phase gate that parks the run in a row and resumes
    it after a human decides. Pointing at the path that can actually honour
    the gate beats building a second, weaker one.

    Note the scope: pipeline writes do **not** come through here — they are
    dispatched from :mod:`control_plane_api.pipeline_write` directly to
    northbound-rest — so an approved write is unaffected.
    """

    version = await repo.get_version(inst.package_name, inst.package_version)
    if version is None:
        # The pinned version was never published to this control plane, so
        # its gate is unknowable. Left permissive to match
        # ``_assert_writable_capability`` in the pipelines router: refusing
        # every run of an unpublished version would break working
        # deployments over missing *metadata*. It does mean the refusal is
        # only as good as the registry.
        return
    found = next(
        (c for c in version.manifest.capabilities if c.name == capability), None
    )
    if found is None or found.gate not in _APPROVAL_GATES:
        return
    raise HTTPException(
        status.HTTP_403_FORBIDDEN,
        detail=(
            f"capability {capability!r} declares gate "
            f"{found.gate.value!r}, which requires a recorded human approval. "
            "Direct execution cannot obtain one; drive it from a pipeline "
            "'connection.write' sink, where the approval gate is enforced and "
            "survives a restart."
        ),
    )


# Map a manifest ConfigField.type to the Python type(s) a JSON config
# value must have. ``number`` accepts ints too (JSON has one number type);
# ``integer``/``number`` explicitly reject ``bool`` below (bool ⊂ int in
# Python but is semantically wrong here).
_CONFIG_PY_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "object": dict,
    "array": list,
}


def _looks_like_vault_ref(value: Any) -> bool:
    """True when ``value`` is a ``vault://`` reference (string or ``{uri}``)."""

    if isinstance(value, str):
        return value.startswith("vault://")
    if isinstance(value, dict):
        uri = value.get("uri")
        return isinstance(uri, str) and uri.startswith("vault://")
    return False


def _validate_config_against_manifest(
    manifest: Any, config: dict[str, Any]
) -> dict[str, Any]:
    """Check an instance ``config`` against the connector's declared schema.

    A control-plane-side ``validate()``: no runtime plane, no side effects.
    Confirms required fields are present, secret fields are ``vault://``
    references (not embedded literals), and value types match what the
    manifest declares. Returns a structured report; ``errors`` non-empty
    means the config is invalid.
    """

    schema = getattr(manifest, "config_schema", None)
    fields = list(getattr(schema, "fields", ()) or ())
    by_name = {f.name: f for f in fields}

    errors: list[str] = []
    warnings: list[str] = []
    checked: list[str] = []

    for f in fields:
        present = f.name in config
        value = config.get(f.name)

        if f.type == "secret":
            if not present:
                if f.required:
                    errors.append(
                        f"missing required secret '{f.name}' "
                        "(expected a vault:// reference)"
                    )
                continue
            if not _looks_like_vault_ref(value):
                warnings.append(
                    f"secret '{f.name}' is not a vault:// reference — store the "
                    "value in Vault and reference it instead of embedding a literal"
                )
            checked.append(f.name)
            continue

        # Non-secret field.
        if not present:
            if f.required and f.default is None:
                errors.append(f"missing required field '{f.name}' ({f.type})")
            continue

        expected = _CONFIG_PY_TYPES.get(f.type)
        if expected is not None:
            if f.type in ("integer", "number") and isinstance(value, bool):
                errors.append(f"field '{f.name}' must be {f.type}, got boolean")
            elif not isinstance(value, expected):
                errors.append(
                    f"field '{f.name}' must be {f.type}, got "
                    f"{type(value).__name__}"
                )
        checked.append(f.name)

    for key in config:
        if key not in by_name:
            warnings.append(
                f"config key '{key}' is not declared by this connector — "
                "it will be ignored at runtime unless the connector reads it"
            )

    return {
        "valid": not errors,
        "checked_fields": checked,
        "errors": errors,
        "warnings": warnings,
    }


@router.post(
    "/{instance_id}:validate",
    responses=merge(NOT_FOUND),
    summary="Validate an instance config against the connector manifest",
)
async def validate_instance(
    instance_id: str,
    repo: RepoDep,
    request: Request,
) -> dict[str, Any]:
    """Validate the instance config against its package manifest schema.

    Runs entirely in the control plane (no runtime plane round-trip and no
    side effects): the manifest is the source of truth for which fields a
    connector needs, their types, and which are Vault-backed secrets. A
    2xx with ``valid: true`` means the stored config satisfies the schema;
    a genuinely invalid config returns ``422`` with the specific reasons.
    """

    inst = await _load_instance(repo, instance_id)
    version = await repo.get_version(inst.package_name, inst.package_version)
    if version is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=(
                f"package {inst.package_name}=={inst.package_version} not found"
            ),
        )

    report = _validate_config_against_manifest(version.manifest, dict(inst.config))
    report["package"] = f"{inst.package_name}@{inst.package_version}"
    report["message"] = (
        f"Config satisfies the {report['package']} schema"
        if report["valid"]
        else f"Config does not satisfy the {report['package']} schema"
    )

    if not report["valid"]:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"validation": report},
        )
    return report


@router.post(
    "/{instance_id}:discover",
    responses=merge(NOT_FOUND),
    summary="Discover schemas / capabilities for an instance",
)
async def discover_instance(
    instance_id: str,
    repo: RepoDep,
    request: Request,
) -> dict[str, Any]:
    inst = await _load_instance(repo, instance_id)
    return await _forward_runtime(
        request,
        method="POST",
        path=f"/v1/connections/{inst.name}/discover",
    )


@router.post(
    "/{instance_id}:plan",
    responses=merge(NOT_FOUND),
    summary="Plan a capability run (dry-run)",
)
async def plan_instance(
    instance_id: str,
    body: ConnectorActionRequest,
    repo: RepoDep,
    request: Request,
) -> dict[str, Any]:
    inst = await _load_instance(repo, instance_id)
    capability = body.capability or inst.default_capability
    if not capability:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                "no capability specified and instance has no default_capability; "
                "pass 'capability' in the body or set one on the instance"
            ),
        )
    return await _forward_runtime(
        request,
        method="POST",
        path=f"/v1/connections/{inst.name}/plan/{capability}",
        json_body={"input": body.input},
    )


@router.post(
    "/{instance_id}:execute",
    responses=merge(NOT_FOUND),
    summary="Execute a capability run against an instance",
)
async def execute_instance(
    instance_id: str,
    body: ConnectorActionRequest,
    repo: RepoDep,
    actor: IdentityDep,
    request: Request,
) -> dict[str, Any]:
    """Dispatch a run against a connector instance.

    Resolves the effective capability (``body.capability`` overrides
    ``instance.default_capability``) and forwards to
    ``POST /v1/connections/{name}/actions/{capability}`` on
    northbound-rest, which owns idempotency + the run registry.

    The console-visible ``RunRecord`` is written here (with
    ``status='pending'``) so the runs router has something to list
    even before the runtime plane responds — the runtime plane will
    later flip status through the runs update path.
    """

    inst = await _load_instance(repo, instance_id)
    capability = body.capability or inst.default_capability
    if not capability:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                "no capability specified and instance has no default_capability"
            ),
        )
    # Before the run row exists: a refused dispatch must not leave a
    # `pending` run nobody will ever finish.
    await _assert_gate_permits_direct_execute(repo, inst, capability)

    # Persist a pending run so the console's runs page is authoritative
    # even when the runtime plane hasn't reported back yet.
    from control_plane_api.records import RunRecord

    run = RunRecord(
        tenant_id=inst.tenant_id,
        instance_id=inst.id,
        capability=capability,
        idempotency_key=body.idempotency_key or "",
        input=dict(body.input),
    )
    await repo.create_run(run)

    # Emit a START lineage event keyed by this console run id so the
    # run-detail lineage tab is populated (the runtime plane emits no
    # lineage events yet). Best-effort; never blocks dispatch.
    await _record_run_lineage(
        request, run_id=run.id, inst=inst, capability=capability, event_type="START"
    )

    # Forward. If the runtime plane isn't wired, we still return the
    # pending run so the console can display "queued locally".
    client = _northbound_client(request)
    forwarded: dict[str, Any] | None = None
    if client is not None:
        forwarded = await _forward_runtime(
            request,
            method="POST",
            path=f"/v1/connections/{inst.name}/actions/{capability}",
            # northbound-rest's ActionRequest accepts ONLY ``input`` (+
            # optional ``deadline``) in the body; the idempotency key
            # travels as the ``Idempotency-Key`` header. Putting it in
            # the body triggers a 422. Reuse our run id so replays of the
            # same console action converge on one runtime run.
            json_body={"input": body.input},
            extra_headers={"Idempotency-Key": body.idempotency_key or run.id},
        )

        # Correlate this console-facing run with the runtime ``run_id`` so
        # the results consumer (#1b) can flip it out of ``pending`` when
        # the worker publishes to ``cf.results.*``. Best-effort: a missing
        # upstream id just means the run stays pending (as before).
        external_run_id = (forwarded or {}).get("run_id")
        if external_run_id:
            run = run.model_copy(update={"external_run_id": str(external_run_id)})
            try:
                await repo.update_run(run)
            except NotFoundError:  # pragma: no cover - race on delete
                pass

    await audit.record(
        repo,
        actor=actor,
        action="connector_instance.execute",
        resource_type="run",
        resource_id=run.id,
        detail={"instance_id": inst.id, "capability": capability},
    )
    # When the call originates from the MCP bridge (principal
    # ``spiffe://mcp/{connector}/{capability}``) also emit an
    # ``mcp.tool.invoked`` row so the console's MCP → Invocations tab —
    # which filters audit on ``action.startswith("mcp.")`` — is populated.
    if isinstance(actor, str) and actor.startswith("spiffe://mcp/"):
        tool_name = f"{inst.package_name}__{capability}"
        await audit.record(
            repo,
            actor=actor,
            action="mcp.tool.invoked",
            resource_type="mcp_tool",
            resource_id=tool_name,
            detail={
                "tenant_id": inst.tenant_id,
                # ``tool``/``server`` are what the console invocations
                # projection reads (mcp_admin.list_invocations); keep them
                # in sync with the registered server name so filtering works.
                "tool": tool_name,
                "server": "connector-framework",
                "connector": inst.package_name,
                "capability": capability,
                "connection": inst.name,
                # Which account/bucket the agent selected (Connection
                # Handle, §5.5 of docs/connectors/connector_discovery.md) so the MCP
                # Invocations tab shows the resolved connection, not just
                # the tool.
                "handle": to_handle(inst.id),
                "run_id": run.id,
            },
        )
    return {
        "run_id": run.id,
        "status": run.status,
        "instance_id": inst.id,
        "capability": capability,
        "upstream": forwarded,
    }


@router.post(
    "/{instance_id}:upgrade",
    responses=merge(NOT_FOUND),
    summary="Upgrade an instance to a newer package version",
)
async def upgrade_instance(
    instance_id: str,
    repo: RepoDep,
    actor: IdentityDep,
    request: Request,
    target_version: str,
) -> ConnectorInstanceRecord:
    inst = await _load_instance(repo, instance_id)
    if await repo.get_version(inst.package_name, target_version) is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"package version {inst.package_name}=={target_version} not found",
        )

    from datetime import UTC, datetime

    updated = inst.model_copy(
        update={
            "package_version": target_version,
            "updated_at": datetime.now(UTC),
        }
    )
    result = await repo.update_connector_instance(updated)

    # Re-register the connection with the runtime plane so it picks up the
    # new pinned version. This is the same idempotent upsert used on
    # create (POST /v1/connections keyed by connection_id) and carries the
    # same best-effort posture: the control-plane row is the source of
    # truth, so a transient northbound-rest outage (or a missing runtime
    # plane in dev) must not fail the upgrade. We deliberately do NOT call
    # a dedicated ``/upgrade`` hook — northbound-rest doesn't expose one,
    # and re-registration already conveys the version change.
    await _register_connection(request, result)
    await audit.record(
        repo,
        actor=actor,
        action="connector_instance.upgrade",
        resource_type="connector_instance",
        resource_id=result.id,
        detail={
            "from_version": inst.package_version,
            "to_version": target_version,
        },
    )
    return result


@router.post(
    "/{instance_id}:teardown",
    responses=merge(NOT_FOUND),
    summary="Tear down an instance (drain + delete)",
)
async def teardown_instance(
    instance_id: str,
    repo: RepoDep,
    actor: IdentityDep,
    request: Request,
) -> dict[str, Any]:
    inst = await _load_instance(repo, instance_id)
    upstream: dict[str, Any] | None = None
    if _northbound_client(request) is not None:
        upstream = await _forward_runtime(
            request,
            method="POST",
            path=f"/v1/connections/{inst.name}/teardown",
        )
    await repo.delete_connector_instance(instance_id)
    await audit.record(
        repo,
        actor=actor,
        action="connector_instance.teardown",
        resource_type="connector_instance",
        resource_id=instance_id,
        detail={"upstream": upstream},
    )
    return {"instance_id": instance_id, "state": "torn_down", "upstream": upstream}


@router.get(
    "/{instance_id}/health",
    responses=merge(NOT_FOUND),
    summary="Health check for an instance",
)
async def health_instance(
    instance_id: str,
    repo: RepoDep,
    request: Request,
) -> dict[str, Any]:
    inst = await _load_instance(repo, instance_id)
    client = _northbound_client(request)
    if client is not None:
        # Prefer the runtime plane's view when it's wired. But northbound-rest
        # does not (yet) expose a per-connection ``/health`` route, so the
        # forward can 404; it can also be transiently unreachable (5xx). In
        # either case fall back to the local report rather than surfacing an
        # error on the console's Health card — same graceful-degrade posture
        # as the rest of this router.
        try:
            return await _forward_runtime(
                request,
                method="GET",
                path=f"/v1/connections/{inst.name}/health",
            )
        except HTTPException as exc:
            logger.info(
                "runtime health unavailable for %s (%s); using local report",
                inst.name,
                exc.status_code,
            )

    # Local health: instance row exists + not disabled. ``runtime`` reads
    # ``not_configured`` when there's no northbound plane at all, and
    # ``unavailable`` when it's wired but didn't answer the health probe.
    return {
        "status": "ok" if inst.state == "active" else inst.state,
        "instance_id": inst.id,
        "state": inst.state,
        "checks": {
            "repository": "ok",
            "runtime": "not_configured" if client is None else "unavailable",
        },
    }


# ---------------------------------------------------------------------------
# Checkpoints (read-only from the console)
# ---------------------------------------------------------------------------


@router.get(
    "/{instance_id}/checkpoints",
    response_model=list[CheckpointOut],
    responses=merge(NOT_FOUND),
    summary="List the latest checkpoint per capability for an instance",
)
async def list_checkpoints(
    instance_id: str,
    repo: RepoDep,
) -> list[Any]:
    inst = await _load_instance(repo, instance_id)
    return await repo.list_checkpoints(
        tenant_id=inst.tenant_id, instance_id=inst.id
    )


# Silence unused-import warnings for names only referenced for typing.
_ = ProblemDetail  # re-exported by http_errors; keeps the module import stable.


__all__ = ["router"]