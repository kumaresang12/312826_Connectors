"""ORM models mirroring `records.py`.

Design notes
------------

- One table per record type, columns named identically to the Pydantic
  fields on the corresponding `*Record` class. This makes the mapping
  between an ORM row and its Pydantic record a trivial dict transform
  (see `SQLAlchemyRepository._to_record`).
- `PackageVersion.manifest` is stored as a JSON blob (portable across
  SQLite/Postgres); it round-trips through `ConnectorPackage` in the
  repository so callers still get typed access.
- Timestamps are stored as timezone-aware `DateTime(timezone=True)`.
  SQLite drops the tz on write, so the repository re-attaches UTC on
  read to keep the record shape consistent.
- Uniqueness constraints match the checks that `InMemoryRepository`
  enforces in Python, so both backends raise `DuplicateError` for the
  same inputs.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base whose `metadata` is what Alembic diffs against."""


# ---------------------------------------------------------------------------
# Tenants + RBAC
# ---------------------------------------------------------------------------


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    description: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    # Portable JSON storage of a list[str]; the record layer converts to/from list.
    permissions: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RoleBinding(Base):
    __tablename__ = "role_bindings"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "principal", "role_id", name="uq_role_binding_triplet"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    principal: Mapped[str] = mapped_column(String(512), nullable=False)
    role_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("roles.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# ---------------------------------------------------------------------------
# Packages
# ---------------------------------------------------------------------------


class Package(Base):
    __tablename__ = "packages"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    vendor: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    versions: Mapped[list[PackageVersion]] = relationship(
        back_populates="package", cascade="all, delete-orphan"
    )


class PackageVersion(Base):
    __tablename__ = "package_versions"
    __table_args__ = (
        UniqueConstraint("package_name", "version", name="uq_package_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    package_name: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("packages.name", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    # Stored as the string value of the enum for portability.
    lifecycle: Mapped[str] = mapped_column(String(32), nullable=False)
    # Full ConnectorPackage manifest (JSON dump of the Pydantic model).
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    wheel_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Multipart upload metadata (nullable so JSON-only uploads still work).
    wheel_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    wheel_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wheel_uri: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    signature_bundle_uri: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    signature_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    signature_verifier: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    package: Mapped[Package] = relationship(back_populates="versions")


# ---------------------------------------------------------------------------
# Secret refs
# ---------------------------------------------------------------------------


class SecretRefRow(Base):
    __tablename__ = "secret_refs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "alias", name="uq_secret_ref_alias_per_tenant"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    alias: Mapped[str] = mapped_column(String(128), nullable=False)
    uri: Mapped[str] = mapped_column(String(1024), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


class AuditRow(Base):
    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor: Mapped[str] = mapped_column(String(512), nullable=False)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(255), nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


# ---------------------------------------------------------------------------
# Phase 15 — wave-graduation state + ring assignments
# ---------------------------------------------------------------------------


class GraduationRow(Base):
    """One graduation proposal + verdict, persisted (Phase 15).

    Wave and state are stored as their `StrEnum` string values for
    portability (SQLite has no native ENUM and PostgreSQL enums are a
    pain to migrate). The Pydantic layer converts back to the strong
    types on read.

    A composite index on ``(package, capability, state, target_wave,
    decided_at)`` covers the hot read path —
    :meth:`SQLAlchemyGraduationStore.latest_approved` — which the
    wheel gate calls on every publish.
    """

    __tablename__ = "graduation_records"
    __table_args__ = (
        # Named so Alembic can drop it cleanly on downgrade.
        {"sqlite_autoincrement": False},
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    package: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    capability: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    target_wave: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    scorecard_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    reviewer: Mapped[str | None] = mapped_column(String(512), nullable=True)
    blast_radius_review_uri: Mapped[str | None] = mapped_column(
        String(1024), nullable=True
    )
    ring: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # `reasons` is a tuple[str, ...] on the pydantic side; stored as a
    # JSON array to keep the column type portable.
    reasons: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    proposed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class RingAssignmentRow(Base):
    """One tenant's ring assignment for a `(package, capability, wave)` (Phase 15).

    The natural key `(tenant_id, package, capability, wave)` is the
    primary key so `assign()` is a natural upsert and lookups by that
    key are O(1).
    """

    __tablename__ = "ring_assignments"

    tenant_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        primary_key=True,
    )
    package: Mapped[str] = mapped_column(String(128), primary_key=True)
    capability: Mapped[str] = mapped_column(String(128), primary_key=True)
    wave: Mapped[str] = mapped_column(String(16), primary_key=True)
    ring: Mapped[str] = mapped_column(String(32), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


# ---------------------------------------------------------------------------
# Phase B — connector instances, runs, checkpoints, PATs, feature flags.
#
# These mirror the Phase B ``*Record`` types in ``records.py`` and the
# behaviour of ``InMemoryRepository``. Deliberately NO foreign keys to
# ``tenants`` / instances: the in-memory backend enforces none, SQLite
# ignores them by default while Postgres enforces them, and the runtime
# plane writes runs/checkpoints for tenants that may not (yet) have a
# control-plane row. Keeping them plain indexed strings makes the SQL
# and in-memory backends behave identically across SQLite and Postgres.
# ---------------------------------------------------------------------------


class ConnectorInstanceRow(Base):
    __tablename__ = "connector_instances"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_connector_instance_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    package_name: Mapped[str] = mapped_column(String(128), nullable=False)
    package_version: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    default_capability: Mapped[str | None] = mapped_column(String(128), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RunRow(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    instance_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    capability: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    external_run_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )
    pipeline_run_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    input: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    records: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    error_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class CheckpointRow(Base):
    __tablename__ = "checkpoints"
    __table_args__ = (
        UniqueConstraint(
            "instance_id", "capability", name="uq_checkpoint_instance_capability"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    instance_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    capability: Mapped[str] = mapped_column(String(128), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PATRow(Base):
    __tablename__ = "pats"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    subject: Mapped[str] = mapped_column(String(512), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PipelineRow(Base):
    __tablename__ = "pipelines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_pipeline_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    trigger: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    source: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    steps: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    sinks: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    # Indexed so the P3 schedule loop's "what is due?" query is a range scan.
    # NULL for non-schedule triggers, which is also how the loop excludes them.
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    # A claimed-but-not-yet-started schedule tick, held as the due-time it
    # consumed. Indexed because the recovery sweep queries it every tick; NULL
    # (the overwhelmingly common state) means nothing is owed.
    pending_tick_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PipelineRunRow(Base):
    __tablename__ = "pipeline_runs"
    __table_args__ = (
        # The durable dedupe for automatic triggers: re-handling one event, or
        # re-firing one schedule tick, collides here instead of creating a
        # second run. Enforced in the schema rather than by an in-process cache
        # because the duplicate arrives precisely when the process that would
        # have remembered it has died, and because two replicas must agree.
        # NULLs do not conflict in either backend, which leaves manual runs —
        # where asking twice means twice — unconstrained.
        #
        # A unique *index* rather than a UniqueConstraint: adding a constraint
        # to an existing table is an ALTER SQLite cannot do, so the migration
        # would need batch mode's copy-and-move. A unique index is a plain
        # CREATE on both, and in Postgres a unique constraint is one underneath.
        Index(
            "uq_pipeline_run_trigger_key",
            "pipeline_id",
            "trigger_key",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    pipeline_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    run_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # What fired this run (an event id, or a schedule due-time). See the unique
    # index above; NULL for manual runs.
    trigger_key: Mapped[str | None] = mapped_column(String(256), nullable=True)
    sink_delivery: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    # P5 governed-step audit. Nullable so the migration needs no backfill:
    # runs that predate steps genuinely have no step record, and an empty
    # list would claim they ran zero steps rather than "unknown".
    steps_applied: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True
    )
    dlq: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    error_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Stall-reconciler bookkeeping. `server_default` so the migration needs no
    # backfill; existing rows read as "never reconciled, eligible now", which is
    # exactly right for a row that predates the reconciler.
    reconcile_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0
    )
    # Indexed with `status`: the claim query is "runs in state X eligible now",
    # and without the index it degrades into a scan of all run history.
    next_reconcile_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


class FeatureFlagRow(Base):
    __tablename__ = "feature_flags"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key", name="uq_feature_flag_tenant_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    # `value` is a free-form JSON literal (bool / number / string / null).
    value: Mapped[Any] = mapped_column(JSON, nullable=True)
    description: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
