/**
 * Zod schemas mirroring the control-plane API response shapes.
 *
 * Every schema in this file corresponds to a pydantic model on the
 * server so we can validate responses at the fetch boundary. When the
 * server model changes, update the schema here in the same PR; the
 * type-checker + tests will catch anything that drifts.
 *
 * Source of truth for each schema is called out in a `// mirrors ...`
 * comment above the definition. Keep them byte-accurate. Anything not
 * needed by the 9 MVP pages lives further down under "Post-MVP" so we
 * ship a small MVP surface without deleting future work.
 */

import { z } from "zod";

// ---------------------------------------------------------------------------
// Reusable primitives.
// ---------------------------------------------------------------------------

/**
 * Cursor-paginated envelope used by list endpoints. `next_cursor` is
 * `null` on the last page. Mirrors `RunPage` on the server — every
 * list endpoint we care about follows the same shape.
 */
export function pageSchema<T extends z.ZodTypeAny>(item: T) {
  return z.object({
    items: z.array(item),
    next_cursor: z.string().nullish(),
  });
}

/** ISO-8601 timestamp string — datetime on the wire is always a string. */
const isoDateTime = z.string();

// ---------------------------------------------------------------------------
// Tenants — GET /v1/tenants  (mirrors TenantOut)
// ---------------------------------------------------------------------------

export const TenantSchema = z.object({
  id: z.string(),
  display_name: z.string(),
  created_at: isoDateTime,
});
export type Tenant = z.infer<typeof TenantSchema>;

// ---------------------------------------------------------------------------
// Connector packages ("connector types" in the console UI).
// GET /v1/packages                → list[PackageOut]
// GET /v1/packages/{name}/versions → list[PackageVersionOut]
// ---------------------------------------------------------------------------

// mirrors control_plane_api.schemas.PackageOut
export const ConnectorPackageSchema = z.object({
  name: z.string(),
  vendor: z.string(),
  display_name: z.string(),
  created_at: isoDateTime,
});
export type ConnectorPackage = z.infer<typeof ConnectorPackageSchema>;

// mirrors control_plane_api.schemas.ConfigFieldOut — one connector config
// field, projected from the package manifest so the create-connection
// wizard can render a per-connector reference.
export const ConfigFieldSchema = z.object({
  name: z.string(),
  type: z.string(), // string|integer|number|boolean|secret|object|array
  required: z.boolean().default(true),
  secret: z.boolean().default(false),
  description: z.string().default(""),
  default: z.unknown().nullish(),
  auth_profile: z.string().nullish(),
});
export type ConfigField = z.infer<typeof ConfigFieldSchema>;

// mirrors control_plane_api.schemas.CapabilityOut — one capability a
// connector exposes, projected from the manifest so the console can list
// them (e.g. the Playground's capability picker).
export const CapabilitySchema = z.object({
  name: z.string(),
  display_name: z.string().default(""),
  description: z.string().default(""),
  mode: z.string().default(""),
  classification: z.string().nullish(),
});
export type Capability = z.infer<typeof CapabilitySchema>;

// mirrors control_plane_api.schemas.CorpusOut — one Enterprise Memory
// ingestion corpus (corpus → driving batch capability), projected from the
// manifest's ingestion block so the Playground can offer a corpus picker.
export const CorpusSchema = z.object({
  corpus: z.string(),
  capability: z.string(),
});
export type Corpus = z.infer<typeof CorpusSchema>;

// mirrors control_plane_api.schemas.PackageVersionOut
export const ConnectorVersionSchema = z.object({
  id: z.string(),
  package_name: z.string(),
  version: z.string(),
  lifecycle: z.string(), // PackageLifecycle enum (draft|published|deprecated|...)
  wheel_sha256: z.string().nullish(),
  wheel_filename: z.string().nullish(),
  wheel_size: z.number().int().nullish(),
  wheel_uri: z.string().nullish(),
  signature_bundle_uri: z.string().nullish(),
  signature_verified: z.boolean().default(false),
  signature_verifier: z.string().nullish(),
  created_at: isoDateTime,
  // Flat projection of the manifest's config schema (older servers omit
  // it → default to empty so the wizard falls back to a generic hint).
  config_schema: z.array(ConfigFieldSchema).default([]),
  // Capabilities projected from the manifest (older servers omit it →
  // default to empty so callers fall back to the default_capability).
  capabilities: z.array(CapabilitySchema).default([]),
  // Ingestion corpora projected from the manifest (empty when the connector
  // declares no ingestion block, e.g. github).
  corpora: z.array(CorpusSchema).default([]),
});
export type ConnectorVersion = z.infer<typeof ConnectorVersionSchema>;

// mirrors control_plane_api.routers.ingestion.IngestTriggerOut — the 202
// response from POST /v1/ingestion/trigger.
export const IngestTriggerResultSchema = z.object({
  workflow_id: z.string(),
  run_id: z.string(),
  corpus: z.string(),
  mode: z.string(),
});
export type IngestTriggerResult = z.infer<typeof IngestTriggerResultSchema>;

// ---------------------------------------------------------------------------
// Connector instances ("connections" in the console UI).
// POST /v1/connectors                       → ConnectorInstanceOut (201)
// GET  /v1/connectors                       → list[ConnectorInstanceOut]
// GET  /v1/connectors/{id}                  → ConnectorInstanceOut
// POST /v1/connectors/{id}:execute          → { run_id, status, ... }
// ---------------------------------------------------------------------------

// mirrors control_plane_api.schemas.ConnectorInstanceOut
export const ConnectorInstanceSchema = z.object({
  id: z.string(),
  tenant_id: z.string(),
  name: z.string(),
  package_name: z.string(),
  package_version: z.string(),
  display_name: z.string(),
  default_capability: z.string().nullish(),
  config: z.record(z.unknown()),
  state: z.string(), // active | paused | disabled
  created_at: isoDateTime,
  updated_at: isoDateTime,
  // Connection Handle (our "PCID"; docs/connectors/connector_discovery.md §2). A
  // stable, opaque, tenant-scoped pointer to this connection instance
  // that agents pass to an MCP tool to pick *which* account/bucket to
  // run against. Nullish so an older API without the field still parses.
  handle: z.string().nullish(),
});
export type ConnectorInstance = z.infer<typeof ConnectorInstanceSchema>;

/** Response body from `POST /v1/connectors/{id}:execute`. */
export const ExecuteResultSchema = z.object({
  run_id: z.string(),
  status: z.string(),
  // The alias route also echoes back the resolved capability and any
  // idempotency key it minted. Keep them optional so a slimmer server
  // response is still valid.
  capability: z.string().optional(),
  idempotency_key: z.string().optional(),
});
export type ExecuteResult = z.infer<typeof ExecuteResultSchema>;

// ---------------------------------------------------------------------------
// Runs.
// GET /v1/runs               → RunPage
// GET /v1/runs/{id}          → RunDetail
// GET /v1/runs/{id}/events   → text/event-stream  (not JSON, no schema)
// ---------------------------------------------------------------------------

// mirrors control_plane_api.schemas.RunOut
export const RunSchema = z.object({
  id: z.string(),
  tenant_id: z.string(),
  instance_id: z.string(),
  capability: z.string(),
  status: z.string(), // pending|running|succeeded|failed|cancelled
  // The runtime plane's id for this run. Null when the run never reached
  // it. Nullish rather than required so an older server still validates.
  external_run_id: z.string().nullish(),
  idempotency_key: z.string(),
  attempts: z.number().int(),
  error_type: z.string().nullish(),
  error_message: z.string().nullish(),
  started_at: isoDateTime,
  finished_at: isoDateTime.nullish(),
});
export type Run = z.infer<typeof RunSchema>;

// mirrors control_plane_api.schemas.RunDetail
export const RunDetailSchema = RunSchema.extend({
  input: z.record(z.unknown()).default({}),
  records: z.array(z.record(z.unknown())).default([]),
});
export type RunDetail = z.infer<typeof RunDetailSchema>;

export const RunPageSchema = pageSchema(RunSchema);
export type RunPage = z.infer<typeof RunPageSchema>;

/**
 * A single SSE event from `GET /v1/runs/{id}/events`. Runs' event
 * stream carries step-level progress; the console renders them as a
 * timeline on the run-detail page. Shape is intentionally loose:
 * the server emits multiple event types and we prefer to render
 * unknowns as "raw" than to reject them.
 */
export const RunStepSchema = z
  .object({
    type: z.string(),
    at: isoDateTime.optional(),
    step: z.string().optional(),
    status: z.string().optional(),
    detail: z.string().optional(),
  })
  .passthrough();
export type RunStep = z.infer<typeof RunStepSchema>;

