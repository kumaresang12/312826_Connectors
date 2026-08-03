"""Domain records used by the repository layer.

These are plain data holders — one per persisted resource. They are
deliberately separate from:

- `cf-core` contract models (which describe the wire shape of a
  connector manifest, not the DB row that stores it), and
- HTTP DTOs in `schemas.py` (which decorate + validate the wire shape).

Splitting keeps the persistence contract from leaking into either the
public API or the shared contract package.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from cf_core import ConnectorPackage, PackageLifecycle
from pydantic import BaseModel, ConfigDict, Field


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(UTC)


class _Record(BaseModel):
    """Base for persisted records: immutable-ish, arbitrary types allowed."""

    model_config = ConfigDict(
        extra="forbid",
        arbitrary_types_allowed=True,
    )


class TenantRecord(_Record):
    id: str
    display_name: str
    created_at: datetime = Field(default_factory=_now)


class RoleRecord(_Record):
    id: str
    description: str = ""
    permissions: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_now)


class RoleBindingRecord(_Record):
    id: str = Field(default_factory=_uuid)
    tenant_id: str
    principal: str
    role_id: str
    created_at: datetime = Field(default_factory=_now)


class PackageRecord(_Record):
    name: str
    vendor: str
    display_name: str
    created_at: datetime = Field(default_factory=_now)


class PackageVersionRecord(_Record):
    id: str = Field(default_factory=_uuid)
    package_name: str
    version: str
    lifecycle: PackageLifecycle = PackageLifecycle.DRAFT
    manifest: ConnectorPackage
    wheel_sha256: str | None = None
    # Artifact bookkeeping populated by the multipart upload path.
    wheel_filename: str | None = None
    wheel_size: int | None = None
    wheel_uri: str | None = None
    signature_bundle_uri: str | None = None
    signature_verified: bool = False
    signature_verifier: str | None = None
    created_at: datetime = Field(default_factory=_now)


class SecretRefRecord(_Record):
    id: str = Field(default_factory=_uuid)
    tenant_id: str
    alias: str
    uri: str
    created_at: datetime = Field(default_factory=_now)


class AuditRecord(_Record):
    id: str = Field(default_factory=_uuid)
    at: datetime = Field(default_factory=_now)
    actor: str
    action: str
    resource_type: str
    resource_id: str
    detail: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Phase B — connector instances, runs, checkpoints, PATs, feature flags.
#
# All rows are tenant-scoped. IDs are opaque strings so the console can
# round-trip them without knowing the underlying table.
# ---------------------------------------------------------------------------


class ConnectorInstanceRecord(_Record):
    """A configured, tenant-owned instance of a published connector package.

    ``package_name`` + ``package_version`` pin the manifest the instance
    runs against. ``config`` holds the tenant-supplied JSON that the
    runtime worker feeds to the connector's ``validate`` / ``discover``
    hooks; secret aliases (``vault://…``) travel inside ``config`` per
    the framework convention.
    """

    id: str = Field(default_factory=_uuid)
    tenant_id: str
    name: str
    package_name: str
    package_version: str
    display_name: str = ""
    default_capability: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    # Free-form lifecycle string so callers can pause / disable an
    # instance without dropping the row. Values are the console-visible
    # states from Web_page.md: ``active``, ``paused``, ``disabled``.
    state: str = "active"
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)


class RunRecord(_Record):
    """One dispatched run against a connector instance.

    Mirrors ``northbound_rest.schemas.RunView`` on the wire but owns
    persistence for the console-facing runs table. The northbound
    plane still keeps its in-memory ``RunRegistry`` for idempotency
    replays; this record is the audited history the console browses.
    """

    id: str = Field(default_factory=_uuid)
    tenant_id: str
    instance_id: str
    capability: str
    status: str = Field(
        default="pending",
        pattern=r"^(pending|running|succeeded|failed|cancelled)$",
    )
    #: The runtime-plane ``run_id`` this record was dispatched as (returned
    #: by northbound-rest on ``:execute``). The worker keys its
    #: ``cf.results.*`` messages by this id, so the results consumer uses
    #: it to correlate a completion back to this console-facing record.
    external_run_id: str | None = None
    #: Set when this run was dispatched as a pipeline's *source* run (P2).
    #: The back-link to :class:`PipelineRunRecord.run_ids`, which lets the
    #: results consumer find the pipeline run to fan out for in O(1) — the
    #: forward list alone would need a JSON-containment query, whose syntax
    #: differs between SQLite and Postgres. ``None`` for ordinary
    #: ``:execute`` runs, which have no sinks.
    pipeline_run_id: str | None = None
    idempotency_key: str = ""
    attempts: int = 1
    input: dict[str, Any] = Field(default_factory=dict)
    records: list[dict[str, Any]] = Field(default_factory=list)
    error_type: str | None = None
    error_message: str | None = None
    started_at: datetime = Field(default_factory=_now)
    finished_at: datetime | None = None


class CheckpointRecord(_Record):
    """Latest-known checkpoint for a connector instance + capability.

    Latest-wins semantics match ``cf_sdk.InMemoryCheckpointHandle`` so
    the console can replay the SDK's own invariant without a translation
    layer.
    """

    id: str = Field(default_factory=_uuid)
    tenant_id: str
    instance_id: str
    capability: str
    sequence: int = 0
    payload: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime = Field(default_factory=_now)


class PATRecord(_Record):
    """Personal access token metadata (never plaintext).

    ``token_hash`` is a SHA-256 over the plaintext token, hex-encoded.
    The plaintext value is returned exactly once at issue and never
    persisted.
    """

    id: str = Field(default_factory=_uuid)
    tenant_id: str
    subject: str
    name: str
    token_hash: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    scopes: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_now)
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


class PipelineRecord(_Record):
    """A configured, trigger-driven flow (Pipeline plane, P1).

    A pipeline is a *recipe* that references an existing connection and
    wires ``trigger → source → steps → sinks`` (see
    ``docs/connectors/pipelines.md`` §2). It holds no live connection and
    no secrets — the source is a ``ConnectorInstanceRecord`` id and every
    credential lives in Vault behind the referenced connection / sink.

    The nested shapes (``trigger``, ``source``, ``steps``, ``sinks``) are
    validated at the HTTP DTO layer (:mod:`schemas`) and stored here as
    portable JSON, mirroring how ``ConnectorInstanceRecord.config`` is a
    plain dict. ``(tenant_id, name)`` is the natural key.
    """

    id: str = Field(default_factory=_uuid)
    tenant_id: str
    name: str
    display_name: str = ""
    trigger: dict[str, Any] = Field(default_factory=dict)
    source: dict[str, Any] = Field(default_factory=dict)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    sinks: list[dict[str, Any]] = Field(default_factory=list)
    #: console-visible lifecycle: ``active`` | ``paused`` | ``disabled``.
    state: str = "active"
    #: When a ``schedule`` trigger should next fire (UTC), else ``None`` (P3).
    #:
    #: Denormalised out of ``trigger`` on purpose: it is the *only* scheduling
    #: state the firing loop needs, and keeping it a real column means "which
    #: pipelines are due?" is an indexed range scan rather than a JSON
    #: predicate — whose syntax differs between SQLite and Postgres. Its
    #: nullability doubles as the "is this schedule-driven?" filter, so the
    #: loop never has to reach into the JSON at all.
    next_run_at: datetime | None = None
    #: A schedule tick that has been *claimed* but whose run does not yet
    #: exist, held as the due-time it consumed.
    #:
    #: Claiming advances ``next_run_at``, which by itself destroys the evidence
    #: that a tick was owed: a process dying between the claim and the run
    #: insert skipped a scheduled execution silently, and no sweep over *runs*
    #: could find it because no run was ever written. Stamping the consumed
    #: due-time here, in the same transaction as the claim, is what makes that
    #: recoverable — the schedule loop clears it once the run exists, so a value
    #: outliving the grace period means firing was interrupted. It doubles as
    #: the tick's identity, which is what lets the re-fire be deduped rather
    #: than risk a second run (§4.6).
    pending_tick_at: datetime | None = None
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)


class PipelineRunRecord(_Record):
    """One execution of a pipeline (mirrors :class:`RunRecord`).

    A pipeline run fans out to (potentially several) connector ``Run``s and
    sink deliveries; ``run_ids`` links the source :class:`RunRecord`(s) it
    dispatched and ``sink_delivery`` records the per-sink outcome.

    Deliveries start ``pending``: the source run completes asynchronously,
    and its completion is what drives the fan-out (see
    :mod:`control_plane_api.pipeline_sinks`). So this record is written
    twice — once at dispatch, once when the outcomes are known.
    """

    id: str = Field(default_factory=_uuid)
    pipeline_id: str
    tenant_id: str
    trigger_type: str = "manual"
    #: ``awaiting_approval`` (P4) is a *non-terminal* state distinct from
    #: ``running``: the source run has finished and its records are in hand,
    #: but a side-effecting sink is parked pending a human grant. It needs its
    #: own name because it is the reconciler's queue — and because reporting
    #: such a run as ``failed`` would invite a retry that opens a second
    #: approval for work already awaiting a decision.
    status: str = Field(
        default="pending",
        pattern=r"^(pending|running|awaiting_approval|succeeded|failed|cancelled)$",
    )
    #: The source connector ``RunRecord`` id(s) this pipeline run dispatched.
    run_ids: list[str] = Field(default_factory=list)
    #: Per-sink outcome, e.g. ``{"sink": "cognee", "status": "pending"}``.
    sink_delivery: list[dict[str, Any]] = Field(default_factory=list)
    #: What fired this run, named after the trigger rather than the moment of
    #: firing: an event's envelope id, or a schedule's due-time. Unique per
    #: pipeline, so a second attempt at *the same* event or tick collapses into
    #: a duplicate instead of a second run — which is what makes both automatic
    #: trigger lanes safe to retry (§4.6). ``None`` for manual runs, where a
    #: human asking twice means twice.
    trigger_key: str | None = None
    #: What each governed step did (P5), e.g.
    #: ``{"type": "dlp", "records_in": 12, "records_out": 11, "refused": 1}``.
    #: Recorded because a pipeline that silently drops records is
    #: indistinguishable from a source that produced fewer — and "why is my
    #: corpus missing yesterday's incidents?" has to be answerable.
    steps_applied: list[dict[str, Any]] = Field(default_factory=list)
    #: Deliveries that exhausted retries (populated by the webhook plane, P2+).
    dlq: list[dict[str, Any]] = Field(default_factory=list)
    error_type: str | None = None
    error_message: str | None = None
    started_at: datetime = Field(default_factory=_now)
    finished_at: datetime | None = None
    #: How many times a reconciler has re-driven this run. Bounded: a run that
    #: cannot be recovered has to end up ``failed`` and visible rather than
    #: retried forever, so this is the counter the give-up threshold reads.
    #: Counts *recovery* attempts only — an inspection that finds the run
    #: healthy and leaves it alone does not consume the budget.
    reconcile_attempts: int = 0
    #: When a reconciler may next claim this run. ``None`` means "eligible now"
    #: (the state every run starts in); a future value is both a backoff and a
    #: lease, since claiming advances it atomically and only the winner
    #: proceeds. See :meth:`Repository.claim_pipeline_runs_for_reconcile`.
    next_reconcile_at: datetime | None = None


class FeatureFlagRecord(_Record):
    """Tenant-scoped feature flag.

    ``value`` is a free-form JSON literal so the same table can hold
    boolean flags (``true``/``false``), numeric rollouts (``0.25``), or
    named variants (``"canary"``). The console renders it as a table
    keyed by ``(tenant, key)``.
    """

    id: str = Field(default_factory=_uuid)
    tenant_id: str
    key: str
    value: Any = None
    description: str = ""
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)
