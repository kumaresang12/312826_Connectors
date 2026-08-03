"""Repository protocol + reference in-memory implementation.

The control-plane routers depend on `Repository`, never on a concrete
backend. Two backends ship:

- `InMemoryRepository` (this file): pure Python, used for tests and
  local dev.
- A future `SQLAlchemyRepository` (lives in an optional `[sql]` extra)
  provides the production PostgreSQL/SQLite path.

Keeping the interface small and typed means we can add a SQL backend
later without changing any HTTP-layer code.
"""

from __future__ import annotations

from asyncio import Lock
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Protocol

from cf_core import PackageLifecycle

from control_plane_api.records import (
    AuditRecord,
    CheckpointRecord,
    ConnectorInstanceRecord,
    FeatureFlagRecord,
    PackageRecord,
    PackageVersionRecord,
    PATRecord,
    PipelineRecord,
    PipelineRunRecord,
    RoleBindingRecord,
    RoleRecord,
    RunRecord,
    SecretRefRecord,
    TenantRecord,
)


class DuplicateError(ValueError):
    """Raised when a uniqueness constraint would be violated."""


class NotFoundError(LookupError):
    """Raised when a lookup finds nothing."""


class Repository(Protocol):
    # --- tenants -----------------------------------------------------------
    async def create_tenant(self, record: TenantRecord) -> TenantRecord: ...
    async def get_tenant(self, tenant_id: str) -> TenantRecord | None: ...
    async def list_tenants(self) -> list[TenantRecord]: ...

    # --- rbac --------------------------------------------------------------
    async def create_role(self, record: RoleRecord) -> RoleRecord: ...
    async def get_role(self, role_id: str) -> RoleRecord | None: ...
    async def list_roles(self) -> list[RoleRecord]: ...
    async def create_binding(self, record: RoleBindingRecord) -> RoleBindingRecord: ...
    async def list_bindings(self, tenant_id: str | None = None) -> list[RoleBindingRecord]: ...
    async def list_bindings_for_principal(
        self, tenant_id: str, principal: str
    ) -> list[RoleBindingRecord]: ...

    # --- packages ----------------------------------------------------------
    async def upsert_package(self, record: PackageRecord) -> PackageRecord: ...
    async def get_package(self, name: str) -> PackageRecord | None: ...
    async def list_packages(self) -> list[PackageRecord]: ...
    async def create_version(self, record: PackageVersionRecord) -> PackageVersionRecord: ...
    async def get_version(
        self, name: str, version: str
    ) -> PackageVersionRecord | None: ...
    async def list_versions(self, name: str) -> list[PackageVersionRecord]: ...
    async def latest_version(self, name: str) -> PackageVersionRecord | None: ...
    async def update_version_lifecycle(
        self, name: str, version: str, lifecycle: PackageLifecycle
    ) -> PackageVersionRecord | None: ...

    # --- secrets -----------------------------------------------------------
    async def create_secret_ref(self, record: SecretRefRecord) -> SecretRefRecord: ...
    async def list_secret_refs(
        self, tenant_id: str | None = None
    ) -> list[SecretRefRecord]: ...

    # --- audit -------------------------------------------------------------
    async def append_audit(self, record: AuditRecord) -> AuditRecord: ...
    async def list_audit(self) -> list[AuditRecord]: ...

    # --- Phase B: connector instances --------------------------------------
    async def create_connector_instance(
        self, record: ConnectorInstanceRecord
    ) -> ConnectorInstanceRecord: ...
    async def get_connector_instance(
        self, instance_id: str
    ) -> ConnectorInstanceRecord | None: ...
    async def list_connector_instances(
        self,
        tenant_id: str | None = None,
        package_name: str | None = None,
        state: str | None = None,
    ) -> list[ConnectorInstanceRecord]: ...
    async def update_connector_instance(
        self, record: ConnectorInstanceRecord
    ) -> ConnectorInstanceRecord: ...
    async def delete_connector_instance(self, instance_id: str) -> bool: ...

    # --- Phase B: runs -----------------------------------------------------
    async def create_run(self, record: RunRecord) -> RunRecord: ...
    async def get_run(self, run_id: str) -> RunRecord | None: ...
    async def get_run_by_external_id(
        self, external_run_id: str
    ) -> RunRecord | None: ...
    async def update_run(self, record: RunRecord) -> RunRecord: ...
    async def list_runs(
        self,
        *,
        tenant_id: str | None = None,
        instance_id: str | None = None,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[RunRecord], str | None]: ...

    # --- Phase B: checkpoints ---------------------------------------------
    async def upsert_checkpoint(
        self, record: CheckpointRecord
    ) -> CheckpointRecord: ...
    async def list_checkpoints(
        self, *, tenant_id: str | None = None, instance_id: str | None = None
    ) -> list[CheckpointRecord]: ...

    # --- Phase B: PATs -----------------------------------------------------
    async def create_pat(self, record: PATRecord) -> PATRecord: ...
    async def get_pat(self, pat_id: str) -> PATRecord | None: ...
    async def get_pat_by_hash(self, token_hash: str) -> PATRecord | None: ...
    async def list_pats(
        self, tenant_id: str | None = None
    ) -> list[PATRecord]: ...
    async def revoke_pat(self, pat_id: str) -> PATRecord | None: ...

    # --- Phase B: feature flags -------------------------------------------
    async def upsert_feature_flag(
        self, record: FeatureFlagRecord
    ) -> FeatureFlagRecord: ...
    async def list_feature_flags(
        self, tenant_id: str | None = None
    ) -> list[FeatureFlagRecord]: ...
    async def delete_feature_flag(self, flag_id: str) -> bool: ...

    # --- Pipeline plane: pipelines + pipeline runs ------------------------
    async def create_pipeline(self, record: PipelineRecord) -> PipelineRecord: ...
    async def get_pipeline(self, pipeline_id: str) -> PipelineRecord | None: ...
    async def list_pipelines(
        self, tenant_id: str | None = None, state: str | None = None
    ) -> list[PipelineRecord]: ...
    async def update_pipeline(self, record: PipelineRecord) -> PipelineRecord: ...
    async def delete_pipeline(self, pipeline_id: str) -> bool: ...
    async def claim_due_pipelines(
        self, *, now: datetime, limit: int = 50
    ) -> list[PipelineRecord]: ...
    async def clear_pending_tick(self, pipeline_id: str) -> None: ...
    async def list_pipelines_with_abandoned_tick(
        self, *, before: datetime, limit: int = 25
    ) -> list[PipelineRecord]: ...

    async def create_pipeline_run(
        self, record: PipelineRunRecord
    ) -> PipelineRunRecord: ...
    async def get_pipeline_run(self, run_id: str) -> PipelineRunRecord | None: ...
    async def update_pipeline_run(
        self, record: PipelineRunRecord
    ) -> PipelineRunRecord: ...
    async def claim_pipeline_runs_for_reconcile(
        self,
        *,
        status: str,
        now: datetime,
        lease_seconds: float,
        stale_before: datetime | None = None,
        limit: int = 25,
    ) -> list[PipelineRunRecord]: ...
    async def list_pipeline_runs(
        self,
        *,
        tenant_id: str | None = None,
        pipeline_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[PipelineRunRecord]: ...


class InMemoryRepository:
    """In-process repository. Thread-safe under asyncio (single Lock).

    Suitable for tests, local dev, and single-instance smoke deployments.
    Production uses the SQLAlchemy backend (optional `[sql]` extra).
    """

    def __init__(self) -> None:
        self._tenants: dict[str, TenantRecord] = {}
        self._roles: dict[str, RoleRecord] = {}
        self._bindings: list[RoleBindingRecord] = []
        self._packages: dict[str, PackageRecord] = {}
        self._versions: list[PackageVersionRecord] = []
        self._secret_refs: list[SecretRefRecord] = []
        self._audit: list[AuditRecord] = []
        # Phase B tables (tenant-scoped in-memory dicts / lists).
        self._instances: dict[str, ConnectorInstanceRecord] = {}
        self._runs: dict[str, RunRecord] = {}
        self._checkpoints: dict[tuple[str, str], CheckpointRecord] = {}
        self._pats: dict[str, PATRecord] = {}
        self._flags: dict[tuple[str, str], FeatureFlagRecord] = {}
        # Pipeline plane.
        self._pipelines: dict[str, PipelineRecord] = {}
        self._pipeline_runs: dict[str, PipelineRunRecord] = {}
        self._lock = Lock()

    # tenants -------------------------------------------------------------
    async def create_tenant(self, record: TenantRecord) -> TenantRecord:
        async with self._lock:
            if record.id in self._tenants:
                raise DuplicateError(f"tenant {record.id!r} exists")
            self._tenants[record.id] = record
            return record

    async def get_tenant(self, tenant_id: str) -> TenantRecord | None:
        return self._tenants.get(tenant_id)

    async def list_tenants(self) -> list[TenantRecord]:
        return sorted(self._tenants.values(), key=lambda t: t.created_at)

    # rbac ----------------------------------------------------------------
    async def create_role(self, record: RoleRecord) -> RoleRecord:
        async with self._lock:
            if record.id in self._roles:
                raise DuplicateError(f"role {record.id!r} exists")
            self._roles[record.id] = record
            return record

    async def get_role(self, role_id: str) -> RoleRecord | None:
        return self._roles.get(role_id)

    async def list_roles(self) -> list[RoleRecord]:
        return sorted(self._roles.values(), key=lambda r: r.created_at)

    async def create_binding(self, record: RoleBindingRecord) -> RoleBindingRecord:
        async with self._lock:
            for b in self._bindings:
                if (
                    b.tenant_id == record.tenant_id
                    and b.principal == record.principal
                    and b.role_id == record.role_id
                ):
                    raise DuplicateError("binding already exists")
            self._bindings.append(record)
            return record

    async def list_bindings(
        self, tenant_id: str | None = None
    ) -> list[RoleBindingRecord]:
        items: Iterable[RoleBindingRecord] = self._bindings
        if tenant_id is not None:
            items = (b for b in items if b.tenant_id == tenant_id)
        return sorted(items, key=lambda b: b.created_at)

    async def list_bindings_for_principal(
        self, tenant_id: str, principal: str
    ) -> list[RoleBindingRecord]:
        items = [
            b
            for b in self._bindings
            if b.tenant_id == tenant_id and b.principal == principal
        ]
        return sorted(items, key=lambda b: b.created_at)

    # packages ------------------------------------------------------------
    async def upsert_package(self, record: PackageRecord) -> PackageRecord:
        async with self._lock:
            existing = self._packages.get(record.name)
            if existing is None:
                self._packages[record.name] = record
                return record
            return existing

    async def get_package(self, name: str) -> PackageRecord | None:
        return self._packages.get(name)

    async def list_packages(self) -> list[PackageRecord]:
        return sorted(self._packages.values(), key=lambda p: p.name)

    async def create_version(
        self, record: PackageVersionRecord
    ) -> PackageVersionRecord:
        async with self._lock:
            for v in self._versions:
                if (
                    v.package_name == record.package_name
                    and v.version == record.version
                ):
                    raise DuplicateError(
                        f"{record.package_name} {record.version} already exists"
                    )
            self._versions.append(record)
            return record

    async def get_version(
        self, name: str, version: str
    ) -> PackageVersionRecord | None:
        for v in self._versions:
            if v.package_name == name and v.version == version:
                return v
        return None

    async def list_versions(self, name: str) -> list[PackageVersionRecord]:
        return sorted(
            (v for v in self._versions if v.package_name == name),
            key=lambda v: v.created_at,
        )

    async def latest_version(self, name: str) -> PackageVersionRecord | None:
        versions = await self.list_versions(name)
        return versions[-1] if versions else None

    async def update_version_lifecycle(
        self,
        name: str,
        version: str,
        lifecycle: PackageLifecycle,
    ) -> PackageVersionRecord | None:
        async with self._lock:
            for i, v in enumerate(self._versions):
                if v.package_name == name and v.version == version:
                    updated = v.model_copy(update={"lifecycle": lifecycle})
                    self._versions[i] = updated
                    return updated
            return None

    # secrets -------------------------------------------------------------
    async def create_secret_ref(self, record: SecretRefRecord) -> SecretRefRecord:
        async with self._lock:
            for r in self._secret_refs:
                if r.tenant_id == record.tenant_id and r.alias == record.alias:
                    raise DuplicateError(
                        f"alias {record.alias!r} already used by tenant "
                        f"{record.tenant_id!r}"
                    )
            self._secret_refs.append(record)
            return record

    async def list_secret_refs(
        self, tenant_id: str | None = None
    ) -> list[SecretRefRecord]:
        items: Iterable[SecretRefRecord] = self._secret_refs
        if tenant_id is not None:
            items = (r for r in items if r.tenant_id == tenant_id)
        return sorted(items, key=lambda r: r.created_at)

    # audit ---------------------------------------------------------------
    async def append_audit(self, record: AuditRecord) -> AuditRecord:
        async with self._lock:
            self._audit.append(record)
            return record

    async def list_audit(self) -> list[AuditRecord]:
        return list(self._audit)

    # ------------------------------------------------------------------
    # Phase B \u2014 connector instances, runs, checkpoints, PATs, flags.
    # ------------------------------------------------------------------

    # connector instances ------------------------------------------------
    async def create_connector_instance(
        self, record: ConnectorInstanceRecord
    ) -> ConnectorInstanceRecord:
        async with self._lock:
            # Uniqueness: (tenant_id, name) is the natural key on the wire
            # so the console can look an instance up by a stable slug.
            for existing in self._instances.values():
                if (
                    existing.tenant_id == record.tenant_id
                    and existing.name == record.name
                ):
                    raise DuplicateError(
                        f"connector instance {record.name!r} already exists "
                        f"for tenant {record.tenant_id!r}"
                    )
            self._instances[record.id] = record
            return record

    async def get_connector_instance(
        self, instance_id: str
    ) -> ConnectorInstanceRecord | None:
        return self._instances.get(instance_id)

    async def list_connector_instances(
        self,
        tenant_id: str | None = None,
        package_name: str | None = None,
        state: str | None = None,
    ) -> list[ConnectorInstanceRecord]:
        items: Iterable[ConnectorInstanceRecord] = self._instances.values()
        if tenant_id is not None:
            items = (i for i in items if i.tenant_id == tenant_id)
        if package_name is not None:
            items = (i for i in items if i.package_name == package_name)
        if state is not None:
            items = (i for i in items if i.state == state)
        return sorted(items, key=lambda i: i.created_at)

    async def update_connector_instance(
        self, record: ConnectorInstanceRecord
    ) -> ConnectorInstanceRecord:
        async with self._lock:
            if record.id not in self._instances:
                raise NotFoundError(f"instance {record.id!r} not found")
            self._instances[record.id] = record
            return record

    async def delete_connector_instance(self, instance_id: str) -> bool:
        async with self._lock:
            return self._instances.pop(instance_id, None) is not None

    # runs ---------------------------------------------------------------
    async def create_run(self, record: RunRecord) -> RunRecord:
        async with self._lock:
            if record.id in self._runs:
                raise DuplicateError(f"run {record.id!r} already exists")
            self._runs[record.id] = record
            return record

    async def get_run(self, run_id: str) -> RunRecord | None:
        return self._runs.get(run_id)

    async def get_run_by_external_id(
        self, external_run_id: str
    ) -> RunRecord | None:
        for run in self._runs.values():
            if run.external_run_id == external_run_id:
                return run
        return None

    async def update_run(self, record: RunRecord) -> RunRecord:
        async with self._lock:
            if record.id not in self._runs:
                raise NotFoundError(f"run {record.id!r} not found")
            self._runs[record.id] = record
            return record

    async def list_runs(
        self,
        *,
        tenant_id: str | None = None,
        instance_id: str | None = None,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[RunRecord], str | None]:
        """Cursor-paginated listing.

        Rows are sorted by ``started_at`` descending (newest first) so
        the console shows the most recent activity. ``cursor`` is the
        ``id`` of the last item on the previous page; runs at or after
        that boundary are skipped.
        """

        items = sorted(
            self._runs.values(), key=lambda r: r.started_at, reverse=True
        )
        if tenant_id is not None:
            items = [r for r in items if r.tenant_id == tenant_id]
        if instance_id is not None:
            items = [r for r in items if r.instance_id == instance_id]
        if status is not None:
            items = [r for r in items if r.status == status]

        # Walk to the cursor, then take `limit` items after it.
        if cursor is not None:
            for idx, r in enumerate(items):
                if r.id == cursor:
                    items = items[idx + 1 :]
                    break
            else:
                # Unknown cursor -> return empty page rather than 400ing;
                # the console treats an empty page as "end of stream".
                return [], None

        page = items[:limit]
        next_cursor = page[-1].id if len(items) > limit else None
        return page, next_cursor

    # checkpoints --------------------------------------------------------
    async def upsert_checkpoint(
        self, record: CheckpointRecord
    ) -> CheckpointRecord:
        async with self._lock:
            key = (record.instance_id, record.capability)
            existing = self._checkpoints.get(key)
            if existing is not None and existing.sequence > record.sequence:
                # Latest-wins: refuse to move the checkpoint backwards.
                raise DuplicateError(
                    f"checkpoint sequence {record.sequence} is older than "
                    f"existing {existing.sequence}"
                )
            self._checkpoints[key] = record
            return record

    async def list_checkpoints(
        self,
        *,
        tenant_id: str | None = None,
        instance_id: str | None = None,
    ) -> list[CheckpointRecord]:
        items: Iterable[CheckpointRecord] = self._checkpoints.values()
        if tenant_id is not None:
            items = (c for c in items if c.tenant_id == tenant_id)
        if instance_id is not None:
            items = (c for c in items if c.instance_id == instance_id)
        return sorted(items, key=lambda c: c.updated_at, reverse=True)

    # PATs ---------------------------------------------------------------
    async def create_pat(self, record: PATRecord) -> PATRecord:
        async with self._lock:
            for existing in self._pats.values():
                if (
                    existing.tenant_id == record.tenant_id
                    and existing.name == record.name
                    and existing.revoked_at is None
                ):
                    raise DuplicateError(
                        f"active PAT {record.name!r} already exists for "
                        f"tenant {record.tenant_id!r}"
                    )
            self._pats[record.id] = record
            return record

    async def get_pat(self, pat_id: str) -> PATRecord | None:
        return self._pats.get(pat_id)

    async def get_pat_by_hash(self, token_hash: str) -> PATRecord | None:
        # Linear scan is fine for the in-memory backend (dev/tests only);
        # the SQL backend indexes ``token_hash`` for the production path.
        for pat in self._pats.values():
            if pat.token_hash == token_hash:
                return pat
        return None

    async def list_pats(
        self, tenant_id: str | None = None
    ) -> list[PATRecord]:
        items: Iterable[PATRecord] = self._pats.values()
        if tenant_id is not None:
            items = (p for p in items if p.tenant_id == tenant_id)
        return sorted(items, key=lambda p: p.created_at)

    async def revoke_pat(self, pat_id: str) -> PATRecord | None:
        async with self._lock:
            existing = self._pats.get(pat_id)
            if existing is None:
                return None
            if existing.revoked_at is not None:
                return existing
            from datetime import UTC as _UTC
            from datetime import datetime as _dt

            updated = existing.model_copy(update={"revoked_at": _dt.now(_UTC)})
            self._pats[pat_id] = updated
            return updated

    # feature flags ------------------------------------------------------
    async def upsert_feature_flag(
        self, record: FeatureFlagRecord
    ) -> FeatureFlagRecord:
        async with self._lock:
            key = (record.tenant_id, record.key)
            existing = self._flags.get(key)
            if existing is not None:
                from datetime import UTC as _UTC
                from datetime import datetime as _dt

                updated = existing.model_copy(
                    update={
                        "value": record.value,
                        "description": record.description,
                        "updated_at": _dt.now(_UTC),
                    }
                )
                self._flags[key] = updated
                return updated
            self._flags[key] = record
            return record

    async def list_feature_flags(
        self, tenant_id: str | None = None
    ) -> list[FeatureFlagRecord]:
        items: Iterable[FeatureFlagRecord] = self._flags.values()
        if tenant_id is not None:
            items = (f for f in items if f.tenant_id == tenant_id)
        return sorted(items, key=lambda f: (f.tenant_id, f.key))

    async def delete_feature_flag(self, flag_id: str) -> bool:
        async with self._lock:
            for key, flag in list(self._flags.items()):
                if flag.id == flag_id:
                    del self._flags[key]
                    return True
            return False

    # ------------------------------------------------------------------
    # Pipeline plane — pipelines + pipeline runs.
    # ------------------------------------------------------------------

    # pipelines ----------------------------------------------------------
    async def create_pipeline(self, record: PipelineRecord) -> PipelineRecord:
        async with self._lock:
            for existing in self._pipelines.values():
                if (
                    existing.tenant_id == record.tenant_id
                    and existing.name == record.name
                ):
                    raise DuplicateError(
                        f"pipeline {record.name!r} already exists for tenant "
                        f"{record.tenant_id!r}"
                    )
            self._pipelines[record.id] = record
            return record

    async def get_pipeline(self, pipeline_id: str) -> PipelineRecord | None:
        return self._pipelines.get(pipeline_id)

    async def list_pipelines(
        self, tenant_id: str | None = None, state: str | None = None
    ) -> list[PipelineRecord]:
        items: Iterable[PipelineRecord] = self._pipelines.values()
        if tenant_id is not None:
            items = (p for p in items if p.tenant_id == tenant_id)
        if state is not None:
            items = (p for p in items if p.state == state)
        return sorted(items, key=lambda p: p.created_at)

    async def update_pipeline(self, record: PipelineRecord) -> PipelineRecord:
        async with self._lock:
            if record.id not in self._pipelines:
                raise NotFoundError(f"pipeline {record.id!r} not found")
            self._pipelines[record.id] = record
            return record

    async def delete_pipeline(self, pipeline_id: str) -> bool:
        async with self._lock:
            return self._pipelines.pop(pipeline_id, None) is not None

    async def claim_due_pipelines(
        self, *, now: datetime, limit: int = 50
    ) -> list[PipelineRecord]:
        """Take every due schedule pipeline and advance its ``next_run_at``.

        The claim is trivially atomic here — one process, one lock — but the
        semantics match the SQL backend deliberately: advance the clock under
        the lock *before* returning, so a caller that fires and crashes has
        already consumed the slot rather than replaying it forever.
        """

        from control_plane_api import pipeline_schedule  # noqa: PLC0415 - cycle

        claimed: list[PipelineRecord] = []
        async with self._lock:
            due = sorted(
                (
                    p
                    for p in self._pipelines.values()
                    if p.next_run_at is not None
                    and p.next_run_at <= now
                    and p.state == "active"
                ),
                key=lambda p: p.next_run_at or now,
            )[:limit]
            for pipeline in due:
                expr = str(pipeline.trigger.get("schedule") or "")
                try:
                    upcoming = pipeline_schedule.next_after(expr, now)
                except pipeline_schedule.InvalidSchedule:
                    # Disown rather than spin on a schedule we cannot read.
                    self._pipelines[pipeline.id] = pipeline.model_copy(
                        update={"next_run_at": None}
                    )
                    continue
                # The consumed tick is stamped alongside, so an interrupted
                # firing stays detectable — see the SQL backend for why.
                claimed_tick = pipeline.model_copy(
                    update={
                        "next_run_at": upcoming,
                        "pending_tick_at": pipeline.next_run_at,
                    }
                )
                self._pipelines[pipeline.id] = claimed_tick
                claimed.append(claimed_tick)
        return claimed

    async def clear_pending_tick(self, pipeline_id: str) -> None:
        async with self._lock:
            existing = self._pipelines.get(pipeline_id)
            if existing is not None:
                self._pipelines[pipeline_id] = existing.model_copy(
                    update={"pending_tick_at": None}
                )

    async def list_pipelines_with_abandoned_tick(
        self, *, before: datetime, limit: int = 25
    ) -> list[PipelineRecord]:
        return sorted(
            (
                p
                for p in self._pipelines.values()
                if p.pending_tick_at is not None and p.pending_tick_at <= before
            ),
            key=lambda p: p.pending_tick_at or before,
        )[:limit]

    # pipeline runs ------------------------------------------------------
    async def create_pipeline_run(
        self, record: PipelineRunRecord
    ) -> PipelineRunRecord:
        async with self._lock:
            if record.id in self._pipeline_runs:
                raise DuplicateError(f"pipeline run {record.id!r} already exists")
            if record.trigger_key is not None and any(
                r.pipeline_id == record.pipeline_id
                and r.trigger_key == record.trigger_key
                for r in self._pipeline_runs.values()
            ):
                # Mirrors the SQL unique index on
                # ``(pipeline_id, trigger_key)``: one event, or one schedule
                # tick, may only ever produce one run.
                raise DuplicateError(
                    f"pipeline {record.pipeline_id!r} already has a run for "
                    f"trigger {record.trigger_key!r}"
                )
            self._pipeline_runs[record.id] = record
            return record

    async def get_pipeline_run(self, run_id: str) -> PipelineRunRecord | None:
        return self._pipeline_runs.get(run_id)

    async def update_pipeline_run(
        self, record: PipelineRunRecord
    ) -> PipelineRunRecord:
        async with self._lock:
            if record.id not in self._pipeline_runs:
                raise NotFoundError(f"pipeline run {record.id!r} not found")
            self._pipeline_runs[record.id] = record
            return record

    async def claim_pipeline_runs_for_reconcile(
        self,
        *,
        status: str,
        now: datetime,
        lease_seconds: float,
        stale_before: datetime | None = None,
        limit: int = 25,
    ) -> list[PipelineRunRecord]:
        """Claim reconcilable runs, advancing each one's lease under the lock.

        Trivially atomic here — one process, one lock — but the semantics match
        the SQL backend deliberately: the lease is advanced *before* returning,
        so a caller that claims and then crashes has consumed the slot and will
        retry after the lease rather than immediately. Claimed records carry the
        new lease for the same reason as the SQL backend.
        """

        lease_until = now + timedelta(seconds=lease_seconds)
        claimed: list[PipelineRunRecord] = []
        async with self._lock:
            due = sorted(
                (
                    r
                    for r in self._pipeline_runs.values()
                    if r.status == status
                    and (r.next_reconcile_at is None or r.next_reconcile_at <= now)
                    and (stale_before is None or r.started_at <= stale_before)
                ),
                key=lambda r: r.started_at,
            )[:limit]
            for prun in due:
                leased = prun.model_copy(update={"next_reconcile_at": lease_until})
                self._pipeline_runs[prun.id] = leased
                claimed.append(leased)
        return claimed

    async def list_pipeline_runs(
        self,
        *,
        tenant_id: str | None = None,
        pipeline_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[PipelineRunRecord]:
        items = sorted(
            self._pipeline_runs.values(),
            key=lambda r: r.started_at,
            reverse=True,
        )
        if tenant_id is not None:
            items = [r for r in items if r.tenant_id == tenant_id]
        if pipeline_id is not None:
            items = [r for r in items if r.pipeline_id == pipeline_id]
        if status is not None:
            items = [r for r in items if r.status == status]
        return items[:limit]