// ---------------------------------------------------------------------------
// DLQ — Phase 5.5 service (services/dlq-replay).
// GET  /v1/dlq                → list[DLQEntry]           (or a page envelope)
// POST /v1/dlq/{id}/replay    → ReplayOutcome
// ---------------------------------------------------------------------------

// mirrors dlq_replay.models.DLQEntry
export const DLQEntrySchema = z.object({
  id: z.string(),
  tenant: z.string(),
  connector: z.string(),
  capability: z.string(),
  // request + result are opaque envelopes; the console only renders a
  // summary and a copy-to-clipboard blob.
  request: z.record(z.unknown()),
  result: z.record(z.unknown()),
  received_at: isoDateTime,
  status: z.enum(["pending", "replayed", "discarded"]),
  replayed_at: isoDateTime.nullish(),
  replay_run_id: z.string().nullish(),
  replay_count: z.number().int().default(0),
  discarded_at: isoDateTime.nullish(),
  discard_reason: z.string().nullish(),
  dlp_action: z.string().nullish(),
  dlp_data_classes: z.array(z.string()).default([]),
});
export type DLQEntry = z.infer<typeof DLQEntrySchema>;

// mirrors dlq_replay.models.ReplayOutcome
export const ReplayOutcomeSchema = z.object({
  id: z.string(),
  replay_run_id: z.string(),
  replay_count: z.number().int(),
  replayed_at: isoDateTime,
});
export type ReplayOutcome = z.infer<typeof ReplayOutcomeSchema>;

// ---------------------------------------------------------------------------
// Approvals — services/approvals (interim, audit-backed until Phase 5.5).
// GET  /v1/approvals                          → list[ApprovalView]
// POST /v1/approvals/{id}/decision            → DecisionView
// ---------------------------------------------------------------------------

/**
 * The display states in `approvals.models.ApprovalState`.
 *
 * Distinct from the request's *lifecycle* `status` below, and the reason this
 * page once offered Approve on a settled request: `status` only distinguishes
 * pending from `"decided"`, and the verdict that separates a grant from a deny
 * lives in another table. `state` is the server's flattened join of the two,
 * and `pending` is its only actionable value.
 */
export const APPROVAL_STATES = [
  "pending",
  "granted",
  "denied",
  "timed_out",
  "channel_failed",
  // Settled but the decision row is missing. Should not occur; kept in the
  // union so it renders as terminal rather than falling back to actionable.
  "decided",
] as const;
export type ApprovalState = (typeof APPROVAL_STATES)[number];

// mirrors approvals.models.ApprovalView
export const ApprovalSchema = z.object({
  request_id: z.string(),
  tenant: z.string(),
  run_id: z.string(),
  connector: z.string(),
  capability: z.string(),
  gate: z.enum(["human", "jit"]),
  requester_subject: z.string(),
  sod_tags_evaluated: z.array(z.string()).default([]),
  payload_digest: z.string(),
  created_at: isoDateTime,
  expires_at: isoDateTime,
  // Lifecycle: pending | decided | channel_failed. Governs whether the
  // decision endpoint will accept a verdict; not what to render.
  status: z.string(),
  // What happened, for rendering. Nullish so an approvals service predating
  // this field still parses; readers fall back with `approvalState()`.
  state: z.enum(APPROVAL_STATES).nullish(),
  outcome: z.string().nullish(),
  approver_subject: z.string().nullish(),
  decided_at: isoDateTime.nullish(),
  decision_reason: z.string().nullish(),
  context: z.record(z.unknown()).default({}),
});
export type Approval = z.infer<typeof ApprovalSchema>;

/**
 * The state to render for an approval.
 *
 * Prefers the server's `state`; derives one from the lifecycle `status` when
 * talking to an approvals service that predates it. Anything unrecognised
 * resolves to `decided` — terminal — never to `pending`: reading an unfamiliar
 * value as actionable is precisely what made the console offer Approve on a
 * settled request and then report "Approval is already decided".
 */
export function approvalState(a: Approval): ApprovalState {
  if (a.state) return a.state;
  if (a.status === "pending") return "pending";
  if (a.status === "channel_failed") return "channel_failed";
  return "decided";
}

/** Whether a verdict can still be recorded. */
export function isApprovalActionable(a: Approval): boolean {
  return approvalState(a) === "pending";
}

// mirrors approvals.schemas.DecisionView
export const ApprovalDecisionSchema = z.object({
  request_id: z.string(),
  outcome: z.string(), // granted | denied | timed_out
  approver_subject: z.string().nullish(),
  decided_at: isoDateTime,
  reason: z.string().nullish(),
});
export type ApprovalDecision = z.infer<typeof ApprovalDecisionSchema>;

// ---------------------------------------------------------------------------
// Alerts — GET /v1/alerts, /v1/alerts/active, /v1/alerts/{fingerprint}
// (mirrors ``AlertOut`` in services/control-plane-api ..routers/alerts.py).
//
// The wire shape is Alertmanager-derived: ``fingerprint`` is the stable
// row id, ``labels`` + ``annotations`` are forwarded verbatim, and
// ``severity`` is lifted out of ``labels`` by the server for the
// console's badge. Timestamps are ISO-8601 strings; ``ends_at`` is
// present but null while the alert is firing.
// ---------------------------------------------------------------------------

export const AlertStatusSchema = z
  .object({
    state: z.string().default("active"),
    silenced_by: z.array(z.string()).default([]),
    inhibited_by: z.array(z.string()).default([]),
  })
  .passthrough();
export type AlertStatus = z.infer<typeof AlertStatusSchema>;

export const AlertSchema = z
  .object({
    fingerprint: z.string(),
    labels: z.record(z.string(), z.string()).default({}),
    annotations: z.record(z.string(), z.string()).default({}),
    starts_at: z.string(),
    ends_at: z.string().nullish(),
    generator_url: z.string().nullish(),
    status: AlertStatusSchema.optional(),
    severity: z.string().nullish(),
  })
  .passthrough();
export type Alert = z.infer<typeof AlertSchema>;

// ---------------------------------------------------------------------------
// System — GET /v1/system/version  (mirrors VersionResponse).
// Small but useful for the dashboard "connected to X" chip.
// ---------------------------------------------------------------------------

export const VersionSchema = z.object({
  service: z.string(),
  version: z.string(),
  git_sha: z.string().nullish(),
  build_time: isoDateTime.nullish(),
});
export type Version = z.infer<typeof VersionSchema>;

// ---------------------------------------------------------------------------
// Batch C2 additions — instance lifecycle detail surfaces.
//
// These mirror the corresponding pydantic models in
// services/control-plane-api/src/control_plane_api/schemas.py and
// services/control-plane-api/src/control_plane_api/routers/audit.py.
// Every field the router can emit is represented; anything the console
// does not render today is left `nullish` so a future server-side
// addition can't break parsing.
// ---------------------------------------------------------------------------

// mirrors control_plane_api.schemas.CheckpointOut
// GET /v1/connectors/{id}/checkpoints → list[CheckpointOut]
export const CheckpointSchema = z.object({
  id: z.string(),
  tenant_id: z.string(),
  instance_id: z.string(),
  capability: z.string(),
  sequence: z.number().int(),
  payload: z.record(z.unknown()),
  updated_at: isoDateTime,
});
export type Checkpoint = z.infer<typeof CheckpointSchema>;

// PATCH /v1/connectors/{id} — request body only (no response schema
// needed; the router returns ConnectorInstanceOut, which we already
// model above).
export const ConnectorInstanceUpdateSchema = z
  .object({
    display_name: z.string().min(1).nullish(),
    default_capability: z.string().min(1).nullish(),
    config: z.record(z.unknown()).nullish(),
    state: z.enum(["active", "paused", "disabled"]).nullish(),
  })
  .strict();
export type ConnectorInstanceUpdate = z.infer<
  typeof ConnectorInstanceUpdateSchema
>;

/**
 * Response envelope from any of the runtime-forwarded lifecycle
 * endpoints (`:validate`, `:discover`, `:plan`, `:health`,
 * `:teardown`). The runtime plane response shape is connector-
 * specific, so we accept an opaque record and let the UI render it.
 */
export const RuntimePassthroughSchema = z.record(z.unknown());
export type RuntimePassthrough = z.infer<typeof RuntimePassthroughSchema>;

// mirrors control_plane_api.schemas.SecretRefOut
// GET  /v1/secrets/refs                → list[SecretRefOut]
// POST /v1/secrets/refs                → SecretRefOut
export const SecretRefSchema = z.object({
  id: z.string(),
  tenant_id: z.string(),
  alias: z.string(),
  uri: z.string(),
  created_at: isoDateTime,
});
export type SecretRef = z.infer<typeof SecretRefSchema>;

