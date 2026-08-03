"""Pipelines router — the trigger-driven push plane (P1).

A *pipeline* is a configured, runnable flow that references an existing
connection (its **source**) and fans its governed output out to one or more
**sinks** (``docs/connectors/pipelines.md`` §2). It is the push-plane mirror
of a Connection: the console gets ``/pipelines`` + a "Create pipeline"
wizard, parallel to ``/connections`` + "New connection".

Design invariants (mirror :mod:`routers.connectors`)
----------------------------------------------------
1. **Persistence lives on the control plane.** Rows live in the repository
   next to connector instances and runs.
2. **A pipeline holds no secrets and no live connection.** The source is a
   connector-instance id; every credential stays in Vault behind the
   referenced connection / sink.
3. **Sinks are validated against the registry** (``GET /v1/sinks/types``,
   P0) at create time, plus the special ``connection.write`` sink.
4. **``:run`` composes existing machinery.** A manual run dispatches the
   source capability exactly like ``connectors/{id}:execute`` (reusing the
   northbound-rest forward) and records a ``PipelineRun`` linking the source
   run id and its per-sink deliveries.
5. **The fan-out is not here.** Deliveries are returned ``pending``: the
   source run completes asynchronously, and the results consumer pushes its
   records to the pipeline's sinks (P2,
   :mod:`control_plane_api.pipeline_sinks`). Schedule/event triggers are P3.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Any

from cf_auth import VerifiedPrincipal
from cf_core.capability import Classification
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status

from control_plane_api import audit, pipeline_schedule, pipeline_steps
from control_plane_api.authz import (
    ScopedTenantDep,
    is_platform_admin,
    require_permission,
    require_tenant_match,
)
from control_plane_api.deps import IdentityDep, PrincipalDep, RepoDep
from control_plane_api.http_errors import (
    CREATE_WITH_FK_RESPONSES,
    NOT_FOUND,
    merge,
)
from control_plane_api.pipeline_runner import start_pipeline_run
from control_plane_api.pipeline_write import MAX_WRITES_CEILING
from control_plane_api.records import (
    ConnectorInstanceRecord,
    PipelineRecord,
    PipelineRunRecord,
    RunRecord,
)
from control_plane_api.repository import DuplicateError, NotFoundError
from control_plane_api.routers.connectors import _forward_runtime, _northbound_client
from control_plane_api.routers.sinks import CONNECTION_WRITE_SINK, sink_type_ids
from control_plane_api.schemas import (
    PipelineCreate,
    PipelineOut,
    PipelineRunOut,
    PipelineUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/pipelines", tags=["pipelines"])

# Constrain the collection-item id so the greedy ``/{pipeline_id}`` route
# does not swallow the colon-suffix custom method ``/{pipeline_id}:run``
# (FastAPI has no built-in "no colon" path converter; same technique as
# ``routers/waves.py`` for ``:graduate`` / ``:reject``). A pipeline id is a
# UUID, which this pattern accepts.
PipelineIdPath = Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]+$")]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _load_pipeline(
    repo: Any, pipeline_id: str, principal: VerifiedPrincipal | None = None
) -> PipelineRecord:
    """Fetch a pipeline the caller is allowed to see.

    A pipeline id is a UUID handed out by the collection list, which is already
    tenant-scoped — but an id guessed or leaked from elsewhere must not become a
    cross-tenant read, and P6 puts these routes behind a console where ids
    travel in URLs. Another tenant's pipeline is reported as *absent* rather
    than forbidden: a 403 would confirm the id exists.

    ``principal`` defaults to ``None`` only for internal callers that have
    already established the tenant; every route passes one. In dev auth mode
    every caller is a platform admin, so this is a no-op offline.
    """

    pipeline = await repo.get_pipeline(pipeline_id)
    if pipeline is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="pipeline not found")
    if not is_platform_admin(principal) and (
        principal is None or pipeline.tenant_id != principal.tenant
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="pipeline not found")
    return pipeline  # type: ignore[no-any-return]


def _effective_capability(
    source: dict[str, Any], inst: ConnectorInstanceRecord
) -> str:
    capability = source.get("capability") or inst.default_capability
    if not capability:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                "pipeline source has no capability and the connection has no "
                "default_capability"
            ),
        )
    return capability


def _first_run_at(trigger: dict[str, Any]) -> datetime | None:
    """Due-time for a ``schedule`` trigger, or ``None`` for the other two.

    Validates the expression here so an unparseable schedule is a 400 at
    write time rather than a pipeline that looks active and never fires. The
    returned value is what makes the row visible to the P3 schedule loop —
    non-schedule triggers stay ``NULL`` and are invisible to it by
    construction.
    """

    if str(trigger.get("type") or "") != "schedule":
        return None
    try:
        return pipeline_schedule.first_run_at(str(trigger.get("schedule") or ""))
    except pipeline_schedule.InvalidSchedule as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


def _validate_steps(steps: list[dict[str, Any]]) -> None:
    """Reject an unrunnable governed step at write time (P5).

    Delegated to :func:`pipeline_steps.validate_steps` so the check and the
    engine share one implementation: a step the router accepted but the engine
    rejects would abort the fan-out at trigger time, and a governance step is
    the last thing that should fail only once it matters.
    """

    try:
        pipeline_steps.validate_steps(steps)
    except pipeline_steps.StepError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


async def _validate_sinks(
    repo: Any, tenant_id: str, sinks: list[dict[str, Any]]
) -> None:
    """Reject unknown sink types and malformed ``connection.write`` sinks."""

    valid = sink_type_ids()
    for sink in sinks:
        sink_type = sink.get("sink_type")
        if sink_type not in valid:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"unknown sink_type {sink_type!r}; see GET /v1/sinks/types"
                ),
            )
        if sink_type == CONNECTION_WRITE_SINK:
            await _validate_connection_write(repo, tenant_id, sink.get("config") or {})


async def _validate_connection_write(
    repo: Any, tenant_id: str, config: dict[str, Any]
) -> None:
    """Check a ``connection.write`` sink before it can ever fire (P4).

    Validated here rather than only at delivery time because this sink causes
    *irreversible* side effects on a trigger: the operator is present now, and
    a typo found now costs a form field, whereas the same typo found at
    delivery time costs a failed write at 3am — or worse, a successful write of
    the wrong thing.
    """

    target_id = config.get("connection_id")
    if not target_id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                "connection.write sink requires config.connection_id "
                "(the target connection to write to)"
            ),
        )
    target = await repo.get_connector_instance(target_id)
    if target is None or target.tenant_id != tenant_id:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=(
                f"connection.write target connection {target_id!r} not "
                "found for this tenant"
            ),
        )

    capability = str(config.get("capability") or "").strip()
    if not capability:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                "connection.write sink requires config.capability (the write "
                "or action capability to invoke on the target connection)"
            ),
        )
    await _assert_writable_capability(repo, target, capability)

    mapping = config.get("map")
    if mapping is not None and not isinstance(mapping, dict):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="connection.write config.map must be an object of input fields",
        )

    max_writes = config.get("max_writes")
    if max_writes is not None:
        try:
            parsed = int(max_writes)
        except (TypeError, ValueError):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="connection.write config.max_writes must be an integer",
            ) from None
        if not 1 <= parsed <= MAX_WRITES_CEILING:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail=(
                    "connection.write config.max_writes must be between 1 and "
                    f"{MAX_WRITES_CEILING}"
                ),
            )


async def _assert_writable_capability(
    repo: Any, target: ConnectorInstanceRecord, capability: str
) -> None:
    """Reject a capability the target connector does not offer for writing.

    Skipped when the pinned manifest is not in the local registry: an instance
    can legitimately run a version this control plane never published, and
    refusing then would block a valid pipeline over missing *metadata*. So the
    check tightens validation where it can and stays out of the way where it
    cannot — the delivery-time guards in :mod:`pipeline_write` are the
    backstop either way.
    """

    version = await repo.get_version(target.package_name, target.package_version)
    if version is None:
        return
    capabilities = {c.name: c for c in version.manifest.capabilities}
    found = capabilities.get(capability)
    if found is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                f"{target.package_name} has no capability {capability!r}; "
                f"available: {', '.join(sorted(capabilities)) or 'none'}"
            ),
        )
    if found.classification is Classification.READ:
        # A read capability in a write sink is a wiring mistake, not a policy
        # question: invoking it would produce records nobody consumes.
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                f"capability {capability!r} is classified read-only; a "
                "connection.write sink needs a write or action capability"
            ),
        )


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


@router.post(
    "",
    response_model=PipelineOut,
    status_code=status.HTTP_201_CREATED,
    responses=CREATE_WITH_FK_RESPONSES,
    summary="Create a pipeline",
    dependencies=[Depends(require_permission("connectors:write"))],
)
async def create_pipeline(
    body: PipelineCreate,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
) -> PipelineRecord:
    """Persist a new pipeline row.

    Validates that the tenant exists, the source connection exists and
    belongs to the tenant, a capability is resolvable, every sink references a
    known sink type, and every governed step is runnable. No runtime side
    effects.
    """

    require_tenant_match(principal, body.tenant_id)
    if await repo.get_tenant(body.tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tenant not found")

    inst = await repo.get_connector_instance(body.source.connection_id)
    if inst is None or inst.tenant_id != body.tenant_id:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=(
                f"source connection {body.source.connection_id!r} not found "
                "for this tenant"
            ),
        )
    source_dict = body.source.model_dump()
    _effective_capability(source_dict, inst)

    sinks = [s.model_dump() for s in body.sinks]
    await _validate_sinks(repo, body.tenant_id, sinks)

    steps = [s.model_dump() for s in body.steps]
    _validate_steps(steps)

    trigger = body.trigger.model_dump()
    record = PipelineRecord(
        tenant_id=body.tenant_id,
        name=body.name,
        display_name=body.display_name or body.name,
        trigger=trigger,
        source=source_dict,
        steps=steps,
        sinks=sinks,
        next_run_at=_first_run_at(trigger),
    )
    try:
        created = await repo.create_pipeline(record)
    except DuplicateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    await audit.record(
        repo,
        actor=actor,
        action="pipeline.create",
        resource_type="pipeline",
        resource_id=created.id,
        detail={"name": created.name, "sinks": [s["sink_type"] for s in sinks]},
    )
    return created


@router.get(
    "",
    response_model=list[PipelineOut],
    summary="List pipelines",
)
async def list_pipelines(
    repo: RepoDep,
    tenant_id: ScopedTenantDep,
    state: str | None = Query(default=None),
) -> list[PipelineRecord]:
    return await repo.list_pipelines(tenant_id=tenant_id, state=state)


# ---------------------------------------------------------------------------
# Run (manual trigger)
#
# The ``:run`` / ``/runs`` routes are declared before the greedy
# ``/{pipeline_id}`` GET/DELETE below, and those item routes additionally
# constrain the id (see ``PipelineIdPath``) so the bare ``[^/]+`` param can
# never swallow ``<id>:run``. Belt-and-braces against colon-method shadowing.
# ---------------------------------------------------------------------------


@router.post(
    "/{pipeline_id}:run",
    response_model=PipelineRunOut,
    responses=merge(NOT_FOUND),
    summary="Run a pipeline now (manual trigger)",
    dependencies=[Depends(require_permission("connectors:execute"))],
)
async def run_pipeline(
    pipeline_id: str,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
    request: Request,
) -> PipelineRunRecord:
    """Manually fire a pipeline.

    Dispatches the source capability (mirrors ``connectors/{id}:execute``)
    and records a :class:`PipelineRunRecord` linking the source run id and
    the per-sink delivery. The source run completes asynchronously via the
    runtime plane, and its completion drives the sink fan-out (P2) from the
    results consumer — so this returns while the deliveries are still
    ``pending``.

    The work itself lives in :func:`pipeline_runner.start_pipeline_run`,
    shared with the schedule and event triggers (P3); this handler only
    resolves the request into it and reports the HTTP-shaped failures.
    """

    pipeline = await _load_pipeline(repo, pipeline_id, principal)

    source = pipeline.source
    inst = await repo.get_connector_instance(source.get("connection_id", ""))
    if inst is None or inst.tenant_id != pipeline.tenant_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="pipeline source connection no longer exists",
        )
    capability = _effective_capability(source, inst)

    async def _dispatch(run: RunRecord) -> str | None:
        """Forward the source run to the runtime plane, as ``:execute`` does.

        Skipped when northbound-rest is not configured (offline dev): the
        run still lands in the store, it just never completes.
        """

        if _northbound_client(request) is None:
            return None
        forwarded = await _forward_runtime(
            request,
            method="POST",
            path=f"/v1/connections/{inst.name}/actions/{capability}",
            json_body={"input": run.input},
            extra_headers={"Idempotency-Key": run.id},
        )
        return (forwarded or {}).get("run_id")

    prun = await start_pipeline_run(
        repo,
        pipeline,
        instance=inst,
        capability=capability,
        trigger_type="manual",
        dispatch=_dispatch,
    )
    run_id = prun.run_ids[0] if prun.run_ids else ""

    await audit.record(
        repo,
        actor=actor,
        action="pipeline.run",
        resource_type="pipeline_run",
        resource_id=prun.id,
        detail={
            "pipeline_id": pipeline.id,
            "run_id": run_id,
            "capability": capability,
        },
    )
    return prun


@router.get(
    "/{pipeline_id}/runs",
    response_model=list[PipelineRunOut],
    responses=merge(NOT_FOUND),
    summary="List a pipeline's runs (newest first)",
)
async def list_pipeline_runs(
    pipeline_id: str,
    repo: RepoDep,
    principal: PrincipalDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[PipelineRunRecord]:
    await _load_pipeline(repo, pipeline_id, principal)
    return await repo.list_pipeline_runs(pipeline_id=pipeline_id, limit=limit)


@router.get(
    "/{pipeline_id}/runs/{run_id}",
    response_model=PipelineRunOut,
    responses=merge(NOT_FOUND),
    summary="Get one pipeline run",
)
async def get_pipeline_run(
    pipeline_id: str, run_id: str, repo: RepoDep, principal: PrincipalDep
) -> PipelineRunRecord:
    await _load_pipeline(repo, pipeline_id, principal)
    prun = await repo.get_pipeline_run(run_id)
    if prun is None or prun.pipeline_id != pipeline_id:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="pipeline run not found"
        )
    return prun


# ---------------------------------------------------------------------------
# Collection-item routes (declared last — see route-order note above).
# ---------------------------------------------------------------------------


@router.get(
    "/{pipeline_id}",
    response_model=PipelineOut,
    responses=merge(NOT_FOUND),
    summary="Get a pipeline",
)
async def get_pipeline(
    pipeline_id: PipelineIdPath, repo: RepoDep, principal: PrincipalDep
) -> PipelineRecord:
    return await _load_pipeline(repo, pipeline_id, principal)


@router.patch(
    "/{pipeline_id}",
    response_model=PipelineOut,
    responses=merge(NOT_FOUND, CREATE_WITH_FK_RESPONSES),
    summary="Update a pipeline",
    dependencies=[Depends(require_permission("connectors:write"))],
)
async def update_pipeline(
    pipeline_id: PipelineIdPath,
    body: PipelineUpdate,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
) -> PipelineRecord:
    """Patch a pipeline in place (P6).

    Sparse by design: every field is optional and an omitted one is left
    alone, so the console can save one edited node without resending the
    whole graph — and two operators editing different nodes do not silently
    revert each other.

    Every supplied field is re-validated exactly as at create time, using the
    same helpers. A pipeline that could not be created must not be reachable
    by editing one that could: otherwise "save an invalid step" becomes a
    two-request exploit around the create-time checks.

    Changing the trigger recomputes ``next_run_at``, which is what actually
    moves a pipeline into or out of the P3 schedule loop — switching a
    schedule to manual has to *clear* the due-time, or the loop would keep
    firing a pipeline the operator believes is manual now.
    """

    pipeline = await _load_pipeline(repo, pipeline_id, principal)
    require_tenant_match(principal, pipeline.tenant_id)

    updates: dict[str, Any] = {}
    changed: list[str] = []

    if body.display_name is not None:
        updates["display_name"] = body.display_name
        changed.append("display_name")

    if body.state is not None:
        updates["state"] = body.state
        changed.append("state")

    if body.source is not None:
        source = body.source.model_dump()
        inst = await repo.get_connector_instance(source.get("connection_id") or "")
        if inst is None or inst.tenant_id != pipeline.tenant_id:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                detail=(
                    f"source connection {source.get('connection_id')!r} not found "
                    "for this tenant"
                ),
            )
        _effective_capability(source, inst)
        updates["source"] = source
        changed.append("source")

    if body.sinks is not None:
        sinks = [s.model_dump() for s in body.sinks]
        if not sinks:
            # Mirrors ``PipelineCreate.sinks`` min_length=1. A pipeline with no
            # sink would run its source and throw the records away, which is
            # never what an edit meant.
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="a pipeline must keep at least one sink",
            )
        await _validate_sinks(repo, pipeline.tenant_id, sinks)
        updates["sinks"] = sinks
        changed.append("sinks")

    if body.steps is not None:
        steps = [s.model_dump() for s in body.steps]
        _validate_steps(steps)
        updates["steps"] = steps
        changed.append("steps")

    if body.trigger is not None:
        trigger = body.trigger.model_dump()
        updates["trigger"] = trigger
        updates["next_run_at"] = _first_run_at(trigger)
        changed.append("trigger")

    if not updates:
        # Nothing to do, and nothing to record. Returning the current row is
        # kinder than a 400: an idempotent save from a form the user did not
        # actually change is not an error.
        return pipeline

    updates["updated_at"] = datetime.now(UTC)
    try:
        updated = await repo.update_pipeline(pipeline.model_copy(update=updates))
    except NotFoundError as exc:
        # Deleted between the load and the write.
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="pipeline not found"
        ) from exc

    await audit.record(
        repo,
        actor=actor,
        action="pipeline.update",
        resource_type="pipeline",
        resource_id=updated.id,
        detail={"changed": changed},
    )
    return updated


@router.delete(
    "/{pipeline_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=merge(NOT_FOUND),
    summary="Delete a pipeline",
    dependencies=[Depends(require_permission("connectors:write"))],
)
async def delete_pipeline(
    pipeline_id: PipelineIdPath,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
) -> None:
    # Load first: the delete has to be refused for another tenant's pipeline,
    # and _load_pipeline is the one place that decision is made.
    pipeline = await _load_pipeline(repo, pipeline_id, principal)
    deleted = await repo.delete_pipeline(pipeline.id)
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="pipeline not found")
    await audit.record(
        repo,
        actor=actor,
        action="pipeline.delete",
        resource_type="pipeline",
        resource_id=pipeline_id,
        detail={"tenant_id": pipeline.tenant_id, "name": pipeline.name},
    )


__all__ = ["router"]
