"""Pydantic request/response DTOs for the HTTP surface.

These are wire-format models. They are deliberately *separate* from the
domain records in `control_plane_api.records` and the shared contract
models in `cf-core`, even where they overlap — this keeps the HTTP
shape stable across future refactors of either layer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from cf_core import ConnectorPackage, PackageLifecycle
from cf_http import ProblemDetail  # re-exported for back-compat
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    computed_field,
    model_validator,
)

from control_plane_api.handles import to_handle

# ``ProblemDetail`` used to be declared here; it now lives in ``cf_http``
# so every service shares one definition. Existing imports
# ``from control_plane_api.schemas import ProblemDetail`` keep working.
__all_extra__ = ("ProblemDetail",)


def _enum_value(raw: Any) -> str | None:
    """Render an optional enum-ish manifest field as its wire string.

    Manifests round-tripped through JSON carry plain strings where a
    freshly-built ``cf_core`` object carries an enum, so both shapes reach
    the projection below.
    """
    if raw is None:
        return None
    return str(getattr(raw, "value", raw))


# ---------------------------------------------------------------------------
# Tenants
# ---------------------------------------------------------------------------


class TenantCreate(BaseModel):
    id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    display_name: str = Field(..., min_length=1, max_length=200)


class TenantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: str
    created_at: datetime


# ---------------------------------------------------------------------------
# RBAC
# ---------------------------------------------------------------------------


class RoleCreate(BaseModel):
    id: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    description: str = ""
    permissions: list[str] = Field(default_factory=list)


class RoleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    description: str
    permissions: list[str]
    created_at: datetime


class RoleBindingCreate(BaseModel):
    tenant_id: str
    principal: str = Field(..., min_length=1, max_length=500)
    role_id: str


class RoleBindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    principal: str
    role_id: str
    created_at: datetime


# ---------------------------------------------------------------------------
# Packages
# ---------------------------------------------------------------------------


class ConfigFieldOut(BaseModel):
    """One connector config field, projected from the package manifest.

    A flat, console-friendly view of ``cf_core.ConfigField`` so the
    create-connection wizard can render a per-connector reference (field
    names, which are required, and which are secrets that must be a
    ``vault://`` ref) without shipping the whole manifest to the browser.
    """

    model_config = ConfigDict(from_attributes=True)

    name: str
    type: str
    required: bool = True
    #: ``True`` when ``type == "secret"`` — the wizard renders these as a
    #: ``vault://…#<name>`` reference placeholder rather than a literal.
    secret: bool = False
    description: str = ""
    default: Any = None
    #: Which auth-broker engine mints this secret (``api_key`` KV read by
    #: default). Only meaningful when ``secret`` is true.
    auth_profile: str | None = None


class CapabilityOut(BaseModel):
    """One capability a connector exposes, projected from the manifest.

    A slim, console-friendly view of ``cf_core.Capability`` so surfaces
    like the Playground can populate a capability picker (with a human
    label + classification) without shipping the whole manifest.
    """

    model_config = ConfigDict(from_attributes=True)

    name: str
    display_name: str = ""
    description: str = ""
    #: ``request_response`` | ``batch`` | ``stream`` — how it's invoked.
    mode: str = ""
    #: R / W / Action / Event tag (``None`` ⇒ not yet classified).
    classification: str | None = None
    #: ``auto`` | ``policy`` | ``human`` | ``jit``. Surfaced so a picker can
    #: mark a capability that cannot be run directly: ``human``/``jit`` are
    #: refused by ``:execute`` and must go through a pipeline write sink.
    #: ``None`` ⇒ the manifest declares no gate.
    gate: str | None = None
    #: ``none`` | ``low`` | ``medium`` | ``high`` — how much a single run can
    #: affect, shown next to the gate so the cost of approving is visible.
    blast_radius: str | None = None


class CorpusOut(BaseModel):
    """One Enterprise Memory ingestion corpus, projected from the manifest.

    A corpus binds an ingestion dataset (``corpus``) to the connector
    batch ``capability`` that feeds it. The console lists these so an
    operator can trigger a backfill/delta for a specific corpus.
    """

    model_config = ConfigDict(from_attributes=True)

    corpus: str
    capability: str


class PackageVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    package_name: str
    version: str
    lifecycle: PackageLifecycle
    wheel_sha256: str | None
    wheel_filename: str | None = None
    wheel_size: int | None = None
    wheel_uri: str | None = None
    signature_bundle_uri: str | None = None
    signature_verified: bool = False
    signature_verifier: str | None = None
    created_at: datetime
    #: Flat projection of the manifest's config schema. Empty when the
    #: source object carries no manifest (e.g. hand-built DTOs in tests).
    config_schema: list[ConfigFieldOut] = Field(default_factory=list)
    #: The connector's capabilities, projected from the manifest so the
    #: console can list them (e.g. a capability picker). Empty when the
    #: source object carries no manifest.
    capabilities: list[CapabilityOut] = Field(default_factory=list)
    #: Enterprise Memory ingestion corpora (corpus → driving capability),
    #: projected from the manifest's ``ingestion`` block. Empty when the
    #: connector declares no ingestion (e.g. github).
    corpora: list[CorpusOut] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _project_manifest(cls, data: Any) -> Any:
        """Flatten ``manifest.config_schema.fields`` onto the DTO.

        Runs when validating from a ``PackageVersionRecord`` (which nests
        the schema under ``manifest``). We rebuild a plain dict of the
        wire fields plus ``config_schema`` so the console gets the field
        reference without the full manifest. Dict inputs (already-shaped
        DTOs) pass through untouched.
        """

        manifest = getattr(data, "manifest", None)
        if manifest is None:
            return data
        schema = getattr(manifest, "config_schema", None)
        fields = getattr(schema, "fields", ()) if schema is not None else ()
        projected = [
            {
                "name": f.name,
                "type": f.type,
                "required": f.required,
                "secret": f.type == "secret",
                "description": f.description,
                "default": f.default,
                "auth_profile": f.auth_profile,
            }
            for f in fields
        ]
        capabilities = [
            {
                "name": c.name,
                "display_name": c.display_name,
                "description": c.description,
                "mode": str(getattr(c.mode, "value", c.mode) or ""),
                "classification": (
                    str(getattr(c.classification, "value", c.classification))
                    if c.classification is not None
                    else None
                ),
                "gate": _enum_value(getattr(c, "gate", None)),
                "blast_radius": _enum_value(getattr(c, "blast_radius", None)),
            }
            for c in getattr(manifest, "capabilities", ())
        ]
        corpora = [
            {"corpus": i.corpus, "capability": i.capability}
            for i in getattr(manifest, "ingestion", ())
        ]
        return {
            "id": data.id,
            "package_name": data.package_name,
            "version": data.version,
            "lifecycle": data.lifecycle,
            "wheel_sha256": data.wheel_sha256,
            "wheel_filename": data.wheel_filename,
            "wheel_size": data.wheel_size,
            "wheel_uri": data.wheel_uri,
            "signature_bundle_uri": data.signature_bundle_uri,
            "signature_verified": data.signature_verified,
            "signature_verifier": data.signature_verifier,
            "created_at": data.created_at,
            "config_schema": projected,
            "capabilities": capabilities,
            "corpora": corpora,
        }


class PackageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    vendor: str
    display_name: str
    created_at: datetime


class PackageUpload(BaseModel):
    """JSON-only upload path (no wheel bytes; used by tests and CI dry-runs)."""

    manifest: ConnectorPackage
    wheel_sha256: str | None = Field(
        default=None,
        pattern=r"^[a-f0-9]{64}$",
        description="Sigstore-signed SHA-256 of the wheel, if uploaded separately.",
    )


class PackageUploadResult(BaseModel):
    version: PackageVersionOut
    breaking: bool
    breaking_reasons: list[str]

# ---------------------------------------------------------------------------
# Secret refs
# ---------------------------------------------------------------------------


class SecretRefCreate(BaseModel):
    tenant_id: str
    alias: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$")
    uri: str = Field(..., pattern=r"^vault://[A-Za-z0-9._\-/]+(#[A-Za-z0-9._\-]+)?$")


class SecretRefOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    alias: str
    uri: str
    created_at: datetime


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------


class PolicyEvaluateRequest(BaseModel):
    package: str = Field(..., pattern=r"^[a-z][a-z0-9_.]*$")
    input: dict[str, object] = Field(default_factory=dict)
    # Optional cf-policy routing. When `bundle` is set, the request is
    # evaluated against the tenant-scoped bundle (with global fallback);
    # otherwise the request falls through to the OPA client.
    bundle: str | None = Field(
        default=None,
        pattern=r"^[a-z0-9][a-z0-9._\-]{0,127}$",
    )
    tenant_id: str | None = Field(
        default=None,
        pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$",
    )


class PolicyEvaluateResponse(BaseModel):
    allow: bool
    reasons: list[str] = Field(default_factory=list)


class PolicyBundleUpsert(BaseModel):
    """Create/replace a policy bundle.

    `tenant_id=None` writes a global bundle usable by every tenant as a
    fallback; otherwise the bundle is tenant-scoped.
    """

    tenant_id: str | None = Field(
        default=None,
        pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$",
    )
    description: str = ""
    package: str = Field(..., pattern=r"^[a-z][a-z0-9_.]*$")
    source: str = Field(..., min_length=1)


class PolicyBundleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str | None
    description: str
    package: str
    source: str
    created_at: datetime


# ---------------------------------------------------------------------------
# Phase B — connector instances, runs, PATs, feature flags.
#
# DTOs mirror the records in ``records.py`` but keep the wire shape
# free of internal fields (e.g. ``token_hash`` is never serialised).
# ---------------------------------------------------------------------------


class ConnectorInstanceCreate(BaseModel):
    tenant_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    name: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    package_name: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{0,127}$")
    package_version: str = Field(..., min_length=1, max_length=64)
    display_name: str = ""
    default_capability: str | None = None
    config: dict[str, object] = Field(default_factory=dict)


class ConnectorInstanceUpdate(BaseModel):
    display_name: str | None = None
    default_capability: str | None = None
    config: dict[str, object] | None = None
    state: str | None = Field(default=None, pattern=r"^(active|paused|disabled)$")


class ConnectorInstanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    name: str
    package_name: str
    package_version: str
    display_name: str
    default_capability: str | None
    config: dict[str, object]
    state: str
    created_at: datetime
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def handle(self) -> str:
        """Stable, tenant-scoped Connection Handle (our PCID; see
        docs/connectors/connector_discovery.md §2). Derived from the durable instance
        id so agents can select *which* connection a tool runs against.
        """
        return to_handle(self.id)


class ConnectorActionRequest(BaseModel):
    """Body for the console's ``connectors/{id}:execute`` alias.

    ``capability`` may be omitted when the instance has a
    ``default_capability`` set; the router resolves the effective
    capability before forwarding to ``northbound-rest``.
    """

    capability: str | None = None
    input: dict[str, object] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=128)


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    instance_id: str
    capability: str
    status: str
    #: The runtime plane's own id for this run. Worth surfacing because it
    #: is the join key to everything outside the control plane: the
    #: ``cf.results.*`` message, the worker's logs, and the dedupe key of
    #: the event published to ``cf.events.{tenant}.{connector}``. Null for
    #: runs that never reached the runtime plane.
    external_run_id: str | None = None
    idempotency_key: str
    attempts: int
    error_type: str | None = None
    error_message: str | None = None
    started_at: datetime
    finished_at: datetime | None = None


class RunDetail(RunOut):
    input: dict[str, object] = Field(default_factory=dict)
    records: list[dict[str, object]] = Field(default_factory=list)


class RunCreateIn(BaseModel):
    """Record an externally-driven run (e.g. an ingestion Temporal backfill).

    Unlike the ``:execute`` path — which dispatches through the runtime plane —
    this lets a plane that owns its own orchestration (the ingestion worker on
    Temporal) surface its runs on the console's Runs page. Upsert semantics: if
    ``id`` is supplied and already exists, the mutable fields are updated (so a
    Temporal activity retry after a crash re-reports ``running`` without
    duplicating the row).
    """

    id: str | None = Field(
        default=None,
        description=(
            "Caller-chosen stable id (e.g. a deterministic hash of the "
            "Temporal workflow id) so retries upsert one row. Omit to "
            "auto-generate."
        ),
    )
    tenant_id: str = Field(..., min_length=1)
    instance_id: str = Field(..., min_length=1)
    capability: str = Field(..., min_length=1)
    status: str = Field(
        default="running",
        pattern=r"^(pending|running|succeeded|failed|cancelled)$",
    )
    idempotency_key: str = ""
    external_run_id: str | None = None
    # StrictInt so a fuzzed/typo'd boolean isn't silently coerced to 0/1 —
    # schema-violating input must be rejected (422), not accepted.
    attempts: StrictInt = 1
    input: dict[str, object] = Field(default_factory=dict)


class RunPatchIn(BaseModel):
    """Partial update to finalize (or advance) a run. All fields optional."""

    status: str | None = Field(
        default=None,
        pattern=r"^(pending|running|succeeded|failed|cancelled)$",
    )
    attempts: StrictInt | None = None
    external_run_id: str | None = None
    records: list[dict[str, object]] | None = None
    error_type: str | None = None
    error_message: str | None = None
    finished_at: datetime | None = None


class RunPage(BaseModel):
    """Cursor-paginated run listing.

    ``next_cursor`` is opaque; it is the id of the last run in the
    page (or ``None`` when the page is the last one).
    """

    items: list[RunOut]
    next_cursor: str | None = None


class CheckpointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    instance_id: str
    capability: str
    sequence: int
    payload: dict[str, object]
    updated_at: datetime


class PATCreate(BaseModel):
    tenant_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    subject: str = Field(..., min_length=1, max_length=512)
    name: str = Field(..., min_length=1, max_length=128)
    scopes: list[str] = Field(default_factory=list)
    ttl_seconds: int | None = Field(default=None, ge=60, le=60 * 60 * 24 * 365)


class PATOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    subject: str
    name: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


class PATIssued(PATOut):
    """Returned once on creation. ``plaintext`` is never persisted."""

    plaintext: str


class FeatureFlagUpsert(BaseModel):
    tenant_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    key: str = Field(..., pattern=r"^[a-z][a-z0-9_\.\-]{0,127}$")
    value: object = None
    description: str = ""


class FeatureFlagOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    key: str
    value: object
    description: str
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# System (version + doctor).
# ---------------------------------------------------------------------------


class VersionResponse(BaseModel):
    service: str
    version: str
    git_sha: str | None = None
    build_time: datetime | None = None


class DoctorCheck(BaseModel):
    name: str
    status: str = Field(..., pattern=r"^(ok|warn|fail)$")
    detail: str = ""


class DoctorReport(BaseModel):
    status: str = Field(..., pattern=r"^(ok|warn|fail)$")
    checks: list[DoctorCheck] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Waves (aggregate view over the graduation store + ring roster).
# ---------------------------------------------------------------------------


class WaveSummary(BaseModel):
    """One row per graduation record, decorated with the current ring
    fan-out size so the console can render a wave overview page
    without a second round-trip.
    """

    id: str
    package: str
    capability: str
    version: str
    target_wave: str
    state: str
    scorecard_hash: str
    reviewer: str | None
    ring: str | None
    reasons: list[str]
    proposed_at: datetime
    decided_at: datetime | None
    tenant_count: int = 0


# ---------------------------------------------------------------------------
# Pipeline plane — pipelines + pipeline runs (docs/connectors/pipelines.md).
#
# A Pipeline references an existing Connection (source) and fans out to
# sinks; nested shapes are validated here and stored as JSON on the record.
# ---------------------------------------------------------------------------


class PipelineTrigger(BaseModel):
    """What fires a pipeline run (pipelines.md §3.1).

    In P1 only ``manual`` (``:run``) actually executes; ``schedule`` /
    ``event`` are accepted and persisted so a pipeline's intended trigger is
    captured, and wired to run in P3.
    """

    type: str = Field(default="manual", pattern=r"^(manual|schedule|event)$")
    #: cron / interval expression for ``schedule`` triggers.
    schedule: str | None = None
    #: ``{connector, capability}`` matcher for ``event`` triggers.
    event: dict[str, Any] | None = None


class PipelineSource(BaseModel):
    """Where records come from: a connection + capability run (§3.2)."""

    connection_id: str = Field(..., min_length=1)
    capability: str | None = None
    input: dict[str, Any] = Field(default_factory=dict)


class PipelineStep(BaseModel):
    """A governed transform step (§3.3), e.g. ``{"type": "dlp", ...}``.

    Free-form beyond ``type`` so the (P5) step registry can add options
    without a schema migration.
    """

    model_config = ConfigDict(extra="allow")

    type: str = Field(..., min_length=1)


class PipelineSink(BaseModel):
    """Where output goes (§3.4).

    ``sink_type`` must be a registered sink id (``GET /v1/sinks/types``) or
    the special ``connection.write``. ``config`` carries the sink's non-secret
    settings (e.g. ``{"corpus": "acme/itsm"}``) built from the type's
    ``config_schema``; for ``connection.write`` it carries
    ``{connection_id, capability, map}``.
    """

    sink_type: str = Field(..., min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)


class PipelineCreate(BaseModel):
    tenant_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    name: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    display_name: str = ""
    trigger: PipelineTrigger = Field(default_factory=PipelineTrigger)
    source: PipelineSource
    steps: list[PipelineStep] = Field(default_factory=list)
    sinks: list[PipelineSink] = Field(..., min_length=1)


class PipelineUpdate(BaseModel):
    display_name: str | None = None
    trigger: PipelineTrigger | None = None
    source: PipelineSource | None = None
    steps: list[PipelineStep] | None = None
    sinks: list[PipelineSink] | None = None
    state: str | None = Field(default=None, pattern=r"^(active|paused|disabled)$")


class PipelineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    name: str
    display_name: str
    trigger: dict[str, Any]
    source: dict[str, Any]
    steps: list[dict[str, Any]]
    sinks: list[dict[str, Any]]
    state: str
    #: Next firing time for a ``schedule`` trigger, ``null`` otherwise (P3).
    #: Exposed because "when does this run next?" is the first question asked
    #: of a scheduled pipeline, and it is not derivable from the trigger
    #: expression alone once a run has consumed a slot.
    next_run_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PipelineRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    pipeline_id: str
    tenant_id: str
    trigger_type: str
    status: str
    run_ids: list[str]
    sink_delivery: list[dict[str, Any]]
    #: What each governed step did (P5). Empty for a pipeline with no steps,
    #: and for runs that predate them.
    steps_applied: list[dict[str, Any]] = Field(default_factory=list)
    dlq: list[dict[str, Any]]
    error_type: str | None = None
    error_message: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
