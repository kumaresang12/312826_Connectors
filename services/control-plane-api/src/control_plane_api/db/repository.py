"""SQLAlchemy-backed `Repository` implementation.

Contract
--------
Behaves identically to `InMemoryRepository`: same ordering (creation
time), same uniqueness rules, same `DuplicateError` on conflict. The
control-plane HTTP layer depends only on the `Repository` protocol, so
swapping backends is a wiring change in `create_app`.

SQLite quirks
-------------
- `DateTime(timezone=True)` is stored naive by aiosqlite. Every `_to_*`
  helper re-attaches UTC so returned records match the in-memory shape.
- SQLite enforces UNIQUE constraints natively; we still catch
  `IntegrityError` uniformly (Postgres surfaces the same class).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from cf_core import ConnectorPackage, PackageLifecycle
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from control_plane_api.db import models as m
from control_plane_api.db.session import session_scope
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
from control_plane_api.repository import DuplicateError, NotFoundError

# ---------------------------------------------------------------------------
# Row <-> Record converters
# ---------------------------------------------------------------------------


def _utc(dt: datetime) -> datetime:
    """Return a UTC-aware copy of `dt` (SQLite drops tz on write)."""

    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _utc_opt(dt: datetime | None) -> datetime | None:
    """UTC-aware copy of an optional `dt` (``None`` passes through)."""

    return _utc(dt) if dt is not None else None


def _tenant_to_record(row: m.Tenant) -> TenantRecord:
    return TenantRecord(
        id=row.id, display_name=row.display_name, created_at=_utc(row.created_at)
    )


def _role_to_record(row: m.Role) -> RoleRecord:
    return RoleRecord(
        id=row.id,
        description=row.description,
        permissions=list(row.permissions or ()),
        created_at=_utc(row.created_at),
    )


def _binding_to_record(row: m.RoleBinding) -> RoleBindingRecord:
    return RoleBindingRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        principal=row.principal,
        role_id=row.role_id,
        created_at=_utc(row.created_at),
    )


def _package_to_record(row: m.Package) -> PackageRecord:
    return PackageRecord(
        name=row.name,
        vendor=row.vendor,
        display_name=row.display_name,
        created_at=_utc(row.created_at),
    )


def _version_to_record(row: m.PackageVersion) -> PackageVersionRecord:
    return PackageVersionRecord(
        id=row.id,
        package_name=row.package_name,
        version=row.version,
        lifecycle=PackageLifecycle(row.lifecycle),
        manifest=ConnectorPackage.model_validate(row.manifest),
        wheel_sha256=row.wheel_sha256,
        wheel_filename=row.wheel_filename,
        wheel_size=row.wheel_size,
        wheel_uri=row.wheel_uri,
        signature_bundle_uri=row.signature_bundle_uri,
        signature_verified=row.signature_verified,
        signature_verifier=row.signature_verifier,
        created_at=_utc(row.created_at),
    )


def _secret_to_record(row: m.SecretRefRow) -> SecretRefRecord:
    return SecretRefRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        alias=row.alias,
        uri=row.uri,
        created_at=_utc(row.created_at),
    )


def _audit_to_record(row: m.AuditRow) -> AuditRecord:
    return AuditRecord(
        id=row.id,
        at=_utc(row.at),
        actor=row.actor,
        action=row.action,
        resource_type=row.resource_type,
        resource_id=row.resource_id,
        detail=dict(row.detail or {}),
    )


def _instance_to_record(row: m.ConnectorInstanceRow) -> ConnectorInstanceRecord:
    return ConnectorInstanceRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        name=row.name,
        package_name=row.package_name,
        package_version=row.package_version,
        display_name=row.display_name,
        default_capability=row.default_capability,
        config=dict(row.config or {}),
        state=row.state,
        created_at=_utc(row.created_at),
        updated_at=_utc(row.updated_at),
    )


def _run_to_record(row: m.RunRow) -> RunRecord:
    return RunRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        instance_id=row.instance_id,
        capability=row.capability,
        status=row.status,
        external_run_id=row.external_run_id,
        pipeline_run_id=row.pipeline_run_id,
        idempotency_key=row.idempotency_key,
        attempts=row.attempts,
        input=dict(row.input or {}),
        records=list(row.records or []),
        error_type=row.error_type,
        error_message=row.error_message,
        started_at=_utc(row.started_at),
        finished_at=_utc_opt(row.finished_at),
    )


def _checkpoint_to_record(row: m.CheckpointRow) -> CheckpointRecord:
    return CheckpointRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        instance_id=row.instance_id,
        capability=row.capability,
        sequence=row.sequence,
        payload=dict(row.payload or {}),
        updated_at=_utc(row.updated_at),
    )


def _pat_to_record(row: m.PATRow) -> PATRecord:
    return PATRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        subject=row.subject,
        name=row.name,
        token_hash=row.token_hash,
        scopes=list(row.scopes or []),
        created_at=_utc(row.created_at),
        expires_at=_utc_opt(row.expires_at),
        revoked_at=_utc_opt(row.revoked_at),
    )


def _pipeline_to_record(row: m.PipelineRow) -> PipelineRecord:
    return PipelineRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        name=row.name,
        display_name=row.display_name,
        trigger=dict(row.trigger or {}),
        source=dict(row.source or {}),
        steps=list(row.steps or []),
        sinks=list(row.sinks or []),
        state=row.state,
        next_run_at=_utc_opt(row.next_run_at),
        pending_tick_at=_utc_opt(row.pending_tick_at),
        created_at=_utc(row.created_at),
        updated_at=_utc(row.updated_at),
    )


def _pipeline_run_to_record(row: m.PipelineRunRow) -> PipelineRunRecord:
    return PipelineRunRecord(
        id=row.id,
        pipeline_id=row.pipeline_id,
        tenant_id=row.tenant_id,
        trigger_type=row.trigger_type,
        status=row.status,
        run_ids=list(row.run_ids or []),
        trigger_key=row.trigger_key,
        sink_delivery=list(row.sink_delivery or []),
        steps_applied=list(row.steps_applied or []),
        dlq=list(row.dlq or []),
        error_type=row.error_type,
        error_message=row.error_message,
        started_at=_utc(row.started_at),
        finished_at=_utc_opt(row.finished_at),
        # Coerced rather than trusted: the column is NOT NULL going forward, but
        # a row written before the migration's server_default took effect would
        # otherwise fail validation on read.
        reconcile_attempts=int(row.reconcile_attempts or 0),
        next_reconcile_at=_utc_opt(row.next_reconcile_at),
    )


def _flag_to_record(row: m.FeatureFlagRow) -> FeatureFlagRecord:
    return FeatureFlagRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        key=row.key,
        value=row.value,
        description=row.description,
        created_at=_utc(row.created_at),
        updated_at=_utc(row.updated_at),
    )


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SQLAlchemyRepository:
    """Async SQL-backed repository.

    A single sessionmaker is retained; each call opens a short-lived
    session via `session_scope` so callers don't share a unit of work
    across requests (matches the FastAPI request lifecycle).
    """

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    # -- helpers ---------------------------------------------------------

    @staticmethod
    def _duplicate(err: IntegrityError, msg: str) -> DuplicateError:
        raise DuplicateError(msg) from err

    async def _all(self, session: AsyncSession, stmt: Any) -> Sequence[Any]:
        result = await session.execute(stmt)
        return result.scalars().all()

    # ----- tenants ------------------------------------------------------

    async def create_tenant(self, record: TenantRecord) -> TenantRecord:
        async with session_scope(self._sm) as s:
            row = m.Tenant(
                id=record.id,
                display_name=record.display_name,
                created_at=record.created_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                self._duplicate(e, f"tenant {record.id!r} exists")
            return _tenant_to_record(row)

    async def get_tenant(self, tenant_id: str) -> TenantRecord | None:
        async with self._sm() as s:
            row = await s.get(m.Tenant, tenant_id)
            return _tenant_to_record(row) if row else None

    async def list_tenants(self) -> list[TenantRecord]:
        async with self._sm() as s:
            rows = await self._all(s, select(m.Tenant).order_by(m.Tenant.created_at))
            return [_tenant_to_record(r) for r in rows]

    # ----- rbac ---------------------------------------------------------

    async def create_role(self, record: RoleRecord) -> RoleRecord:
        async with session_scope(self._sm) as s:
            row = m.Role(
                id=record.id,
                description=record.description,
                permissions=list(record.permissions),
                created_at=record.created_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                self._duplicate(e, f"role {record.id!r} exists")
            return _role_to_record(row)

    async def get_role(self, role_id: str) -> RoleRecord | None:
        async with self._sm() as s:
            row = await s.get(m.Role, role_id)
            return _role_to_record(row) if row else None

    async def list_roles(self) -> list[RoleRecord]:
        async with self._sm() as s:
            rows = await self._all(s, select(m.Role).order_by(m.Role.created_at))
            return [_role_to_record(r) for r in rows]

    async def create_binding(self, record: RoleBindingRecord) -> RoleBindingRecord:
        async with session_scope(self._sm) as s:
            row = m.RoleBinding(
                id=record.id,
                tenant_id=record.tenant_id,
                principal=record.principal,
                role_id=record.role_id,
                created_at=record.created_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                self._duplicate(e, "binding already exists")
            return _binding_to_record(row)

    async def list_bindings(
        self, tenant_id: str | None = None
    ) -> list[RoleBindingRecord]:
        async with self._sm() as s:
            stmt = select(m.RoleBinding).order_by(m.RoleBinding.created_at)
            if tenant_id is not None:
                stmt = stmt.where(m.RoleBinding.tenant_id == tenant_id)
            rows = await self._all(s, stmt)
            return [_binding_to_record(r) for r in rows]

    async def list_bindings_for_principal(
        self, tenant_id: str, principal: str
    ) -> list[RoleBindingRecord]:
        async with self._sm() as s:
            stmt = (
                select(m.RoleBinding)
                .where(
                    m.RoleBinding.tenant_id == tenant_id,
                    m.RoleBinding.principal == principal,
                )
                .order_by(m.RoleBinding.created_at)
            )
            rows = await self._all(s, stmt)
            return [_binding_to_record(r) for r in rows]

    # ----- packages -----------------------------------------------------

    async def upsert_package(self, record: PackageRecord) -> PackageRecord:
        async with session_scope(self._sm) as s:
            existing = await s.get(m.Package, record.name)
            if existing is not None:
                return _package_to_record(existing)
            row = m.Package(
                name=record.name,
                vendor=record.vendor,
                display_name=record.display_name,
                created_at=record.created_at,
            )
            s.add(row)
            await s.flush()
            return _package_to_record(row)

    async def get_package(self, name: str) -> PackageRecord | None:
        async with self._sm() as s:
            row = await s.get(m.Package, name)
            return _package_to_record(row) if row else None

    async def list_packages(self) -> list[PackageRecord]:
        async with self._sm() as s:
            rows = await self._all(s, select(m.Package).order_by(m.Package.name))
            return [_package_to_record(r) for r in rows]

    async def create_version(
        self, record: PackageVersionRecord
    ) -> PackageVersionRecord:
        async with session_scope(self._sm) as s:
            row = m.PackageVersion(
                id=record.id,
                package_name=record.package_name,
                version=record.version,
                lifecycle=record.lifecycle.value,
                manifest=record.manifest.model_dump(mode="json"),
                wheel_sha256=record.wheel_sha256,
                wheel_filename=record.wheel_filename,
                wheel_size=record.wheel_size,
                wheel_uri=record.wheel_uri,
                signature_bundle_uri=record.signature_bundle_uri,
                signature_verified=record.signature_verified,
                signature_verifier=record.signature_verifier,
                created_at=record.created_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                self._duplicate(
                    e, f"{record.package_name} {record.version} already exists"
                )
            return _version_to_record(row)

    async def get_version(
        self, name: str, version: str
    ) -> PackageVersionRecord | None:
        async with self._sm() as s:
            stmt = select(m.PackageVersion).where(
                m.PackageVersion.package_name == name,
                m.PackageVersion.version == version,
            )
            row = (await s.execute(stmt)).scalar_one_or_none()
            return _version_to_record(row) if row else None

    async def list_versions(self, name: str) -> list[PackageVersionRecord]:
        async with self._sm() as s:
            stmt = (
                select(m.PackageVersion)
                .where(m.PackageVersion.package_name == name)
                .order_by(m.PackageVersion.created_at)
            )
            rows = await self._all(s, stmt)
            return [_version_to_record(r) for r in rows]

    async def latest_version(self, name: str) -> PackageVersionRecord | None:
        versions = await self.list_versions(name)
        return versions[-1] if versions else None

    async def update_version_lifecycle(
        self,
        name: str,
        version: str,
        lifecycle: PackageLifecycle,
    ) -> PackageVersionRecord | None:
        async with session_scope(self._sm) as s:
            stmt = select(m.PackageVersion).where(
                m.PackageVersion.package_name == name,
                m.PackageVersion.version == version,
            )
            row = (await s.execute(stmt)).scalar_one_or_none()
            if row is None:
                return None
            row.lifecycle = lifecycle
            await s.flush()
            return _version_to_record(row)

    # ----- secrets ------------------------------------------------------

    async def create_secret_ref(self, record: SecretRefRecord) -> SecretRefRecord:
        async with session_scope(self._sm) as s:
            row = m.SecretRefRow(
                id=record.id,
                tenant_id=record.tenant_id,
                alias=record.alias,
                uri=record.uri,
                created_at=record.created_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                self._duplicate(
                    e,
                    f"alias {record.alias!r} already used by tenant "
                    f"{record.tenant_id!r}",
                )
            return _secret_to_record(row)

    async def list_secret_refs(
        self, tenant_id: str | None = None
    ) -> list[SecretRefRecord]:
        async with self._sm() as s:
            stmt = select(m.SecretRefRow).order_by(m.SecretRefRow.created_at)
            if tenant_id is not None:
                stmt = stmt.where(m.SecretRefRow.tenant_id == tenant_id)
            rows = await self._all(s, stmt)
            return [_secret_to_record(r) for r in rows]

    # ----- audit --------------------------------------------------------

    async def append_audit(self, record: AuditRecord) -> AuditRecord:
        async with session_scope(self._sm) as s:
            row = m.AuditRow(
                id=record.id,
                at=record.at,
                actor=record.actor,
                action=record.action,
                resource_type=record.resource_type,
                resource_id=record.resource_id,
                detail=dict(record.detail),
            )
            s.add(row)
            await s.flush()
            return _audit_to_record(row)

    async def list_audit(self) -> list[AuditRecord]:
        async with self._sm() as s:
            rows = await self._all(s, select(m.AuditRow).order_by(m.AuditRow.at))
            return [_audit_to_record(r) for r in rows]

    # ------------------------------------------------------------------
    # Phase B — connector instances, runs, checkpoints, PATs, flags.
    #
    # Behaviour matches ``InMemoryRepository`` exactly: same ordering,
    # same uniqueness rules, same ``DuplicateError`` / ``NotFoundError``.
    # ------------------------------------------------------------------

    # ----- connector instances -----------------------------------------

    async def create_connector_instance(
        self, record: ConnectorInstanceRecord
    ) -> ConnectorInstanceRecord:
        async with session_scope(self._sm) as s:
            row = m.ConnectorInstanceRow(
                id=record.id,
                tenant_id=record.tenant_id,
                name=record.name,
                package_name=record.package_name,
                package_version=record.package_version,
                display_name=record.display_name,
                default_capability=record.default_capability,
                config=dict(record.config),
                state=record.state,
                created_at=record.created_at,
                updated_at=record.updated_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                self._duplicate(
                    e,
                    f"connector instance {record.name!r} already exists "
                    f"for tenant {record.tenant_id!r}",
                )
            return _instance_to_record(row)

    async def get_connector_instance(
        self, instance_id: str
    ) -> ConnectorInstanceRecord | None:
        async with self._sm() as s:
            row = await s.get(m.ConnectorInstanceRow, instance_id)
            return _instance_to_record(row) if row else None

    async def list_connector_instances(
        self,
        tenant_id: str | None = None,
        package_name: str | None = None,
        state: str | None = None,
    ) -> list[ConnectorInstanceRecord]:
        async with self._sm() as s:
            stmt = select(m.ConnectorInstanceRow).order_by(
                m.ConnectorInstanceRow.created_at
            )
            if tenant_id is not None:
                stmt = stmt.where(m.ConnectorInstanceRow.tenant_id == tenant_id)
            if package_name is not None:
                stmt = stmt.where(m.ConnectorInstanceRow.package_name == package_name)
            if state is not None:
                stmt = stmt.where(m.ConnectorInstanceRow.state == state)
            rows = await self._all(s, stmt)
            return [_instance_to_record(r) for r in rows]

    async def update_connector_instance(
        self, record: ConnectorInstanceRecord
    ) -> ConnectorInstanceRecord:
        async with session_scope(self._sm) as s:
            row = await s.get(m.ConnectorInstanceRow, record.id)
            if row is None:
                raise NotFoundError(f"instance {record.id!r} not found")
            row.name = record.name
            row.package_name = record.package_name
            row.package_version = record.package_version
            row.display_name = record.display_name
            row.default_capability = record.default_capability
            row.config = dict(record.config)
            row.state = record.state
            row.updated_at = record.updated_at
            await s.flush()
            return _instance_to_record(row)

    async def delete_connector_instance(self, instance_id: str) -> bool:
        async with session_scope(self._sm) as s:
            row = await s.get(m.ConnectorInstanceRow, instance_id)
            if row is None:
                return False
            await s.delete(row)
            await s.flush()
            return True

    # ----- runs ---------------------------------------------------------

    async def create_run(self, record: RunRecord) -> RunRecord:
        async with session_scope(self._sm) as s:
            row = m.RunRow(
                id=record.id,
                tenant_id=record.tenant_id,
                instance_id=record.instance_id,
                capability=record.capability,
                status=record.status,
                external_run_id=record.external_run_id,
                pipeline_run_id=record.pipeline_run_id,
                idempotency_key=record.idempotency_key,
                attempts=record.attempts,
                input=dict(record.input),
                records=list(record.records),
                error_type=record.error_type,
                error_message=record.error_message,
                started_at=record.started_at,
                finished_at=record.finished_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                self._duplicate(e, f"run {record.id!r} already exists")
            return _run_to_record(row)

    async def get_run(self, run_id: str) -> RunRecord | None:
        async with self._sm() as s:
            row = await s.get(m.RunRow, run_id)
            return _run_to_record(row) if row else None

    async def update_run(self, record: RunRecord) -> RunRecord:
        async with session_scope(self._sm) as s:
            row = await s.get(m.RunRow, record.id)
            if row is None:
                raise NotFoundError(f"run {record.id!r} not found")
            row.status = record.status
            row.external_run_id = record.external_run_id
            row.attempts = record.attempts
            row.input = dict(record.input)
            row.records = list(record.records)
            row.error_type = record.error_type
            row.error_message = record.error_message
            row.finished_at = record.finished_at
            await s.flush()
            return _run_to_record(row)

    async def get_run_by_external_id(
        self, external_run_id: str
    ) -> RunRecord | None:
        async with self._sm() as s:
            stmt = select(m.RunRow).where(
                m.RunRow.external_run_id == external_run_id
            )
            row = (await s.execute(stmt)).scalars().first()
            return _run_to_record(row) if row else None

    async def list_runs(
        self,
        *,
        tenant_id: str | None = None,
        instance_id: str | None = None,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[RunRecord], str | None]:
        """Cursor-paginated listing, newest first (mirrors in-memory).

        Ordering + cursor semantics match ``InMemoryRepository.list_runs``:
        rows sorted by ``started_at`` descending, ``cursor`` is the id of
        the last item on the previous page, and an unknown cursor yields
        an empty terminal page.
        """
        async with self._sm() as s:
            stmt = select(m.RunRow).order_by(m.RunRow.started_at.desc())
            if tenant_id is not None:
                stmt = stmt.where(m.RunRow.tenant_id == tenant_id)
            if instance_id is not None:
                stmt = stmt.where(m.RunRow.instance_id == instance_id)
            if status is not None:
                stmt = stmt.where(m.RunRow.status == status)
            rows = await self._all(s, stmt)

        items = [_run_to_record(r) for r in rows]
        if cursor is not None:
            for idx, r in enumerate(items):
                if r.id == cursor:
                    items = items[idx + 1 :]
                    break
            else:
                return [], None

        page = items[:limit]
        next_cursor = page[-1].id if len(items) > limit else None
        return page, next_cursor

    # ----- checkpoints --------------------------------------------------

    async def upsert_checkpoint(
        self, record: CheckpointRecord
    ) -> CheckpointRecord:
        async with session_scope(self._sm) as s:
            stmt = select(m.CheckpointRow).where(
                m.CheckpointRow.instance_id == record.instance_id,
                m.CheckpointRow.capability == record.capability,
            )
            existing = (await s.execute(stmt)).scalar_one_or_none()
            if existing is not None:
                # Latest-wins: refuse to move the checkpoint backwards.
                if existing.sequence > record.sequence:
                    raise DuplicateError(
                        f"checkpoint sequence {record.sequence} is older than "
                        f"existing {existing.sequence}"
                    )
                existing.tenant_id = record.tenant_id
                existing.sequence = record.sequence
                existing.payload = dict(record.payload)
                existing.updated_at = record.updated_at
                await s.flush()
                return _checkpoint_to_record(existing)
            row = m.CheckpointRow(
                id=record.id,
                tenant_id=record.tenant_id,
                instance_id=record.instance_id,
                capability=record.capability,
                sequence=record.sequence,
                payload=dict(record.payload),
                updated_at=record.updated_at,
            )
            s.add(row)
            await s.flush()
            return _checkpoint_to_record(row)

    async def list_checkpoints(
        self,
        *,
        tenant_id: str | None = None,
        instance_id: str | None = None,
    ) -> list[CheckpointRecord]:
        async with self._sm() as s:
            stmt = select(m.CheckpointRow).order_by(
                m.CheckpointRow.updated_at.desc()
            )
            if tenant_id is not None:
                stmt = stmt.where(m.CheckpointRow.tenant_id == tenant_id)
            if instance_id is not None:
                stmt = stmt.where(m.CheckpointRow.instance_id == instance_id)
            rows = await self._all(s, stmt)
            return [_checkpoint_to_record(r) for r in rows]

    # ----- PATs ---------------------------------------------------------

    async def create_pat(self, record: PATRecord) -> PATRecord:
        async with session_scope(self._sm) as s:
            # Match in-memory: an active (non-revoked) PAT name must be
            # unique per tenant. Enforced in Python because it's a
            # partial-uniqueness rule (revoked rows don't count).
            stmt = select(m.PATRow).where(
                m.PATRow.tenant_id == record.tenant_id,
                m.PATRow.name == record.name,
                m.PATRow.revoked_at.is_(None),
            )
            if (await s.execute(stmt)).scalar_one_or_none() is not None:
                raise DuplicateError(
                    f"active PAT {record.name!r} already exists for "
                    f"tenant {record.tenant_id!r}"
                )
            row = m.PATRow(
                id=record.id,
                tenant_id=record.tenant_id,
                subject=record.subject,
                name=record.name,
                token_hash=record.token_hash,
                scopes=list(record.scopes),
                created_at=record.created_at,
                expires_at=record.expires_at,
                revoked_at=record.revoked_at,
            )
            s.add(row)
            await s.flush()
            return _pat_to_record(row)

    async def get_pat(self, pat_id: str) -> PATRecord | None:
        async with self._sm() as s:
            row = await s.get(m.PATRow, pat_id)
            return _pat_to_record(row) if row else None

    async def get_pat_by_hash(self, token_hash: str) -> PATRecord | None:
        async with self._sm() as s:
            stmt = select(m.PATRow).where(m.PATRow.token_hash == token_hash)
            row = (await s.execute(stmt)).scalar_one_or_none()
            return _pat_to_record(row) if row else None

    async def list_pats(self, tenant_id: str | None = None) -> list[PATRecord]:
        async with self._sm() as s:
            stmt = select(m.PATRow).order_by(m.PATRow.created_at)
            if tenant_id is not None:
                stmt = stmt.where(m.PATRow.tenant_id == tenant_id)
            rows = await self._all(s, stmt)
            return [_pat_to_record(r) for r in rows]

    async def revoke_pat(self, pat_id: str) -> PATRecord | None:
        async with session_scope(self._sm) as s:
            row = await s.get(m.PATRow, pat_id)
            if row is None:
                return None
            if row.revoked_at is None:
                row.revoked_at = datetime.now(UTC)
                await s.flush()
            return _pat_to_record(row)

    # ----- feature flags ------------------------------------------------

    async def upsert_feature_flag(
        self, record: FeatureFlagRecord
    ) -> FeatureFlagRecord:
        async with session_scope(self._sm) as s:
            stmt = select(m.FeatureFlagRow).where(
                m.FeatureFlagRow.tenant_id == record.tenant_id,
                m.FeatureFlagRow.key == record.key,
            )
            existing = (await s.execute(stmt)).scalar_one_or_none()
            if existing is not None:
                existing.value = record.value
                existing.description = record.description
                existing.updated_at = datetime.now(UTC)
                await s.flush()
                return _flag_to_record(existing)
            row = m.FeatureFlagRow(
                id=record.id,
                tenant_id=record.tenant_id,
                key=record.key,
                value=record.value,
                description=record.description,
                created_at=record.created_at,
                updated_at=record.updated_at,
            )
            s.add(row)
            await s.flush()
            return _flag_to_record(row)

    async def list_feature_flags(
        self, tenant_id: str | None = None
    ) -> list[FeatureFlagRecord]:
        async with self._sm() as s:
            stmt = select(m.FeatureFlagRow).order_by(
                m.FeatureFlagRow.tenant_id, m.FeatureFlagRow.key
            )
            if tenant_id is not None:
                stmt = stmt.where(m.FeatureFlagRow.tenant_id == tenant_id)
            rows = await self._all(s, stmt)
            return [_flag_to_record(r) for r in rows]

    async def delete_feature_flag(self, flag_id: str) -> bool:
        async with session_scope(self._sm) as s:
            row = await s.get(m.FeatureFlagRow, flag_id)
            if row is None:
                return False
            await s.delete(row)
            await s.flush()
            return True

    # ----- pipelines ----------------------------------------------------

    async def create_pipeline(self, record: PipelineRecord) -> PipelineRecord:
        async with session_scope(self._sm) as s:
            row = m.PipelineRow(
                id=record.id,
                tenant_id=record.tenant_id,
                name=record.name,
                display_name=record.display_name,
                trigger=dict(record.trigger),
                source=dict(record.source),
                steps=list(record.steps),
                sinks=list(record.sinks),
                state=record.state,
                next_run_at=record.next_run_at,
                pending_tick_at=record.pending_tick_at,
                created_at=record.created_at,
                updated_at=record.updated_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                self._duplicate(
                    e,
                    f"pipeline {record.name!r} already exists for tenant "
                    f"{record.tenant_id!r}",
                )
            return _pipeline_to_record(row)

    async def get_pipeline(self, pipeline_id: str) -> PipelineRecord | None:
        async with self._sm() as s:
            row = await s.get(m.PipelineRow, pipeline_id)
            return _pipeline_to_record(row) if row else None

    async def list_pipelines(
        self, tenant_id: str | None = None, state: str | None = None
    ) -> list[PipelineRecord]:
        async with self._sm() as s:
            stmt = select(m.PipelineRow).order_by(m.PipelineRow.created_at)
            if tenant_id is not None:
                stmt = stmt.where(m.PipelineRow.tenant_id == tenant_id)
            if state is not None:
                stmt = stmt.where(m.PipelineRow.state == state)
            rows = await self._all(s, stmt)
            return [_pipeline_to_record(r) for r in rows]

    async def update_pipeline(self, record: PipelineRecord) -> PipelineRecord:
        async with session_scope(self._sm) as s:
            row = await s.get(m.PipelineRow, record.id)
            if row is None:
                raise NotFoundError(f"pipeline {record.id!r} not found")
            row.name = record.name
            row.display_name = record.display_name
            row.trigger = dict(record.trigger)
            row.source = dict(record.source)
            row.steps = list(record.steps)
            row.sinks = list(record.sinks)
            row.state = record.state
            row.next_run_at = record.next_run_at
            # `pending_tick_at` is deliberately *not* written here. It is owned
            # by the claim and by `clear_pending_tick`, and a general update
            # carrying a record read moments earlier would clear a tick claimed
            # in between — losing the very scheduled run it exists to protect.
            row.updated_at = record.updated_at
            await s.flush()
            return _pipeline_to_record(row)

    async def claim_due_pipelines(
        self, *, now: datetime, limit: int = 50
    ) -> list[PipelineRecord]:
        """Atomically take ownership of every schedule pipeline that is due.

        Claiming means advancing ``next_run_at`` past *now* in the same
        breath as selecting the row, via a compare-and-set ``UPDATE`` guarded
        on the value just read. Only the caller whose update reports one
        affected row proceeds, so two control-plane replicas ticking at the
        same instant cannot both fire the same pipeline — the loser simply
        sees no work. Doing this in the store rather than the loop is the
        point: the atomicity has to come from the database.

        Rows whose schedule has become unparseable are disowned
        (``next_run_at = NULL``) rather than retried forever.

        The claim also stamps ``pending_tick_at`` with the due-time it consumed,
        in the *same* statement. Advancing ``next_run_at`` alone would erase the
        only evidence that a tick was owed, so a process dying before it wrote
        the run row would skip a scheduled execution silently. The caller clears
        the stamp once the run exists (:meth:`clear_pending_tick`); anything
        still stamped after that is a firing that was interrupted.
        """

        from control_plane_api import pipeline_schedule  # noqa: PLC0415 - cycle

        claimed: list[PipelineRecord] = []
        async with self._sm() as s:
            stmt = (
                select(m.PipelineRow)
                .where(m.PipelineRow.next_run_at.is_not(None))
                .where(m.PipelineRow.next_run_at <= now)
                .where(m.PipelineRow.state == "active")
                .order_by(m.PipelineRow.next_run_at)
                .limit(limit)
            )
            due = await self._all(s, stmt)

        for row in due:
            expr = str((row.trigger or {}).get("schedule") or "")
            try:
                upcoming = pipeline_schedule.next_after(expr, now)
            except pipeline_schedule.InvalidSchedule:
                upcoming = None  # disown: NULL stops the loop re-reading it
            consumed = row.next_run_at
            async with session_scope(self._sm) as s:
                result = await s.execute(
                    update(m.PipelineRow)
                    .where(m.PipelineRow.id == row.id)
                    .where(m.PipelineRow.next_run_at == consumed)
                    .values(next_run_at=upcoming, pending_tick_at=consumed)
                )
                if result.rowcount != 1:
                    continue  # another replica claimed this tick
            if upcoming is not None:
                # The row predates the UPDATE, so project both new values by
                # hand; the caller needs the consumed tick as the run's identity.
                claimed.append(
                    _pipeline_to_record(row).model_copy(
                        update={
                            "next_run_at": _utc_opt(upcoming),
                            "pending_tick_at": _utc_opt(consumed),
                        }
                    )
                )
        return claimed

    async def clear_pending_tick(self, pipeline_id: str) -> None:
        """Mark a claimed schedule tick as accounted for.

        A targeted ``UPDATE`` rather than a read-modify-write through
        :meth:`update_pipeline`, so clearing one tick cannot carry a stale
        ``next_run_at`` back over a claim that landed in between.
        """

        async with session_scope(self._sm) as s:
            await s.execute(
                update(m.PipelineRow)
                .where(m.PipelineRow.id == pipeline_id)
                .values(pending_tick_at=None)
            )

    async def list_pipelines_with_abandoned_tick(
        self, *, before: datetime, limit: int = 25
    ) -> list[PipelineRecord]:
        """Pipelines whose claimed tick never became a run.

        The stamp is cleared as soon as the run row exists, and on the failure
        paths too, so surviving this long means the firing was interrupted
        rather than merely slow or rejected.
        """

        async with self._sm() as s:
            stmt = (
                select(m.PipelineRow)
                .where(m.PipelineRow.pending_tick_at.is_not(None))
                .where(m.PipelineRow.pending_tick_at <= before)
                .order_by(m.PipelineRow.pending_tick_at)
                .limit(limit)
            )
            return [_pipeline_to_record(r) for r in await self._all(s, stmt)]

    async def delete_pipeline(self, pipeline_id: str) -> bool:
        async with session_scope(self._sm) as s:
            row = await s.get(m.PipelineRow, pipeline_id)
            if row is None:
                return False
            await s.delete(row)
            await s.flush()
            return True

    # ----- pipeline runs ------------------------------------------------

    async def create_pipeline_run(
        self, record: PipelineRunRecord
    ) -> PipelineRunRecord:
        async with session_scope(self._sm) as s:
            row = m.PipelineRunRow(
                id=record.id,
                pipeline_id=record.pipeline_id,
                tenant_id=record.tenant_id,
                trigger_type=record.trigger_type,
                status=record.status,
                run_ids=list(record.run_ids),
                trigger_key=record.trigger_key,
                sink_delivery=list(record.sink_delivery),
                steps_applied=list(record.steps_applied),
                dlq=list(record.dlq),
                error_type=record.error_type,
                error_message=record.error_message,
                started_at=record.started_at,
                finished_at=record.finished_at,
                reconcile_attempts=record.reconcile_attempts,
                next_reconcile_at=record.next_reconcile_at,
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError as e:
                # Also the trigger-key collision, which is a *success* for the
                # caller: it means this event or tick already produced a run.
                self._duplicate(
                    e,
                    f"pipeline run {record.id!r} already exists"
                    if record.trigger_key is None
                    else (
                        f"pipeline {record.pipeline_id!r} already has a run for "
                        f"trigger {record.trigger_key!r}"
                    ),
                )
            return _pipeline_run_to_record(row)

    async def get_pipeline_run(self, run_id: str) -> PipelineRunRecord | None:
        async with self._sm() as s:
            row = await s.get(m.PipelineRunRow, run_id)
            return _pipeline_run_to_record(row) if row else None

    async def update_pipeline_run(
        self, record: PipelineRunRecord
    ) -> PipelineRunRecord:
        async with session_scope(self._sm) as s:
            row = await s.get(m.PipelineRunRow, record.id)
            if row is None:
                raise NotFoundError(f"pipeline run {record.id!r} not found")
            row.trigger_type = record.trigger_type
            row.status = record.status
            row.run_ids = list(record.run_ids)
            row.sink_delivery = list(record.sink_delivery)
            row.steps_applied = list(record.steps_applied)
            row.dlq = list(record.dlq)
            row.error_type = record.error_type
            row.error_message = record.error_message
            row.finished_at = record.finished_at
            row.reconcile_attempts = record.reconcile_attempts
            row.next_reconcile_at = record.next_reconcile_at
            await s.flush()
            return _pipeline_run_to_record(row)

    async def claim_pipeline_runs_for_reconcile(
        self,
        *,
        status: str,
        now: datetime,
        lease_seconds: float,
        stale_before: datetime | None = None,
        limit: int = 25,
    ) -> list[PipelineRunRecord]:
        """Atomically take ownership of reconcilable runs in ``status``.

        The same compare-and-set trick as :meth:`claim_due_pipelines`, applied
        to ``next_reconcile_at``: the value read is asserted in the ``UPDATE``'s
        ``WHERE``, so of two replicas sweeping the same instant exactly one sees
        a row affected and proceeds. Claiming *is* the lease — a claimed run is
        pushed ``lease_seconds`` into the future, so a replica that dies holding
        one only delays the retry rather than parking it forever.

        ``stale_before`` restricts the claim to runs started before some
        instant, which is how the stall reconciler avoids treating a run that is
        merely young as one that is stuck.

        Returns each claimed run **including** the lease just written, not the
        pre-claim value: callers routinely ``model_copy`` a claimed record and
        write it back, and handing them a stale ``next_reconcile_at`` would make
        that ordinary act silently release the lease they are holding.
        """

        async with self._sm() as s:
            stmt = (
                select(m.PipelineRunRow)
                .where(m.PipelineRunRow.status == status)
                .where(
                    or_(
                        m.PipelineRunRow.next_reconcile_at.is_(None),
                        m.PipelineRunRow.next_reconcile_at <= now,
                    )
                )
                .order_by(m.PipelineRunRow.started_at)
                .limit(limit)
            )
            if stale_before is not None:
                stmt = stmt.where(m.PipelineRunRow.started_at <= stale_before)
            candidates = await self._all(s, stmt)

        lease_until = now + timedelta(seconds=lease_seconds)
        claimed: list[PipelineRunRecord] = []
        for row in candidates:
            previous = row.next_reconcile_at
            async with session_scope(self._sm) as s:
                guard = (
                    m.PipelineRunRow.next_reconcile_at.is_(None)
                    if previous is None
                    # NULL never equals NULL, so the two cases cannot share one
                    # predicate — an `== None` guard would match no rows and
                    # silently claim nothing.
                    else m.PipelineRunRow.next_reconcile_at == previous
                )
                result = await s.execute(
                    update(m.PipelineRunRow)
                    .where(m.PipelineRunRow.id == row.id)
                    .where(m.PipelineRunRow.status == status)
                    .where(guard)
                    .values(next_reconcile_at=lease_until)
                )
                if result.rowcount != 1:
                    continue  # another replica claimed it, or it moved on
            # `row` was loaded in the read session and predates the UPDATE, so
            # the lease has to be applied to the projection by hand.
            claimed.append(
                _pipeline_run_to_record(row).model_copy(
                    update={"next_reconcile_at": lease_until}
                )
            )
        return claimed

    async def list_pipeline_runs(
        self,
        *,
        tenant_id: str | None = None,
        pipeline_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[PipelineRunRecord]:
        async with self._sm() as s:
            stmt = select(m.PipelineRunRow).order_by(
                m.PipelineRunRow.started_at.desc()
            )
            if tenant_id is not None:
                stmt = stmt.where(m.PipelineRunRow.tenant_id == tenant_id)
            if pipeline_id is not None:
                stmt = stmt.where(m.PipelineRunRow.pipeline_id == pipeline_id)
            if status is not None:
                # The P4 approval reconciler's only query: "which runs are
                # parked?". Pushed into SQL rather than filtered in Python so
                # it stays O(parked) as run history grows.
                stmt = stmt.where(m.PipelineRunRow.status == status)
            rows = await self._all(s, stmt)
            return [_pipeline_run_to_record(r) for r in rows][:limit]