// mirrors control_plane_api.schemas.SecretRefCreate
export const SecretRefCreateSchema = z.object({
  tenant_id: z.string(),
  alias: z.string().regex(/^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$/, "invalid alias"),
  uri: z
    .string()
    .regex(
      /^vault:\/\/[A-Za-z0-9._\-/]+(#[A-Za-z0-9._\-]+)?$/,
      "must be a vault:// URI",
    ),
});
export type SecretRefCreate = z.infer<typeof SecretRefCreateSchema>;

// mirrors control_plane_api.routers.secret_material.SecretMaterialOut
// POST /v1/secrets/material → the vault:// refs for credentials the
// control plane just wrote to Vault on the user's behalf. Deliberately
// carries no secret values — only where they now live.
export const SecretMaterialSchema = z.object({
  path: z.string(),
  mount: z.string(),
  version: z.number().int().default(0),
  refs: z.record(z.string()),
});
export type SecretMaterial = z.infer<typeof SecretMaterialSchema>;

// mirrors control_plane_api.routers.audit.AuditRecordOut
export const AuditRecordSchema = z.object({
  id: z.string(),
  at: isoDateTime,
  actor: z.string(),
  action: z.string(),
  resource_type: z.string(),
  resource_id: z.string(),
  tenant_id: z.string().nullish(),
  detail: z.record(z.unknown()).default({}),
});
export type AuditRecord = z.infer<typeof AuditRecordSchema>;

// mirrors control_plane_api.routers.audit.AuditListResponse
export const AuditPageSchema = z.object({
  items: z.array(AuditRecordSchema),
  next_cursor: z.string().nullish(),
});
export type AuditPage = z.infer<typeof AuditPageSchema>;

// mirrors control_plane_api.schemas.DoctorCheck
export const DoctorCheckSchema = z.object({
  name: z.string(),
  status: z.enum(["ok", "warn", "fail"]),
  detail: z.string().default(""),
});
export type DoctorCheck = z.infer<typeof DoctorCheckSchema>;

// mirrors control_plane_api.schemas.DoctorReport
// GET /v1/system/doctor
export const DoctorReportSchema = z.object({
  status: z.enum(["ok", "warn", "fail"]),
  checks: z.array(DoctorCheckSchema).default([]),
});
export type DoctorReport = z.infer<typeof DoctorReportSchema>;

// ---------------------------------------------------------------------------
// Batch C4 — governance + admin surfaces.
//
// Mirrors the pydantic models in:
//   services/control-plane-api/src/control_plane_api/schemas.py
//   services/control-plane-api/src/control_plane_api/routers/settings.py
//   services/control-plane-api/src/control_plane_api/routers/graduation.py
// Every field the router can emit is represented; anything the console
// does not render today is left `nullish` so a future server-side
// addition can't break parsing (same rule as Batch C2).
// ---------------------------------------------------------------------------

// mirrors control_plane_api.schemas.TenantCreate
// POST /v1/tenants
export const TenantCreateSchema = z.object({
  id: z
    .string()
    .regex(
      /^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$/,
      "must be a lower-case slug (a-z, 0-9, dash), 2\u201364 chars",
    ),
  display_name: z.string().min(1).max(200),
});
export type TenantCreate = z.infer<typeof TenantCreateSchema>;

// mirrors control_plane_api.routers.settings.SettingOut
// GET /v1/settings, GET /v1/settings/{scope}/{key}, PUT /v1/settings/{scope}/{key}
export const SettingSchema = z.object({
  scope: z.string(), // smtp|oidc|vault|nats|ui|other (server-validated)
  key: z.string(),
  // `value` is intentionally `unknown` on the wire (JSON of any shape).
  // Sensitive keys are masked to `"***"` by the server; we don't try
  // to detect that here \u2014 the string reads back verbatim.
  value: z.unknown().nullish(),
  description: z.string().default(""),
  updated_at: isoDateTime,
});
export type Setting = z.infer<typeof SettingSchema>;

// mirrors control_plane_api.routers.settings.SettingUpsert
// PUT /v1/settings/{scope}/{key} \u2014 body only
export const SettingUpsertSchema = z.object({
  value: z.unknown().nullish(),
  description: z.string().default(""),
});
export type SettingUpsert = z.infer<typeof SettingUpsertSchema>;

// mirrors control_plane_api.routers.packages.LifecycleTransitionIn
// POST /v1/packages/{name}/versions/{version}/lifecycle \u2014 body only
export const LifecycleTargetSchema = z.enum([
  "DRAFT",
  "VERIFIED",
  "PUBLISHED",
  "DEPRECATED",
  "RETIRED",
]);
export type LifecycleTarget = z.infer<typeof LifecycleTargetSchema>;

export const LifecycleTransitionInSchema = z.object({
  target: LifecycleTargetSchema,
});
export type LifecycleTransitionIn = z.infer<typeof LifecycleTransitionInSchema>;

// mirrors control_plane_api.routers.packages.LifecycleTransitionOut
export const LifecycleTransitionOutSchema = z.object({
  package_name: z.string(),
  version: z.string(),
  previous: LifecycleTargetSchema,
  current: LifecycleTargetSchema,
});
export type LifecycleTransitionOut = z.infer<
  typeof LifecycleTransitionOutSchema
>;

// mirrors control_plane_api.schemas.WaveSummary
// GET /v1/waves, GET /v1/waves/{id}
export const WaveSummarySchema = z.object({
  id: z.string(),
  package: z.string(),
  capability: z.string(),
  version: z.string(),
  target_wave: z.string(), // W0..W4
  state: z.string(), // GraduationState enum (PROPOSED|APPROVED|REJECTED|ROLLED_BACK)
  scorecard_hash: z.string(),
  reviewer: z.string().nullish(),
  ring: z.string().nullish(),
  reasons: z.array(z.string()).default([]),
  proposed_at: isoDateTime,
  decided_at: isoDateTime.nullish(),
  tenant_count: z.number().int().default(0),
});
export type WaveSummary = z.infer<typeof WaveSummarySchema>;

// mirrors control_plane_api.routers.graduation.GraduationRecordOut
// GET /v1/graduation/latest/{package}/{capability}
// GET /v1/graduation/by-package/{package}
// POST /v1/graduation/{id}/apply|reject|rollback
export const GraduationRecordSchema = z.object({
  id: z.string(),
  package: z.string(),
  capability: z.string(),
  version: z.string(),
  target_wave: z.string(),
  state: z.string(),
  scorecard_hash: z.string(),
  reviewer: z.string().nullish(),
  blast_radius_review_uri: z.string().nullish(),
  ring: z.string().nullish(),
  reasons: z.array(z.string()).default([]),
  // The graduation router serialises timestamps with `.isoformat()` \u2014
  // still ISO-8601 strings on the wire, same as everything else.
  proposed_at: isoDateTime,
  decided_at: isoDateTime.nullish(),
});
export type GraduationRecord = z.infer<typeof GraduationRecordSchema>;

// mirrors control_plane_api.routers.graduation.GraduationDecisionRequest
// POST /v1/graduation/{id}/apply|reject|rollback \u2014 body only
export const GraduationDecisionRequestSchema = z.object({
  reasons: z.array(z.string()).default([]),
});
export type GraduationDecisionRequest = z.infer<
  typeof GraduationDecisionRequestSchema
>;

// mirrors control_plane_api.schemas.PATOut
// GET /v1/pats, GET /v1/pats/{id}, POST /v1/pats/{id}:revoke
export const PATSchema = z.object({
  id: z.string(),
  tenant_id: z.string(),
  subject: z.string(),
  name: z.string(),
  scopes: z.array(z.string()).default([]),
  created_at: isoDateTime,
  expires_at: isoDateTime.nullish(),
  revoked_at: isoDateTime.nullish(),
});
export type PAT = z.infer<typeof PATSchema>;

// mirrors control_plane_api.schemas.PATIssued
// POST /v1/pats \u2014 response only (plaintext returned exactly once)
export const PATIssuedSchema = PATSchema.extend({
  plaintext: z.string(),
});
export type PATIssued = z.infer<typeof PATIssuedSchema>;

// mirrors control_plane_api.schemas.PATCreate
export const PATCreateSchema = z.object({
  tenant_id: z
    .string()
    .regex(
      /^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$/,
      "must be a lower-case tenant slug",
    ),
  subject: z.string().min(1).max(512),
  name: z.string().min(1).max(128),
  scopes: z.array(z.string()).default([]),
  ttl_seconds: z
    .number()
    .int()
    .min(60)
    .max(60 * 60 * 24 * 365)
    .nullish(),
});
export type PATCreate = z.infer<typeof PATCreateSchema>;

// ---------------------------------------------------------------------------
// Batch C5 — policy bundles (OPA/Rego-subset) + evaluate.
// Wired by admin.policies.tsx (row 11.7 in docs/web-console/UI.md).
//
// The control plane's `/v1/policies/*` router is documented at
// services/control-plane-api/src/control_plane_api/routers/policies.py.
// A bundle is scoped either to one tenant (tenant_id set) or globally
// (tenant_id null); the engine's resolver falls back from tenant to
// global on evaluate.
// ---------------------------------------------------------------------------

// mirrors control_plane_api.schemas.PolicyBundleOut
// GET /v1/policies/bundles, GET /v1/policies/bundles/{name}
export const PolicyBundleSchema = z.object({
  id: z.string(),
  tenant_id: z.string().nullish(),
  description: z.string().default(""),
  package: z.string(),
  source: z.string(),
  created_at: isoDateTime,
});
export type PolicyBundle = z.infer<typeof PolicyBundleSchema>;

// mirrors control_plane_api.schemas.PolicyBundleUpsert
// PUT /v1/policies/bundles/{name} — request body only.
export const PolicyBundleUpsertSchema = z.object({
  tenant_id: z
    .string()
    .regex(
      /^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$/,
      "must be a lower-case tenant slug",
    )
    .nullish(),
  description: z.string().default(""),
  package: z
    .string()
    .regex(/^[a-z][a-z0-9_.]*$/, "must start lower-case; a-z 0-9 _ . only"),
  source: z.string().min(1, "Rego source must not be empty"),
});
export type PolicyBundleUpsert = z.infer<typeof PolicyBundleUpsertSchema>;

// mirrors control_plane_api.schemas.PolicyEvaluateRequest
// POST /v1/policies/evaluate — request body.
// `bundle` is optional: when set the request routes to the tenant-scoped
// cf-policy engine (with global fallback); when unset it falls back to
// the legacy OPA client. See the router's docstring for the two paths.
export const PolicyEvaluateRequestSchema = z.object({
  package: z
    .string()
    .regex(/^[a-z][a-z0-9_.]*$/, "must start lower-case; a-z 0-9 _ . only"),
  input: z.record(z.string(), z.unknown()).default({}),
  bundle: z
    .string()
    .regex(/^[a-z0-9][a-z0-9._\-]{0,127}$/)
    .nullish(),
  tenant_id: z
    .string()
    .regex(/^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$/)
    .nullish(),
});
export type PolicyEvaluateRequest = z.infer<typeof PolicyEvaluateRequestSchema>;

// mirrors control_plane_api.schemas.PolicyEvaluateResponse
// POST /v1/policies/evaluate — response.
export const PolicyEvaluateResponseSchema = z.object({
  allow: z.boolean(),
  reasons: z.array(z.string()).default([]),
});
export type PolicyEvaluateResponse = z.infer<
  typeof PolicyEvaluateResponseSchema
>;

// ---------------------------------------------------------------------------
// Batch C5 — tenant quotas (row 11.2 admin.quotas.tsx).
// Wired by admin.quotas.tsx.
//
// The token-bucket parameters (capacity, refill_rate) are stored in a
// per-tenant registry the scheduler consults before enforcing back-
// pressure — see services/scheduler/src/scheduler/redis_buckets.py and
// services/control-plane-api/src/control_plane_api/routers/quotas.py.
// A tenant has at most one default row (connector=null) and any number
// of per-connector overrides.
// ---------------------------------------------------------------------------

// mirrors control_plane_api.routers.quotas.QuotaOut
// GET /v1/tenants/{tenant_id}/quota  (as leaves of the snapshot),
// PUT /v1/tenants/{tenant_id}/quota  (response body),
// PUT /v1/tenants/{tenant_id}/quota/{connector}  (response body).
export const QuotaSchema = z.object({
  capacity: z.number().positive(),
  refill_rate: z.number().positive(),
});
export type Quota = z.infer<typeof QuotaSchema>;

// mirrors control_plane_api.routers.quotas.QuotaIn
// PUT bodies for both the default and connector-override endpoints.
// Kept as its own schema (rather than reusing QuotaSchema) so the
// form-level validators can attach nicer error messages without
// leaking onto the read type.
export const QuotaUpsertSchema = z.object({
  capacity: z
    .number({
      required_error: "capacity is required",
      invalid_type_error: "must be a number",
    })
    .positive("must be greater than 0"),
  refill_rate: z
    .number({
      required_error: "refill rate is required",
      invalid_type_error: "must be a number",
    })
    .positive("must be greater than 0"),
});
export type QuotaUpsert = z.infer<typeof QuotaUpsertSchema>;

// mirrors control_plane_api.routers.quotas.TenantQuotaSnapshot
// GET /v1/tenants/{tenant_id}/quota — the JSON body's authoritative
// shape is `{default: QuotaOut | null, connectors: {[name]: QuotaOut}}`.
// (The router's docstring mentions a `_default` key; that's stale — the
// response_model is TenantQuotaSnapshot and wins.)
export const TenantQuotaSnapshotSchema = z.object({
  default: QuotaSchema.nullish(),
  connectors: z.record(z.string(), QuotaSchema).default({}),
});
export type TenantQuotaSnapshot = z.infer<typeof TenantQuotaSnapshotSchema>;

// ---------------------------------------------------------------------------
// Batch C5 — starter-template catalogue (row 11.5, tab on 2.1).
//
// The control plane's `/v1/templates` endpoint is a static, tenant-
// independent list of the cookiecutter templates shipped with the `cf`
// CLI (see services/control-plane-api/src/control_plane_api/routers/
// templates.py, backed by `cf_cli.templates.iter_templates()`). It is
// read-only — the console never mutates this list.
// ---------------------------------------------------------------------------

// mirrors control_plane_api.routers.templates.TemplateVariableOut
export const TemplateVariableSchema = z.object({
  name: z.string(),
  help: z.string().default(""),
  default: z.string().nullish(),
  required: z.boolean(),
});
export type TemplateVariable = z.infer<typeof TemplateVariableSchema>;

// mirrors control_plane_api.routers.templates.TemplateOut
export const TemplateSchema = z.object({
  name: z.string(),
  description: z.string().default(""),
  variables: z.array(TemplateVariableSchema).default([]),
});
export type Template = z.infer<typeof TemplateSchema>;

// ---------------------------------------------------------------------------
// Batch C5 — MCP server registry (row 9.1, `mcp-servers.tsx`).
//
// The control plane's `/v1/mcp/servers` endpoints (see
// services/control-plane-api/src/control_plane_api/routers/mcp_admin.py)
// expose an in-memory registry of external MCP servers the platform
// brokers for. Tools + invocations (rows 9.2 / 9.3) live behind
// `/v1/mcp/tools` and `/v1/mcp/invocations`; those schemas will land
// with their own slices.
//
// `name` is a URL-addressable short key with a strict server-side
// regex (`^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$`). We mirror it verbatim
// so a friendly validation message appears before the round trip.
// ---------------------------------------------------------------------------

// mirrors control_plane_api.routers.mcp_admin.McpServerOut
// GET /v1/mcp/servers, POST /v1/mcp/servers
export const McpServerSchema = z.object({
  id: z.string(),
  name: z.string(),
  display_name: z.string().default(""),
  description: z.string().default(""),
  base_url: z.string().nullish(),
  tools: z.array(z.string()).default([]),
  created_at: isoDateTime,
});
export type McpServer = z.infer<typeof McpServerSchema>;

// mirrors control_plane_api.routers.mcp_admin.McpServerCreate
// POST /v1/mcp/servers — body only.
export const McpServerCreateSchema = z.object({
  name: z
    .string()
    .regex(
      /^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$/,
      "must start with a-z, use a-z/0-9/-/_, and end with a-z0-9 (2–64 chars)",
    ),
  display_name: z.string().max(200).default(""),
  description: z.string().max(500).default(""),
  base_url: z
    .string()
    .url("must be a full http(s) URL")
    .or(z.literal(""))
    .nullish(),
  tools: z.array(z.string()).default([]),
});
export type McpServerCreate = z.infer<typeof McpServerCreateSchema>;

// ---------------------------------------------------------------------------
// Batch C5.5 — MCP tools + invocations (rows 9.2 / 9.3).
//
// The MCP admin router ships two more endpoints beyond the server
// registry:
//
//   GET /v1/mcp/tools?server=<id-or-name>   → list[McpToolOut]
//   GET /v1/mcp/invocations?since=&server=&tool=&limit=
//                                            → list[McpInvocationOut]
//
// Tools are resolved by the server: if the registered server has a
// `base_url` we try a live JSON-RPC `tools/list`, otherwise we return
// the snapshot recorded at registration. Either way the wire shape is
// the same and the client doesn't care which branch fired.
//
// Invocations are projected from the shipped audit log (rows whose
// `action` starts with `mcp.`) — newest first, no cursor. The console
// treats them as a read-only feed.
// ---------------------------------------------------------------------------

// mirrors control_plane_api.routers.mcp_admin.McpToolOut
// GET /v1/mcp/tools?server=…
export const McpToolSchema = z.object({
  name: z.string(),
  description: z.string().default(""),
  // The server's `input_schema` is `dict[str, Any]` (an MCP JSON
  // schema fragment). We don't validate its shape here — the console
  // renders it as pretty JSON in the drawer and leaves interpretation
  // to the operator.
  input_schema: z.record(z.string(), z.unknown()).default({}),
});
export type McpTool = z.infer<typeof McpToolSchema>;

// mirrors control_plane_api.routers.mcp_admin.McpToolCallResult
// POST /v1/mcp/tools:call — live JSON-RPC tools/call proxy result.
export const McpToolCallResultSchema = z.object({
  ok: z.boolean(),
  is_error: z.boolean().default(false),
  // Raw JSON-RPC `result` member (content blocks + optional
  // structuredContent) — shape is server-defined, rendered as JSON.
  result: z.record(z.string(), z.unknown()).nullish(),
  // JSON-RPC error object when the call was rejected.
  error: z.record(z.string(), z.unknown()).nullish(),
});
export type McpToolCallResult = z.infer<typeof McpToolCallResultSchema>;

// mirrors control_plane_api.routers.mcp_admin.McpInvocationOut
// GET /v1/mcp/invocations
export const McpInvocationSchema = z.object({
  id: z.string(),
  at: isoDateTime,
  actor: z.string(),
  action: z.string(),
  // `server` and `tool` are extracted from `detail` on the server and
  // may be absent when an mcp.* audit row doesn't record them (older
  // rows, or non-invocation actions like `mcp.server.registered`).
  server: z.string().nullish(),
  tool: z.string().nullish(),
  detail: z.record(z.string(), z.unknown()).default({}),
});
export type McpInvocation = z.infer<typeof McpInvocationSchema>;

// ---------------------------------------------------------------------------
// Batch C5.6 — Traces (rows 10.1 / 10.2).
//
// The traces router proxies Tempo (or a Jaeger-compat backend) — see
// services/control-plane-api/src/control_plane_api/routers/traces.py.
//
//   GET /v1/traces?run=<run_id>&limit=1..200 → TraceSearchResponse
//                                              = { traces: TraceSummary[] }
//   GET /v1/traces/{trace_id}                → raw Tempo JSON, unshaped
//
// `start_time_unix_nano` is intentionally a **string** on the wire
// because Tempo emits a 19-digit int that overflows JavaScript's
// Number precision. We keep it as a string here too and let the UI
// format it via the Date derived from the shorter `duration_ms` /
// arrival time. If nothing consumes it today, it still round-trips
// safely for future viewers.
//
// The detail endpoint is *unshaped* on purpose: the future trace
// viewer is a thin wrapper over Tempo's / Jaeger's own JSON layout
// (`batches` / `resourceSpans`). We type the response as a permissive
// record so the drawer can render pretty JSON without inventing a
// schema the server doesn't validate.
// ---------------------------------------------------------------------------

// mirrors control_plane_api.routers.traces.TraceSummary
export const TraceSummarySchema = z.object({
  trace_id: z.string(),
  root_service: z.string().nullish(),
  root_operation: z.string().nullish(),
  start_time_unix_nano: z.string().nullish(),
  duration_ms: z.number().nullish(),
});
export type TraceSummary = z.infer<typeof TraceSummarySchema>;

// mirrors control_plane_api.routers.traces.TraceSearchResponse
export const TraceSearchResponseSchema = z.object({
  traces: z.array(TraceSummarySchema).default([]),
});
export type TraceSearchResponse = z.infer<typeof TraceSearchResponseSchema>;

/**
 * Loose schema for `GET /v1/traces/{trace_id}`. The router forwards
 * Tempo's JSON verbatim (`batches` / `resourceSpans` / ...), so we
 * accept any JSON object here and let the viewer render it.
 */
export const TraceDetailSchema = z.record(z.string(), z.unknown());
export type TraceDetail = z.infer<typeof TraceDetailSchema>;

// ---------------------------------------------------------------------------
// Lineage (Phase D — router: services/control-plane-api/src/
// control_plane_api/routers/lineage.py). Wiring row 4.2, batch C5.8.
//
// The console reads three endpoints:
//
//   - GET  /v1/lineage?dataset=ns:name        → LineageQuery
//   - GET  /v1/lineage/dataset/{ns}/{name}    → LineageQuery
//   - GET  /v1/lineage/run/{run_id}           → LineageRun
//
// The POST /v1/lineage/events collector is server-to-server (connectors
// and the runtime worker push events to it), so the console has no hook
// for it. A dataset / run with no recorded events legitimately returns
// 404 with `detail: "no lineage recorded for..."`; UI code branches on
// that as an empty-state, not an error.
//
// Namespaces follow `^[a-zA-Z][a-zA-Z0-9_\-]{0,63}$` and names follow
// `^[a-zA-Z][a-zA-Z0-9_./\-]{0,255}$`; the DatasetRef schemas are
// permissive on the wire (we mirror the server's DatasetRefOut, which
// uses plain `str` in the response model — the strict pattern only
// applies to inputs).
// ---------------------------------------------------------------------------

// mirrors control_plane_api.routers.lineage.DatasetRefOut
export const DatasetRefSchema = z.object({
  namespace: z.string(),
  name: z.string(),
});
export type DatasetRef = z.infer<typeof DatasetRefSchema>;

// mirrors control_plane_api.routers.lineage.LineageEventOut
export const LineageEventSchema = z.object({
  id: z.string(),
  event_type: z.string(),
  event_time: z.string(),
  job: DatasetRefSchema,
  run_id: z.string(),
  inputs: z.array(DatasetRefSchema).default([]),
  outputs: z.array(DatasetRefSchema).default([]),
  producer: z.string(),
});
export type LineageEvent = z.infer<typeof LineageEventSchema>;

// mirrors control_plane_api.routers.lineage.LineageQueryOut
export const LineageQuerySchema = z.object({
  node: DatasetRefSchema,
  upstream: z.array(DatasetRefSchema).default([]),
  downstream: z.array(DatasetRefSchema).default([]),
});
export type LineageQuery = z.infer<typeof LineageQuerySchema>;

// mirrors control_plane_api.routers.lineage.LineageRunOut
export const LineageRunSchema = z.object({
  run_id: z.string(),
  inputs: z.array(DatasetRefSchema).default([]),
  outputs: z.array(DatasetRefSchema).default([]),
  events: z.array(LineageEventSchema).default([]),
});
export type LineageRun = z.infer<typeof LineageRunSchema>;

// ---------------------------------------------------------------------------
// RBAC — Batch C5.9 (row 5.3, `rbac.tsx`).
//
// Mirrors control_plane_api.schemas.{RoleCreate,RoleOut,RoleBindingCreate,
// RoleBindingOut} and control_plane_api.routers.rbac. The router surface
// is intentionally additive-only (create + list, no PATCH/DELETE) — the
// server treats roles/bindings as append-only for audit reasons, so
// there's no `Update` schema pair to define.
//
// Regex constraints on inputs must match the server's Pydantic patterns
// exactly so client-side `safeParse` catches the same shape errors that
// the server would 422 on. `RoleOut.id` echoes the input `id`, so the
// same regex is used for the response too.
// ---------------------------------------------------------------------------

// mirrors control_plane_api.schemas.RoleCreate
// - id pattern: ^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$  (server line schemas.py:47)
// - description: default "" (empty string allowed)
// - permissions: list[str], default []
export const RoleCreateSchema = z.object({
  id: z
    .string()
    .regex(
      /^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$/,
      "id must be 3-64 chars, start with a lowercase letter, and contain only lowercase letters, digits, underscore, or hyphen",
    ),
  description: z.string().default(""),
  permissions: z.array(z.string()).default([]),
});
export type RoleCreate = z.infer<typeof RoleCreateSchema>;

// mirrors control_plane_api.schemas.RoleOut
export const RoleSchema = z.object({
  id: z.string(),
  description: z.string(),
  permissions: z.array(z.string()).default([]),
  created_at: z.string(),
});
export type Role = z.infer<typeof RoleSchema>;

// mirrors control_plane_api.schemas.RoleBindingCreate
// The server also 404s if the referenced tenant or role doesn't exist
// (control_plane_api/routers/rbac.py:65-70); we surface that as an
// inline error on the form via the shared ApiError path — no schema
// change needed.
export const RoleBindingCreateSchema = z.object({
  tenant_id: z.string().min(1),
  principal: z.string().min(1).max(500),
  role_id: z.string().min(1),
});
export type RoleBindingCreate = z.infer<typeof RoleBindingCreateSchema>;

// mirrors control_plane_api.schemas.RoleBindingOut
export const RoleBindingSchema = z.object({
  id: z.string(),
  tenant_id: z.string(),
  principal: z.string(),
  role_id: z.string(),
  created_at: z.string(),
});
export type RoleBinding = z.infer<typeof RoleBindingSchema>;

// ---------------------------------------------------------------------------
// DLP profiles — Batch C5.10.1 (row 6.1, `dlp.policies.tsx`).
//
// Mirrors control_plane_api.routers.dlp_admin.{DlpProfileUpsert,
// DlpProfileOut}. The router is a full-CRUD surface (POST create /
// GET one / PUT upsert / DELETE) so we define the create/upsert body
// once and reuse it for both verbs. `DlpProfileOut.name` echoes the
// input name so the same regex applies to the response.
//
// Regex constraints mirror the server exactly:
//   - name         ^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$  (dlp_admin.py:200)
//   - action       ^(allow|redact|refuse)$           (dlp_admin.py:57)
//   - data class   ^[a-z][a-z0-9_]{0,63}$            (dlp_admin.py:58)
//
// `actions` is a free-form map (dataclass -> action); pydantic can't
// pattern-validate map keys/values so the server does a second-pass
// _validate_actions() that 400s on bad shapes. We reproduce the same
// element-wise regex check client-side via the record schema so the
// user sees the shape error before the request even goes out.
// ---------------------------------------------------------------------------

// The action verbs the server accepts (dlp_admin.py:57 `_ACTION_PATTERN`).
export const DLP_ACTIONS = ["allow", "redact", "refuse"] as const;
export type DlpAction = (typeof DLP_ACTIONS)[number];

const DlpActionSchema = z.enum(DLP_ACTIONS);
const DlpDataClassKeySchema = z
  .string()
  .regex(
    /^[a-z][a-z0-9_]{0,63}$/,
    "data class must start with a lowercase letter and contain only lowercase letters, digits, or underscore (1-64 chars)",
  );

// mirrors control_plane_api.routers.dlp_admin.DlpProfileUpsert
export const DlpProfileUpsertSchema = z.object({
  name: z
    .string()
    .regex(
      /^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$/,
      "name must be 3-64 chars, start with a lowercase letter, and contain only lowercase letters, digits, underscore, or hyphen",
    ),
  description: z.string().default(""),
  actions: z.record(DlpDataClassKeySchema, DlpActionSchema).default({}),
  default_action: DlpActionSchema.default("redact"),
});
export type DlpProfileUpsert = z.infer<typeof DlpProfileUpsertSchema>;

// mirrors control_plane_api.routers.dlp_admin.DlpProfileOut
export const DlpProfileSchema = z.object({
  name: z.string(),
  description: z.string(),
  actions: z.record(z.string(), z.string()),
  default_action: z.string(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type DlpProfile = z.infer<typeof DlpProfileSchema>;

// ---------------------------------------------------------------------------
// DLP findings — Batch C5.10.2 (row 6.2, `dlp.findings.tsx`).
//
// Mirrors control_plane_api.routers.dlp_admin.DlpFindingOut. This is
// a read-only feed for the console — the `POST /v1/dlp/findings`
// endpoint is server-to-server (the DLP service pushes one row per
// REDACT/REFUSE verdict) and has no UI counterpart, so we ship only
// the response schema.
//
// Findings are ephemeral: the server keeps a bounded in-process ring
// (see `DlpFindingStore.__init__(max_rows=10_000)`), so this feed is
// "recent hits", not durable history. Long-term retention belongs in
// the audit sink (Phase D-durable).
// ---------------------------------------------------------------------------

// mirrors control_plane_api.routers.dlp_admin.DlpFindingOut
export const DlpFindingSchema = z.object({
  id: z.string(),
  at: z.string(),
  tenant: z.string().nullable(),
  action: z.string(),
  profile: z.string(),
  data_classes: z.array(z.string()).default([]),
  hits_count: z.number().int().nonnegative(),
  run_id: z.string().nullable(),
  detail: z.record(z.string(), z.unknown()).default({}),
});
export type DlpFinding = z.infer<typeof DlpFindingSchema>;

// ---------------------------------------------------------------------------
// Residency rules — Batch C5.10.3 (row 6.3, `residency.tsx`).
//
// Mirrors control_plane_api.routers.residency.{ResidencyRuleUpsert,
// ResidencyRuleOut}. Full CRUD surface — POST create, GET one, PUT
// upsert (existing id required), DELETE. Uniqueness is enforced
// server-side on the tuple (tenant, package, capability); we can't
// mirror that in Zod (it needs the list to check duplicates) so the
// UI shows the 409 inline via `ApiError.detail`.
//
// Regex constraints mirror the server exactly:
//   - tenant     ^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$   (residency.py:63)
//   - package    ^[a-z][a-z0-9_\-]{0,126}[a-z0-9]$  (residency.py:64)
//   - capability ^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$   (residency.py:65)
//   - region     ^[a-z]{2}(-[a-z0-9]+){1,3}$        (residency.py:56)
//
// "capability without package" is a semantic error the server 400s
// on (residency.py:_validate_scope). We mirror that check
// client-side in the route rather than in the schema so the error
// message reads naturally alongside the two-Select scope editor.
// ---------------------------------------------------------------------------

const _RESIDENCY_TENANT_PATTERN = /^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$/;
const _RESIDENCY_PACKAGE_PATTERN = /^[a-z][a-z0-9_\-]{0,126}[a-z0-9]$/;
const _RESIDENCY_CAPABILITY_PATTERN = /^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$/;
const _RESIDENCY_REGION_PATTERN = /^[a-z]{2}(-[a-z0-9]+){1,3}$/;

// mirrors control_plane_api.routers.residency.ResidencyRuleUpsert
export const ResidencyRuleUpsertSchema = z.object({
  tenant: z
    .string()
    .regex(
      _RESIDENCY_TENANT_PATTERN,
      "tenant must be 2-64 chars, start with a lowercase letter, and contain only lowercase letters, digits, underscore, or hyphen",
    ),
  package: z
    .string()
    .regex(_RESIDENCY_PACKAGE_PATTERN, "invalid package name")
    .nullable()
    .optional(),
  capability: z
    .string()
    .regex(_RESIDENCY_CAPABILITY_PATTERN, "invalid capability name")
    .nullable()
    .optional(),
  allowed_regions: z
    .array(
      z
        .string()
        .regex(
          _RESIDENCY_REGION_PATTERN,
          "region must look like 'us-east-1' or 'eu-west-2'",
        ),
    )
    .default([]),
  deny_reason: z.string().max(512).nullable().optional(),
  active: z.boolean().default(true),
});
export type ResidencyRuleUpsert = z.infer<typeof ResidencyRuleUpsertSchema>;

// mirrors control_plane_api.routers.residency.ResidencyRuleOut
export const ResidencyRuleSchema = z.object({
  id: z.string(),
  tenant: z.string(),
  package: z.string().nullable(),
  capability: z.string().nullable(),
  allowed_regions: z.array(z.string()).default([]),
  deny_reason: z.string().nullable(),
  active: z.boolean(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type ResidencyRule = z.infer<typeof ResidencyRuleSchema>;

// ---------------------------------------------------------------------------
// Quarantine — Batch C5.10.4 (row 6.4, `quarantine.tsx`).
//
// Mirrors control_plane_api.routers.quarantine.{QuarantineEntryOut,
// QuarantineActionBody}. The router surface is read-plus-actions:
//   - GET  /v1/quarantine                     — list
//   - GET  /v1/quarantine/{id}                — one
//   - POST /v1/quarantine/{id}:release        — {actor, note?}
//   - POST /v1/quarantine/{id}:purge          — {actor, note?}
//   - POST /v1/quarantine                     — INTERNAL (no UI)
//
// Entries are terminal after release/purge: transitioning an
// already-terminal row returns 409 (quarantine.py:transition). The
// UI hides the action buttons for terminal rows so the operator
// never sees a button that only returns 409.
//
// `digest` is `sha256:<hex64>` — kept as a plain string on the wire
// so a page can display the truncated form without decoding.
// ---------------------------------------------------------------------------

// mirrors control_plane_api.routers.quarantine.QuarantineEntryOut
export const QuarantineEntrySchema = z.object({
  id: z.string(),
  at: z.string(),
  source: z.string(),
  tenant: z.string().nullable(),
  run_id: z.string().nullable(),
  connector: z.string().nullable(),
  reason: z.string(),
  data_classes: z.array(z.string()).default([]),
  digest: z.string(),
  state: z.string(),
  released_at: z.string().nullable(),
  released_by: z.string().nullable(),
  purged_at: z.string().nullable(),
  purged_by: z.string().nullable(),
  detail: z.record(z.string(), z.unknown()).default({}),
});
export type QuarantineEntry = z.infer<typeof QuarantineEntrySchema>;

// mirrors control_plane_api.routers.quarantine.QuarantineActionBody
export const QuarantineActionBodySchema = z.object({
  actor: z
    .string()
    .min(1, "actor is required")
    .max(128, "actor must be at most 128 characters"),
  note: z.string().max(1024).nullable().optional(),
});
export type QuarantineActionBody = z.infer<typeof QuarantineActionBodySchema>;

// ===========================================================================
// Batch C6.3 — Global search / command palette (row 1.4).
//
// Mirrors control_plane_api.routers.search:
//   - GET /v1/search?q=&kind=&limit= → SearchResponse
//     = { items: SearchHit[]; truncated: bool }
//   - SearchHit = { kind, id, label, href, detail: {...} }
//
// `kind` is the closed set the server validates against; keeping it
// as a literal union here lets callers pass a dropdown value without
// a runtime cast. The server appends new kinds over time (never
// renames), so leaving room for unknowns is not necessary — this
// contract is under our control.
// ===========================================================================

export const SearchHitKindSchema = z.enum([
  "tenant",
  "package",
  "connector",
  "secret_ref",
]);
export type SearchHitKind = z.infer<typeof SearchHitKindSchema>;

export const SearchHitSchema = z.object({
  kind: SearchHitKindSchema,
  id: z.string(),
  label: z.string(),
  href: z.string(),
  detail: z.record(z.string(), z.unknown()).default({}),
});
export type SearchHit = z.infer<typeof SearchHitSchema>;

export const SearchResponseSchema = z.object({
  items: z.array(SearchHitSchema),
  truncated: z.boolean().default(false),
});
export type SearchResponse = z.infer<typeof SearchResponseSchema>;

// ===========================================================================
// Batch C7 — Phase 5.5 tail wiring (schemas, webhooks, MCP policies,
// connector schedules).
//
// These schemas mirror four upstream services reached through the
// control-plane gateway's proxy table (see
// services/control-plane-api/src/control_plane_api/routers/proxy.py):
//
//   /v1/schemas/*        -> schema-registry-proxy (/v1/subjects/*)
//   /v1/subscriptions/*  -> northbound-webhooks (/v1/webhooks/subscriptions/*)
//   /v1/mcp/policies     -> control-plane in-process (read-only view)
//   /v1/connectors/{id}/schedule  -> BLOCKED-5.5 (not yet mounted)
//
// The schedule schema still ships here so the console page compiles
// with strict types; when the endpoint lands the hook flips from
// disabled to enabled with no schema churn.
// ===========================================================================

// ---------------------------------------------------------------------------
// C7.2 — Schema registry (row 4.3).
// ---------------------------------------------------------------------------
//
// Upstream is `schema-registry-proxy`; the gateway rewrites
// `/v1/schemas/*` -> `/v1/subjects/*`, so the response bodies below
// are exactly the Confluent-shaped `SubjectVersion` and
// `SubjectConfig` documents.
//
// `subject`: URL-safe, up to 200 chars (upstream regex).
// `schema_type`: "json" | "avro" | "protobuf". We keep it as a plain
//   enum so a future type doesn't need a schemas.ts change to render
//   (the row simply shows the unknown label).
// `definition`: opaque JSON document — round-tripped verbatim so
//   editors and diff views see exactly what the caller posted.

export const SchemaSubjectVersionSchema = z.object({
  subject: z.string().min(1).max(200),
  version: z.number().int().min(1),
  schema_type: z.enum(["json", "avro", "protobuf"]).default("json"),
  // Upstream serializes the field as `schema` (alias) — Confluent shape.
  schema: z.record(z.string(), z.unknown()),
});
export type SchemaSubjectVersion = z.infer<typeof SchemaSubjectVersionSchema>;

// `mode` is the effective compatibility policy from the proxy —
// values mirror `schema_registry_proxy.compat.CompatibilityMode`.
export const CompatibilityModeSchema = z.enum([
  "NONE",
  "BACKWARD",
  "FORWARD",
  "FULL",
]);
export type CompatibilityMode = z.infer<typeof CompatibilityModeSchema>;

export const SchemaSubjectConfigSchema = z.object({
  subject: z.string().min(1).max(200),
  compatibility: CompatibilityModeSchema,
});
export type SchemaSubjectConfig = z.infer<typeof SchemaSubjectConfigSchema>;

// ---------------------------------------------------------------------------
// C7.4 — Webhook subscriptions (row 12.2).
// ---------------------------------------------------------------------------
//
// Upstream is `northbound-webhooks`. The gateway rewrites
// `/v1/subscriptions/*` -> `/v1/webhooks/subscriptions/*`. Two body
// shapes matter:
//
//   `SubscriptionView`     — read side; never carries the secret.
//   `SubscriptionCreated`  — POST response; includes the raw secret
//                             exactly once (rotation is impossible
//                             without deleting + recreating).
//
// `secret` never appears on GET — the schema below leaves it optional
// so `SubscriptionCreated` can extend it without a second type.

export const SubscriptionSchema = z.object({
  id: z.string().min(1),
  tenant_id: z.string().regex(/^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$/),
  url: z.string().url(),
  connector: z.string().nullable(),
  capability: z.string().nullable(),
  active: z.boolean(),
});
export type Subscription = z.infer<typeof SubscriptionSchema>;

// POST body accepted by the gateway; `secret` may be omitted so the
// server mints one.
export const SubscriptionCreateSchema = z.object({
  tenant_id: z.string().regex(/^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$/),
  url: z.string().url(),
  connector: z
    .string()
    .regex(/^[a-z][a-z0-9_-]{1,62}[a-z0-9]$/)
    .optional()
    .nullable(),
  capability: z.string().min(1).max(64).optional().nullable(),
  secret: z.string().min(32).max(256).optional(),
});
export type SubscriptionCreate = z.infer<typeof SubscriptionCreateSchema>;

// POST response — the only place we ever see `secret`.
export const SubscriptionCreatedSchema = SubscriptionSchema.extend({
  secret: z.string().min(1),
});
export type SubscriptionCreated = z.infer<typeof SubscriptionCreatedSchema>;

// ---------------------------------------------------------------------------
// C7.3 — MCP consent policies (row 9.4).
// ---------------------------------------------------------------------------
//
// Read-only projection of the policy plane's MCP tuples. Mirrors
// `services/control-plane-api/src/control_plane_api/routers/
// mcp_admin.py::McpPolicyBinding`. Mutations (POST/PUT/DELETE) are
// tracked under Phase 5.5 and are not surfaced by the page yet — the
// UI shows a "read-only" badge and disables the "New binding" action.

export const McpPolicyBindingSchema = z.object({
  subject: z.string().min(1),
  tool: z.string().min(1),
  server: z.string().min(1),
  granted: z.boolean().default(true),
});
export type McpPolicyBinding = z.infer<typeof McpPolicyBindingSchema>;

// ---------------------------------------------------------------------------
// C7.1 — Connector schedule (row 3.6).
// ---------------------------------------------------------------------------
//
// The endpoint (`GET/PUT /v1/connectors/{id}/schedule`) is BLOCKED-5.5.
// We ship the schema so page code type-checks against a real shape;
// when the endpoint lands, no schemas.ts change should be needed.
//
// `cron` and `interval_seconds` are mutually exclusive on the wire —
// server enforces XOR. We accept either here and validate in the hook.

export const ConnectorScheduleSchema = z.object({
  connector_id: z.string().min(1),
  enabled: z.boolean(),
  cron: z.string().nullable().optional(),
  interval_seconds: z.number().int().positive().nullable().optional(),
  next_run_at: z.string().datetime().nullable().optional(),
  updated_at: z.string().datetime().nullable().optional(),
});
export type ConnectorSchedule = z.infer<typeof ConnectorScheduleSchema>;

export const ConnectorScheduleUpsertSchema = z.object({
  enabled: z.boolean(),
  cron: z.string().min(1).max(120).nullable().optional(),
  interval_seconds: z
    .number()
    .int()
    .min(1)
    .max(86_400 * 30)
    .nullable()
    .optional(),
});
export type ConnectorScheduleUpsert = z.infer<
  typeof ConnectorScheduleUpsertSchema
>;

// ===========================================================================
// Pipeline plane — sink registry, pipelines, pipeline runs.
//
// Mirrors `control_plane_api.routers.sinks.SinkTypeOut` and
// `control_plane_api.schemas.{PipelineOut,PipelineRunOut}`. Design:
// docs/connectors/pipelines.md (the plane) and connector-sink.md §3 (the
// wire shapes the canvas renders).
//
// A pipeline is `trigger → source → steps[] → sinks[]`: a linear chain that
// fans out to every sink at the end. The nested shapes are stored as JSON
// server-side, so they are typed here and nowhere else.
// ===========================================================================

export const SinkKindSchema = z.enum(["memory", "stream", "push", "bridge"]);
export type SinkKind = z.infer<typeof SinkKindSchema>;

export const SinkStatusSchema = z.enum(["available", "planned"]);
export type SinkStatus = z.infer<typeof SinkStatusSchema>;

/**
 * One entry in the sink palette (`GET /v1/sinks/types`).
 *
 * `config_schema` is JSON Schema. The builder renders a form from it rather
 * than hard-coding a field list per sink, so a sink added server-side becomes
 * configurable in the console without a frontend change.
 */
export const SinkTypeSchema = z.object({
  id: z.string().min(1),
  kind: SinkKindSchema,
  display_name: z.string(),
  description: z.string().default(""),
  /** True when the governed transform runs before the write. */
  governed: z.boolean(),
  status: SinkStatusSchema,
  config_schema: z.record(z.string(), z.unknown()).default({}),
  /** Fields written to Vault and referenced by `vault://` in the pipeline. */
  secret_fields: z.array(z.string()).default([]),
  runtime: z.string(),
});
export type SinkType = z.infer<typeof SinkTypeSchema>;

export const PipelineTriggerTypeSchema = z.enum([
  "manual",
  "schedule",
  "event",
]);
export type PipelineTriggerType = z.infer<typeof PipelineTriggerTypeSchema>;

export const PipelineTriggerSchema = z.object({
  type: PipelineTriggerTypeSchema.default("manual"),
  /** cron or interval expression (`15m`) — `schedule` triggers only. */
  schedule: z.string().nullish(),
  /** `{connector, capability}` matcher — `event` triggers only. */
  event: z.record(z.string(), z.unknown()).nullish(),
});
export type PipelineTrigger = z.infer<typeof PipelineTriggerSchema>;

export const PipelineSourceSchema = z.object({
  connection_id: z.string().min(1),
  capability: z.string().nullish(),
  input: z.record(z.string(), z.unknown()).default({}),
});
export type PipelineSource = z.infer<typeof PipelineSourceSchema>;

/**
 * A governed transform step (P5): `dlp` or `classify`.
 *
 * Passthrough because the server's step registry can grow options without a
 * schema migration, and a step whose extra keys we dropped here would be
 * silently downgraded on the next save.
 */
export const PipelineStepSchema = z
  .object({ type: z.string().min(1) })
  .passthrough();
export type PipelineStep = z.infer<typeof PipelineStepSchema>;

export const PipelineSinkSchema = z.object({
  sink_type: z.string().min(1),
  config: z.record(z.string(), z.unknown()).default({}),
});
export type PipelineSink = z.infer<typeof PipelineSinkSchema>;

export const PipelineStateSchema = z.enum(["active", "paused", "disabled"]);
export type PipelineState = z.infer<typeof PipelineStateSchema>;

export const PipelineSchema = z.object({
  id: z.string().min(1),
  tenant_id: z.string().min(1),
  name: z.string().min(1),
  display_name: z.string().default(""),
  trigger: PipelineTriggerSchema,
  source: PipelineSourceSchema,
  steps: z.array(PipelineStepSchema).default([]),
  sinks: z.array(PipelineSinkSchema).default([]),
  state: PipelineStateSchema,
  /** Next firing time for a `schedule` trigger; null for manual / event. */
  next_run_at: isoDateTime.nullish(),
  created_at: isoDateTime,
  updated_at: isoDateTime,
});
export type Pipeline = z.infer<typeof PipelineSchema>;

/** POST /v1/pipelines. `name` matches the server's slug pattern. */
export const PipelineCreateSchema = z.object({
  tenant_id: z.string().regex(/^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$/),
  name: z.string().regex(/^[a-z][a-z0-9_-]{1,62}[a-z0-9]$/),
  display_name: z.string().optional(),
  trigger: PipelineTriggerSchema,
  source: PipelineSourceSchema,
  steps: z.array(PipelineStepSchema).default([]),
  sinks: z.array(PipelineSinkSchema).min(1),
});
export type PipelineCreate = z.infer<typeof PipelineCreateSchema>;

/** PATCH /v1/pipelines/{id} — sparse; omitted fields are left alone. */
export const PipelineUpdateSchema = z.object({
  display_name: z.string().optional(),
  trigger: PipelineTriggerSchema.optional(),
  source: PipelineSourceSchema.optional(),
  steps: z.array(PipelineStepSchema).optional(),
  sinks: z.array(PipelineSinkSchema).optional(),
  state: PipelineStateSchema.optional(),
});
export type PipelineUpdate = z.infer<typeof PipelineUpdateSchema>;

/**
 * One delivery attempt to one sink, as recorded on a pipeline run.
 *
 * Passthrough: each deliverer adds its own detail (`records`, `written`,
 * `approval_request_id`, …) and the run page renders whatever it finds
 * rather than a fixed subset.
 */
export const SinkDeliverySchema = z
  .object({
    sink: z.string().optional(),
    sink_type: z.string().optional(),
    status: z.string(),
    error: z.string().nullish(),
  })
  .passthrough();
export type SinkDelivery = z.infer<typeof SinkDeliverySchema>;

/**
 * What one governed step did (P5), e.g.
 * `{type: "dlp", records_in: 12, records_out: 11, refused: 1}`.
 *
 * Rendered on the run page because a pipeline that drops records is otherwise
 * indistinguishable from a source that returned fewer.
 */
export const StepOutcomeSchema = z
  .object({
    type: z.string(),
    records_in: z.number().optional(),
    records_out: z.number().optional(),
  })
  .passthrough();
export type StepOutcome = z.infer<typeof StepOutcomeSchema>;

export const PipelineRunSchema = z.object({
  id: z.string().min(1),
  pipeline_id: z.string().min(1),
  tenant_id: z.string().min(1),
  trigger_type: z.string(),
  status: z.string(),
  /** Source run ids — join to `/runs/{id}` for the execution detail. */
  run_ids: z.array(z.string()).default([]),
  sink_delivery: z.array(SinkDeliverySchema).default([]),
  steps_applied: z.array(StepOutcomeSchema).default([]),
  dlq: z.array(z.record(z.string(), z.unknown())).default([]),
  error_type: z.string().nullish(),
  error_message: z.string().nullish(),
  started_at: isoDateTime,
  finished_at: isoDateTime.nullish(),
});
export type PipelineRun = z.infer<typeof PipelineRunSchema>;

/**
 * GET /v1/pipeline-templates — a pre-wired starting point (P7).
 *
 * The graph fields mirror `PipelineCreate`, so a template spreads straight
 * into a builder draft. The one difference is `source.connection_id`, which a
 * template deliberately leaves blank for the operator to pick — hence a local
 * source shape here instead of `PipelineSourceSchema`, whose `min(1)` would
 * reject exactly the value a template is supposed to have.
 */
export const PipelineTemplateSourceSchema = z.object({
  connection_id: z.string().default(""),
  capability: z.string().nullish(),
  input: z.record(z.string(), z.unknown()).default({}),
});

export const PipelineTemplateSchema = z.object({
  id: z.string().min(1),
  display_name: z.string(),
  description: z.string().default(""),
  category: z.string().default("Ingestion"),
  /** Suggested slug. A hint — two operators may use one template, so a
   *  collision is still possible and the create call may 409. */
  name_hint: z.string().default(""),
  /** Connector package the source connection must be built on, e.g. `aws-s3`. */
  source_package: z.string().nullish(),
  /** Prose prerequisites: what the operator has to supply. */
  requires: z.array(z.string()).default([]),
  trigger: PipelineTriggerSchema,
  source: PipelineTemplateSourceSchema,
  steps: z.array(PipelineStepSchema).default([]),
  sinks: z.array(PipelineSinkSchema).default([]),
});
export type PipelineTemplate = z.infer<typeof PipelineTemplateSchema>;
