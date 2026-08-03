/**
 * React Query hooks — one per control-plane endpoint used by the 9
 * Option B MVP pages, plus the mutations they need.
 *
 * Design notes
 * ------------
 * - **Query keys are structured** (`["runs", { tenant, cursor }]`) so
 *   partial invalidation from mutations is trivial. Every key starts
 *   with a stable string prefix exported as `qk.*`.
 * - **Every response goes through a zod schema** (see `./schemas.ts`),
 *   so a component receives fully typed data, not `unknown`.
 * - **Mutations invalidate the lists they affect**. Nothing more magic:
 *   we don't optimistically update, don't manually splice caches. That
 *   keeps the mental model small; we can add optimism later per hook.
 * - **Auth / tenant headers** are injected globally by `apiFetch` — no
 *   hook needs to pass them.
 *
 * The 9 MVP pages this file covers:
 *   1.2 tenant switcher      → useTenants
 *   1.3 dashboard            → useRuns (summary counts), useAlertsActive
 *   2.1 catalog              → useConnectorPackages
 *   2.2 type detail          → useConnectorPackage, useConnectorVersions
 *   2.3 create wizard        → useCreateConnectorInstance
 *   2.4 instance list        → useConnectorInstances
 *   3.1 runs list            → useRuns
 *   3.2 run detail (SSE)     → useRun, useRunEvents (EventSource wrapper)
 *   7.5 alerts active        → useAlertsActive
 * Plus interim:
 *   5.4 approvals            → useApprovals, useDecideApproval
 *   7.1 DLQ                  → useDLQ, useReplayDLQ, useDiscardDLQ
 *   7.2 DLQ message detail   → useDLQEntry
 */

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseMutationOptions,
  type UseQueryOptions,
} from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { z } from "zod";

import {
  API_BASE_URL,
  apiFetch,
  getActiveTenant,
  type ApiError,
} from "./client";
import {
  MAX_CONSECUTIVE_FAILURES,
  nextDelayMs,
  shouldFallBackToPolling,
} from "@/lib/sse/reconnect";
import {
  AlertSchema,
  ApprovalDecisionSchema,
  ApprovalSchema,
  AuditPageSchema,
  CheckpointSchema,
  ConnectorInstanceSchema,
  ConnectorPackageSchema,
  ConnectorVersionSchema,
  DLQEntrySchema,
  DoctorReportSchema,
  ExecuteResultSchema,
  ReplayOutcomeSchema,
  RunDetailSchema,
  RunPageSchema,
  RuntimePassthroughSchema,
  SecretMaterialSchema,
  SecretRefSchema,
  TenantSchema,
  VersionSchema,
  // Batch C4.
  GraduationRecordSchema,
  LifecycleTransitionOutSchema,
  PATIssuedSchema,
  PATSchema,
  SettingSchema,
  WaveSummarySchema,
  // Batch C5.
  RoleSchema,
  RoleBindingSchema,
  DlpProfileSchema,
  DlpFindingSchema,
  ResidencyRuleSchema,
  QuarantineEntrySchema,
  QuarantineActionBodySchema,
  SearchResponseSchema,
  McpServerSchema,
  McpToolSchema,
  McpToolCallResultSchema,
  IngestTriggerResultSchema,
  McpInvocationSchema,
  TraceSearchResponseSchema,
  TraceDetailSchema,
  LineageQuerySchema,
  LineageRunSchema,
  PolicyBundleSchema,
  QuotaSchema,
  TemplateSchema,
  TenantQuotaSnapshotSchema,
  PolicyEvaluateResponseSchema,
  // Batch C7.
  SchemaSubjectVersionSchema,
  SchemaSubjectConfigSchema,
  SubscriptionSchema,
  SubscriptionCreatedSchema,
  McpPolicyBindingSchema,
  ConnectorScheduleSchema,
  // Pipeline plane (P6, templates P7).
  PipelineSchema,
  PipelineRunSchema,
  PipelineTemplateSchema,
  SinkTypeSchema,
  type Pipeline,
  type PipelineCreate,
  type PipelineRun,
  type PipelineTemplate,
  type PipelineUpdate,
  type SinkType,
  type SchemaSubjectVersion,
  type SchemaSubjectConfig,
  type Subscription,
  type SubscriptionCreate,
  type SubscriptionCreated,
  type McpPolicyBinding,
  type ConnectorSchedule,
  type ConnectorScheduleUpsert,
  type Alert,
  type Approval,
  type ApprovalDecision,
  type AuditPage,
  type Checkpoint,
  type ConnectorInstance,
  type ConnectorInstanceUpdate,
  type ConnectorPackage,
  type ConnectorVersion,
  type DLQEntry,
  type DoctorReport,
  type ExecuteResult,
  type ReplayOutcome,
  type Run,
  type RunDetail,
  type RunPage,
  type RuntimePassthrough,
  type SecretMaterial,
  type SecretRef,
  type SecretRefCreate,
  type Tenant,
  type Version,
  // Batch C4.
  type GraduationDecisionRequest,
  type GraduationRecord,
  type LifecycleTransitionIn,
  type LifecycleTransitionOut,
  type PAT,
  type PATCreate,
  type PATIssued,
  type Setting,
  type SettingUpsert,
  type TenantCreate,
  type WaveSummary,
  // Batch C5.
  type Role,
  type RoleCreate,
  type RoleBinding,
  type RoleBindingCreate,
  type DlpProfile,
  type DlpProfileUpsert,
  type DlpFinding,
  type ResidencyRule,
  type ResidencyRuleUpsert,
  type QuarantineEntry,
  type QuarantineActionBody,
  type SearchHit,
  type SearchHitKind,
  type SearchResponse,
  type McpServer,
  type McpServerCreate,
  type McpTool,
  type McpToolCallResult,
  type IngestTriggerResult,
  type McpInvocation,
  type TraceSearchResponse,
  type TraceDetail,
  type LineageQuery,
  type LineageRun,
  type PolicyBundle,
  type PolicyBundleUpsert,
  type Quota,
  type QuotaUpsert,
  type Template,
  type TenantQuotaSnapshot,
  type PolicyEvaluateRequest,
  type PolicyEvaluateResponse,
} from "./schemas";

// ---------------------------------------------------------------------------
// Query keys — one stable prefix per resource. Keep them here so
// invalidations elsewhere never have to guess the string.
// ---------------------------------------------------------------------------

// Current active tenant, folded into tenant-scoped query keys below so a
// tenant switch or relogin can never serve another tenant's cached data.
// Kept as a leading string prefix + object so existing prefix-based
// invalidations (e.g. `["connectors"]`) still match.
const _t = (): string | null => getActiveTenant();

export const qk = {
  tenants: () => ["tenants"] as const,
  version: () => ["system", "version"] as const,

  packages: () => ["packages"] as const,
  package: (name: string) => ["packages", name] as const,
  packageVersions: (name: string) => ["packages", name, "versions"] as const,

  instances: (filters?: Record<string, unknown>) =>
    ["connectors", { ...(filters ?? {}), _t: _t() }] as const,
  instance: (id: string) => ["connectors", id] as const,

  runs: (filters?: Record<string, unknown>) =>
    ["runs", { ...(filters ?? {}), _t: _t() }] as const,
  run: (id: string) => ["runs", id] as const,

  dlq: (filters?: Record<string, unknown>) =>
    (filters ? ["dlq", filters] : ["dlq"]) as const,
  dlqEntry: (id: string) => ["dlq", id] as const,

  approvals: (filters?: Record<string, unknown>) =>
    (filters ? ["approvals", filters] : ["approvals"]) as const,

  alertsActive: () => ["alerts", "active"] as const,
  // C5.7 — row 7.6. `GET /v1/alerts` with the router's boolean toggles
  // (active / silenced / inhibited) plus an optional Alertmanager matcher
  // string. Keyed on the whole filter object so the Silenced tab and any
  // future "everything" view get their own cache entries.
  alerts: (filters?: Record<string, unknown>) =>
    (filters ? ["alerts", filters] : ["alerts"]) as const,

  // Batch C2 — instance-lifecycle detail surfaces.
  instanceHealth: (id: string) => ["connectors", id, "health"] as const,
  instanceCheckpoints: (id: string) =>
    ["connectors", id, "checkpoints"] as const,
  secretRefs: (tenant_id?: string) =>
    ["secrets", "refs", { tenant_id: tenant_id ?? null, _t: _t() }] as const,
  audit: (filters?: Record<string, unknown>) =>
    ["audit", { ...(filters ?? {}), _t: _t() }] as const,
  doctor: () => ["system", "doctor"] as const,

  // Batch C4 — governance + admin.
  tenant: (id: string) => ["tenants", id] as const,
  settings: (scope?: string) =>
    (scope ? ["settings", { scope }] : ["settings"]) as const,
  setting: (scope: string, key: string) => ["settings", scope, key] as const,
  waves: (filters?: Record<string, unknown>) =>
    (filters ? ["waves", filters] : ["waves"]) as const,
  wave: (id: string) => ["waves", id] as const,
  graduationLatest: (pkg: string, cap: string) =>
    ["graduation", "latest", pkg, cap] as const,
  graduationByPackage: (pkg: string) =>
    ["graduation", "by-package", pkg] as const,
  pats: (tenant_id?: string) =>
    ["pats", { tenant_id: tenant_id ?? null, _t: _t() }] as const,
  pat: (id: string) => ["pats", id] as const,

  // Batch C5 — tenant quotas (row 11.2 admin.quotas.tsx).
  tenantQuota: (tenant_id: string) => ["tenants", tenant_id, "quota"] as const,

  // Batch C5 — policy bundles (OPA / Rego-subset).
  policyBundles: (filters?: { tenant_id?: string; include_global?: boolean }) =>
    (filters
      ? ["policies", "bundles", filters]
      : ["policies", "bundles"]) as const,
  policyBundle: (name: string, tenant_id?: string) =>
    (tenant_id
      ? ["policies", "bundles", name, { tenant_id }]
      : ["policies", "bundles", name]) as const,

  // Batch C5 — starter-template catalogue (row 11.5, tab on 2.1).
  templates: () => ["templates"] as const,

  // Batch C5 — MCP server registry (row 9.1, `mcp-servers.tsx`).
  mcpServers: () => ["mcp", "servers"] as const,

  // Batch C5.5 — MCP tools (row 9.2, tab on 9.1) + invocations
  // (row 9.3, `mcp.invocations.tsx`). Tools are keyed by the server
  // id/name the caller is asking about so switching servers in the
  // Tools tab doesn't collide caches; invocations key on the full
  // filter set (since / server / tool / limit) so drafting filters
  // in the UI hits distinct cache entries.
  mcpTools: (server: string) => ["mcp", "tools", server] as const,
  mcpInvocations: (filters?: Record<string, unknown>) =>
    (filters
      ? ["mcp", "invocations", filters]
      : ["mcp", "invocations"]) as const,

  // Batch C5.6 — Traces (rows 10.1 / 10.2). The list is filtered
  // strictly by `run` (Tempo's `cf.run.id` tag) plus a `limit`; the
  // detail is a single trace id. Both keys include the parameters so
  // widening `limit` or switching runs doesn't collide caches.
  traces: (filters: { run: string; limit?: number }) =>
    ["traces", filters] as const,
  trace: (trace_id: string) => ["traces", trace_id] as const,

  // Batch C5.8 — Lineage (row 4.2). Three read paths off
  // /v1/lineage: dataset-by-query (`?dataset=ns:name`), dataset-by-
  // path (`/dataset/{ns}/{name}`), and run (`/run/{run_id}`). We give
  // each its own key so the query and path variants don't share a
  // cache entry -- they resolve to the same server response but the
  // console addresses them from different URLs.
  lineageByDataset: (dataset: string) =>
    ["lineage", "dataset-arg", dataset] as const,
  lineageDataset: (namespace: string, name: string) =>
    ["lineage", "dataset", namespace, name] as const,
  lineageRun: (run_id: string) => ["lineage", "run", run_id] as const,

  // Batch C5.9 — RBAC (row 5.3, `rbac.tsx`). Roles are global;
  // bindings are optionally scoped by tenant via the router's
  // `?tenant_id=` query param, so the key carries the filter object
  // (or nothing) exactly like `qk.audit` / `qk.pats`.
  roles: () => ["rbac", "roles"] as const,
  bindings: (tenant_id?: string) =>
    ["rbac", "bindings", { tenant_id: tenant_id ?? null, _t: _t() }] as const,

  // Batch C5.10.1 — DLP profiles (row 6.1, `dlp.policies.tsx`).
  // List key is bare; single-profile key carries the name so a page
  // showing the edit dialog can prefetch a single row without
  // touching the list cache.
  dlpProfiles: () => ["dlp", "profiles"] as const,
  dlpProfile: (name: string) => ["dlp", "profile", name] as const,

  // Batch C5.10.2 — DLP findings (row 6.2, `dlp.findings.tsx`).
  // Key carries the drafted-then-applied filter object so switching
  // filters cycles cache entries instead of overwriting them.
  dlpFindings: (filter?: DlpFindingsFilter) =>
    (filter && Object.keys(filter).length > 0
      ? ["dlp", "findings", filter]
      : ["dlp", "findings"]) as const,

  // Batch C5.10.3 — Residency rules (row 6.3, `residency.tsx`).
  // Rules are global (no tenant scoping on the list endpoint — rules
  // themselves carry the tenant they apply to). Single-rule key
  // carries the id.
  residencyRules: () => ["residency", "rules"] as const,
  residencyRule: (id: string) => ["residency", "rule", id] as const,

  // Batch C5.10.4 — Quarantine (row 6.4, `quarantine.tsx`).
  // List key carries the filter object; single-entry key carries id.
  quarantine: (filter?: QuarantineFilter) =>
    (filter && Object.keys(filter).length > 0
      ? ["quarantine", "list", filter]
      : ["quarantine", "list"]) as const,
  quarantineEntry: (id: string) => ["quarantine", "entry", id] as const,

  // Batch C6.3 — Global search / command palette (row 1.4).
  // Key encodes the exact query params so a switch between
  // `?kind=connector` and unfiltered doesn't collide in the cache.
  search: (q: string, kind?: string, limit?: number) =>
    ["search", { q, kind: kind ?? null, limit: limit ?? null }] as const,

  // Batch C7 — Phase 5.5 tail.
  //   /v1/schemas/*         -> schema-registry-proxy
  //   /v1/subscriptions/*   -> northbound-webhooks
  //   /v1/mcp/policies      -> control-plane in-process (read-only)
  //   /v1/connectors/{id}/schedule -> BLOCKED-5.5
  // Every key is structured so partial invalidation stays cheap.
  schemaSubjects: () => ["schemas", "subjects"] as const,
  schemaVersions: (subject: string) =>
    ["schemas", "subject", subject, "versions"] as const,
  schemaVersion: (subject: string, version: number | "latest") =>
    ["schemas", "subject", subject, "version", version] as const,
  schemaConfig: (subject: string) =>
    ["schemas", "subject", subject, "config"] as const,
  subscriptions: (tenant_id?: string) =>
    (tenant_id ? ["subscriptions", { tenant_id }] : ["subscriptions"]) as const,
  subscription: (id: string) => ["subscriptions", id] as const,
  mcpPolicies: () => ["mcp", "policies"] as const,
  connectorSchedule: (id: string) => ["connectors", id, "schedule"] as const,

  // Pipeline plane (P6). The sink catalogue is tenant-independent, so it is
  // the one key here without `_t` folded in.
  sinkTypes: (filters?: Record<string, unknown>) =>
    ["sinks", "types", { ...(filters ?? {}) }] as const,
  // Rooted separately from `pipelines` on purpose: the catalogue is static and
  // tenant-independent, so a create/patch that invalidates ["pipelines"] must
  // not sweep it away too.
  pipelineTemplates: (filters?: Record<string, unknown>) =>
    ["pipeline-templates", { ...(filters ?? {}) }] as const,
  pipelines: (filters?: Record<string, unknown>) =>
    ["pipelines", { ...(filters ?? {}), _t: _t() }] as const,
  pipeline: (id: string) => ["pipelines", id] as const,
  pipelineRuns: (id: string, filters?: Record<string, unknown>) =>
    ["pipelines", id, "runs", { ...(filters ?? {}) }] as const,
  pipelineRun: (id: string, runId: string) =>
    ["pipelines", id, "runs", runId] as const,
};

// Small helper so every hook shares the same "options minus queryKey/fn" shape.
type QueryOverrides<T> = Omit<
  UseQueryOptions<T, ApiError, T>,
  "queryKey" | "queryFn"
>;

// ===========================================================================
// Tenants — page 1.2 tenant switcher.
// ===========================================================================

/** GET /v1/tenants — list every tenant the caller can see. */
export function useTenants(overrides?: QueryOverrides<Tenant[]>) {
  return useQuery<Tenant[], ApiError>({
    queryKey: qk.tenants(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/tenants", { schema: z.array(TenantSchema), signal }),
    staleTime: 60_000,
    ...overrides,
  });
}

// ===========================================================================
// System version — dashboard "connected to" chip.
// ===========================================================================

/** GET /v1/system/version — service + build metadata for the header chip. */
export function useSystemVersion(overrides?: QueryOverrides<Version>) {
  return useQuery<Version, ApiError>({
    queryKey: qk.version(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/system/version", { schema: VersionSchema, signal }),
    staleTime: 5 * 60_000,
    ...overrides,
  });
}

// ===========================================================================
// Connector packages ("types") — pages 2.1 catalog, 2.2 type detail.
// ===========================================================================

/** GET /v1/packages — catalog listing. */
export function useConnectorPackages(
  overrides?: QueryOverrides<ConnectorPackage[]>,
) {
  return useQuery<ConnectorPackage[], ApiError>({
    queryKey: qk.packages(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/packages", {
        schema: z.array(ConnectorPackageSchema),
        signal,
      }),
    staleTime: 60_000,
    ...overrides,
  });
}

/**
 * GET /v1/packages/{name}/versions — for the type-detail page.
 *
 * The package "core" fields (vendor, display_name) come from the list
 * endpoint via the query cache, so we don't ship a separate
 * `useConnectorPackage` hook until we grow a `/v1/packages/{name}`
 * endpoint on the server.
 */
export function useConnectorVersions(
  name: string,
  overrides?: QueryOverrides<ConnectorVersion[]>,
) {
  return useQuery<ConnectorVersion[], ApiError>({
    queryKey: qk.packageVersions(name),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/packages/${encodeURIComponent(name)}/versions`, {
        schema: z.array(ConnectorVersionSchema),
        signal,
      }),
    enabled: Boolean(name),
    ...overrides,
  });
}

// ===========================================================================
// Connector instances — pages 2.3 wizard, 2.4 list.
// ===========================================================================

export interface InstanceListParams {
  tenant_id?: string;
  package_name?: string;
  state?: "active" | "paused" | "disabled";
}

/** GET /v1/connectors — list configured instances. */
export function useConnectorInstances(
  params: InstanceListParams = {},
  overrides?: QueryOverrides<ConnectorInstance[]>,
) {
  return useQuery<ConnectorInstance[], ApiError>({
    queryKey: qk.instances(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/connectors", {
        query: params,
        schema: z.array(ConnectorInstanceSchema),
        signal,
      }),
    ...overrides,
  });
}

/** GET /v1/connectors/{id} — single instance for the detail view. */
export function useConnectorInstance(
  id: string,
  overrides?: QueryOverrides<ConnectorInstance>,
) {
  return useQuery<ConnectorInstance, ApiError>({
    queryKey: qk.instance(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}`, {
        schema: ConnectorInstanceSchema,
        signal,
      }),
    enabled: Boolean(id),
    ...overrides,
  });
}

export interface CreateInstanceBody {
  tenant_id: string;
  name: string;
  package_name: string;
  package_version: string;
  display_name?: string;
  default_capability?: string | null;
  config?: Record<string, unknown>;
}

/**
 * POST /v1/connectors — used by the create-connection wizard (2.3).
 * On success the instance list is invalidated so the caller can
 * navigate straight to `/connections` and see the row.
 */
export function useCreateConnectorInstance(
  overrides?: UseMutationOptions<
    ConnectorInstance,
    ApiError,
    CreateInstanceBody
  >,
) {
  const qc = useQueryClient();
  return useMutation<ConnectorInstance, ApiError, CreateInstanceBody>({
    mutationFn: (body) =>
      apiFetch("/v1/connectors", {
        method: "POST",
        body,
        schema: ConnectorInstanceSchema,
      }),
    onSuccess: (_data, _vars, _ctx) => {
      qc.invalidateQueries({ queryKey: ["connectors"] });
    },
    ...overrides,
  });
}

/**
 * POST /v1/connectors/{id}:validate — used by the wizard's validate step.
 *
 * Forwarded verbatim to the runtime plane; the return shape is
 * connector-specific so we surface it as a passthrough JSON object.
 * Errors bubble up as `ApiError` with the shared `ProblemDetail`
 * body — the wizard renders that inline.
 */
export function useValidateConnectorInstance(
  id: string,
  overrides?: UseMutationOptions<Record<string, unknown>, ApiError, void>,
) {
  return useMutation<Record<string, unknown>, ApiError, void>({
    mutationFn: () =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}:validate`, {
        method: "POST",
        schema: z.record(z.unknown()),
      }),
    ...overrides,
  });
}

/**
 * POST /v1/connectors/{id}:discover — used by the wizard's discover
 * step and by any "refresh catalog" affordance on the instance page.
 *
 * The response is the connector's discovered catalog (streams,
 * tables, endpoints, ...) — shape is connector-specific.
 */
export function useDiscoverConnectorInstance(
  id: string,
  overrides?: UseMutationOptions<Record<string, unknown>, ApiError, void>,
) {
  return useMutation<Record<string, unknown>, ApiError, void>({
    mutationFn: () =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}:discover`, {
        method: "POST",
        schema: z.record(z.unknown()),
      }),
    ...overrides,
  });
}

export interface ExecuteInstanceBody {
  capability?: string;
  input?: Record<string, unknown>;
  idempotency_key?: string;
}

/**
 * POST /v1/connectors/{id}:execute — used by the wizard's "Test now"
 * button and by run-manually affordances on the instance detail page.
 */
export function useExecuteConnectorInstance(
  id: string,
  overrides?: UseMutationOptions<ExecuteResult, ApiError, ExecuteInstanceBody>,
) {
  const qc = useQueryClient();
  return useMutation<ExecuteResult, ApiError, ExecuteInstanceBody>({
    mutationFn: (body) =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}:execute`, {
        method: "POST",
        body,
        schema: ExecuteResultSchema,
      }),
    onSuccess: () => {
      // A new run appears; make sure the runs list re-fetches.
      qc.invalidateQueries({ queryKey: ["runs"] });
    },
    ...overrides,
  });
}

// ===========================================================================
// Runs — pages 3.1 list, 3.2 detail.
// ===========================================================================

export interface RunListParams {
  tenant_id?: string;
  instance_id?: string;
  status?: string;
  cursor?: string;
  limit?: number;
}

/** GET /v1/runs — cursor-paginated runs list. */
export function useRuns(
  params: RunListParams = {},
  overrides?: QueryOverrides<RunPage>,
) {
  return useQuery<RunPage, ApiError>({
    queryKey: qk.runs(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/runs", { query: params, schema: RunPageSchema, signal }),
    ...overrides,
  });
}

/** GET /v1/runs/{id} — full run detail including input + records. */
export function useRun(id: string, overrides?: QueryOverrides<RunDetail>) {
  return useQuery<RunDetail, ApiError>({
    queryKey: qk.run(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/runs/${encodeURIComponent(id)}`, {
        schema: RunDetailSchema,
        signal,
      }),
    enabled: Boolean(id),
    ...overrides,
  });
}

// Note: the SSE stream at `/v1/runs/{id}/events` is consumed via the
// `useRunEvents` hook below (built on `EventSource`, not React Query).
// Each incoming frame is a full `Run` snapshot; the hook patches the
// `useRun(id)` cache on every message so the whole page stays in sync
// without prop-drilling. See §11.L2 row for 3.2 in
// docs/web-console/web-console-api-plan.md.

/** Connection state of a `useRunEvents` subscription. */
export type RunEventStreamState =
  | "idle" // no run id yet, or `enabled: false`
  | "connecting" // EventSource created; onopen not fired
  | "open" // stream open, receiving frames
  | "closed" // server ended the stream (terminal status, `gone`, or `timeout`)
  | "error" // transient network error — reconnect scheduled
  | "polling"; // gave up on SSE after too many failures; useRun polls

/** One recorded status transition, kept locally for the timeline. */
export interface RunStatusTransition {
  status: string;
  /** Wall-clock time the frame arrived at the client. */
  at: string;
}

export interface UseRunEventsResult {
  state: RunEventStreamState;
  /**
   * Every distinct status the stream has reported, in arrival order.
   * Duplicates (same status twice in a row) are collapsed. Populated
   * from the SSE stream only — the initial `useRun` cache load does
   * NOT seed this array, so it honestly reflects what we saw live.
   */
  transitions: RunStatusTransition[];
  /** Named SSE events other than `message`: `gone`, `timeout`. */
  lastNamedEvent: { name: string; data: string } | null;
  /**
   * How many *consecutive* SSE failures we've seen since the last
   * successful `onopen`. Reset to 0 on every open. When this reaches
   * `MAX_CONSECUTIVE_FAILURES` the hook gives up on the stream and
   * `state` flips to `"polling"`.
   */
  consecutiveFailures: number;
}

/**
 * Subscribe to `GET /v1/runs/{id}/events` for the lifetime of a
 * component. On every `message` frame we parse the payload against
 * `RunDetailSchema` (which is a superset of the on-wire `RunOut`) and
 * splice it into the `useRun(id)` cache, so any component consuming
 * `useRun` re-renders automatically. Named events (`gone`, `timeout`)
 * surface via `lastNamedEvent` so the route can render a banner.
 *
 * Reconnect policy — owned by `@/lib/sse/reconnect`:
 *
 *   • On any error the hook closes its own `EventSource` (so the
 *     browser's uncapped, unjittered auto-retry cannot double-schedule)
 *     and re-opens a fresh one after `nextDelayMs(failures)` — full
 *     jitter, capped at 5 s.
 *   • A successful `onopen` resets the failure counter.
 *   • After `MAX_CONSECUTIVE_FAILURES` (= 10) consecutive failures the
 *     hook gives up: `state` flips to `"polling"` and the runs page's
 *     `useRun(id)` query starts polling on a background refetch
 *     interval. This is a graceful downgrade, not a hard failure —
 *     the page still updates, just less snappily.
 *
 * The hook closes the EventSource on unmount and on `enabled` flipping
 * false. It also stops on any status the server treats as terminal —
 * matching `_TERMINAL` in `control_plane_api.routers.runs`.
 *
 * NOTE: `EventSource` cannot set custom headers, so the tenant/auth
 * headers `apiFetch` injects are NOT sent on this call. That is fine
 * for the current server (the runs router does not require them) but
 * will need a cookie-based auth story before we ship multi-tenant.
 */
export function useRunEvents(
  runId: string | null | undefined,
  options: { enabled?: boolean } = {},
): UseRunEventsResult {
  const { enabled = true } = options;
  const qc = useQueryClient();

  const [state, setState] = useState<RunEventStreamState>("idle");
  const [transitions, setTransitions] = useState<RunStatusTransition[]>([]);
  const [lastNamedEvent, setLastNamedEvent] = useState<{
    name: string;
    data: string;
  } | null>(null);
  const [consecutiveFailures, setConsecutiveFailures] = useState(0);

  // Ref-tracked so the message handler can collapse duplicate
  // statuses without re-subscribing on every state update.
  const lastStatusRef = useRef<string | null>(null);

  useEffect(() => {
    if (!runId || !enabled) {
      setState("idle");
      setConsecutiveFailures(0);
      return;
    }

    // Reset per-subscription local state so a route re-mount on a
    // different runId doesn't inherit stale transitions.
    setTransitions([]);
    setLastNamedEvent(null);
    lastStatusRef.current = null;
    setConsecutiveFailures(0);
    setState("connecting");

    // Everything below is torn down as a unit by the cleanup at the
    // bottom of the effect. `ended` short-circuits any late timer /
    // socket callback that raced the unmount.
    const url = `${API_BASE_URL}/v1/runs/${encodeURIComponent(runId)}/events`;
    let ended = false;
    let socket: EventSource | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let failures = 0;

    const cleanupSocket = () => {
      if (!socket) return;
      socket.onopen = null;
      socket.onmessage = null;
      socket.onerror = null;
      socket.close();
      socket = null;
    };

    const endStream = (final: RunEventStreamState) => {
      if (ended) return;
      ended = true;
      cleanupSocket();
      if (retryTimer !== null) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
      setState(final);
    };

    const scheduleReconnect = () => {
      if (ended) return;
      failures += 1;
      setConsecutiveFailures(failures);
      const delay = nextDelayMs(failures);
      if (delay === null || shouldFallBackToPolling(failures)) {
        // Give up on the stream; the route will notice `state ===
        // "polling"` and lean on the poll-refetch on `useRun`.
        endStream("polling");
        return;
      }
      setState("error");
      retryTimer = setTimeout(() => {
        retryTimer = null;
        if (ended) return;
        setState("connecting");
        connect();
      }, delay);
    };

    const connect = () => {
      if (ended) return;
      cleanupSocket();
      const es = new EventSource(url);
      socket = es;

      es.onopen = () => {
        if (ended) return;
        failures = 0;
        setConsecutiveFailures(0);
        setState("open");
      };

      es.onmessage = (ev: MessageEvent<string>) => {
        let parsed: unknown;
        try {
          parsed = JSON.parse(ev.data);
        } catch {
          // Malformed frame — server bug or a proxy chunking issue.
          // Swallow: the next well-formed frame will recover the UI.
          return;
        }
        const result = RunDetailSchema.partial({
          input: true,
          records: true,
        }).safeParse(parsed);
        if (!result.success) return;
        const snap = result.data;

        // Merge the snapshot into the useRun cache, preserving
        // `input` / `records` from the initial fetch (the SSE stream
        // does not carry them).
        qc.setQueryData<RunDetail | undefined>(qk.run(runId), (prev) => {
          const base: RunDetail = prev ?? {
            input: {},
            records: [],
            ...(snap as RunDetail),
          };
          return {
            ...base,
            ...snap,
            input: base.input,
            records: base.records,
          };
        });

        // Local transition log (dedup consecutive duplicates).
        const status = snap.status;
        if (status && status !== lastStatusRef.current) {
          lastStatusRef.current = status;
          setTransitions((prev) => [
            ...prev,
            { status, at: new Date().toISOString() },
          ]);
        }

        if (status && _TERMINAL_RUN_STATUSES.has(status)) {
          endStream("closed");
        }
      };

      const onNamed = (name: string) => (ev: MessageEvent<string>) => {
        setLastNamedEvent({ name, data: ev.data ?? "" });
        endStream("closed");
      };
      es.addEventListener("gone", onNamed("gone") as EventListener);
      es.addEventListener("timeout", onNamed("timeout") as EventListener);

      es.onerror = () => {
        if (ended) return;
        // Own the reconnect ourselves: closing the socket stops the
        // browser's uncapped built-in retry and lets us schedule with
        // jitter + a failure ceiling.
        cleanupSocket();
        scheduleReconnect();
      };
    };

    connect();

    return () => {
      ended = true;
      cleanupSocket();
      if (retryTimer !== null) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
    };
  }, [runId, enabled, qc]);

  return { state, transitions, lastNamedEvent, consecutiveFailures };
}

// Re-export the failure ceiling so route code can render a
// consistent "gave up after N tries" banner without duplicating
// the constant.
export { MAX_CONSECUTIVE_FAILURES };

// Terminal run statuses — mirrors `_TERMINAL` in
// services/control-plane-api/src/control_plane_api/routers/runs.py.
const _TERMINAL_RUN_STATUSES: ReadonlySet<string> = new Set([
  "succeeded",
  "failed",
  "cancelled",
]);

// ===========================================================================
// DLQ — page 7.1 (interim, audit-backed until Phase 5.5 is wired up).
// ===========================================================================

export interface DLQListParams {
  tenant?: string;
  connector?: string;
  status?: "pending" | "replayed" | "discarded";
}

/**
 * GET /v1/dlq — list DLQ entries. Server may return either a bare
 * array (current MVP) or a page envelope; accept both.
 */
export function useDLQ(
  params: DLQListParams = {},
  overrides?: QueryOverrides<DLQEntry[]>,
) {
  const responseSchema = z.union([
    z.array(DLQEntrySchema),
    z.object({ items: z.array(DLQEntrySchema) }).transform((v) => v.items),
  ]);
  return useQuery<DLQEntry[], ApiError>({
    queryKey: qk.dlq(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/dlq", { query: params, schema: responseSchema, signal }),
    ...overrides,
  });
}

/**
 * GET /v1/dlq/{id} — fetch one DLQ entry (page 7.2).
 *
 * Same shape as list rows (`DLQEntry`). The detail page renders
 * the full opaque `request` + `result` envelopes plus a replay
 * history, so we always round-trip to the server rather than
 * reading from the list cache — the list response may pre-date
 * a replay or discard.
 */
export function useDLQEntry(id: string, overrides?: QueryOverrides<DLQEntry>) {
  return useQuery<DLQEntry, ApiError>({
    queryKey: qk.dlqEntry(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/dlq/${encodeURIComponent(id)}`, {
        schema: DLQEntrySchema,
        signal,
      }),
    enabled: Boolean(id),
    ...overrides,
  });
}

/** POST /v1/dlq/{id}/replay — re-emit a poisoned envelope. */
export function useReplayDLQ(
  overrides?: UseMutationOptions<ReplayOutcome, ApiError, { id: string }>,
) {
  const qc = useQueryClient();
  return useMutation<ReplayOutcome, ApiError, { id: string }>({
    mutationFn: ({ id }) =>
      apiFetch(`/v1/dlq/${encodeURIComponent(id)}/replay`, {
        method: "POST",
        schema: ReplayOutcomeSchema,
      }),
    onSuccess: (_data, { id }) => {
      qc.invalidateQueries({ queryKey: ["dlq"] });
      qc.invalidateQueries({ queryKey: qk.dlqEntry(id) });
      qc.invalidateQueries({ queryKey: ["runs"] });
    },
    ...overrides,
  });
}

/**
 * POST /v1/dlq/{id}/discard — mark a DLQ entry as permanently discarded.
 *
 * The server returns the updated entry (mirrors `DLQEntry` on the
 * wire — same schema as list rows). Response is validated so the
 * component receives a fully-typed row.
 */
export function useDiscardDLQ(
  overrides?: UseMutationOptions<
    DLQEntry,
    ApiError,
    { id: string; reason?: string }
  >,
) {
  const qc = useQueryClient();
  return useMutation<DLQEntry, ApiError, { id: string; reason?: string }>({
    mutationFn: ({ id, reason }) =>
      apiFetch(`/v1/dlq/${encodeURIComponent(id)}/discard`, {
        method: "POST",
        body: reason ? { reason } : {},
        schema: DLQEntrySchema,
      }),
    onSuccess: (_data, { id }) => {
      qc.invalidateQueries({ queryKey: ["dlq"] });
      qc.invalidateQueries({ queryKey: qk.dlqEntry(id) });
    },
    ...overrides,
  });
}

// ===========================================================================
// Approvals — page 5.4 (interim).
// ===========================================================================

export interface ApprovalListParams {
  tenant?: string;
  /**
   * Lifecycle filter, named `state` because that is the query parameter the
   * approvals service reads (`pending` | `decided` | `channel_failed`). It was
   * previously sent as `status`, which the server ignored — so a filtered fetch
   * silently returned everything.
   */
  state?: string;
}

/** GET /v1/approvals — list open + historical approvals. */
export function useApprovals(
  params: ApprovalListParams = {},
  overrides?: QueryOverrides<Approval[]>,
) {
  const responseSchema = z.union([
    z.array(ApprovalSchema),
    z.object({ items: z.array(ApprovalSchema) }).transform((v) => v.items),
  ]);
  return useQuery<Approval[], ApiError>({
    queryKey: qk.approvals(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/approvals", {
        query: params,
        schema: responseSchema,
        signal,
      }),
    ...overrides,
  });
}

export interface DecideApprovalBody {
  id: string;
  outcome: "granted" | "denied";
  approver_subject: string;
  reason?: string;
}

/** POST /v1/approvals/{id}/decision — grant or deny a pending approval. */
export function useDecideApproval(
  overrides?: UseMutationOptions<
    ApprovalDecision,
    ApiError,
    DecideApprovalBody
  >,
) {
  const qc = useQueryClient();
  return useMutation<ApprovalDecision, ApiError, DecideApprovalBody>({
    mutationFn: ({ id, ...body }) =>
      apiFetch(`/v1/approvals/${encodeURIComponent(id)}/decision`, {
        method: "POST",
        body,
        schema: ApprovalDecisionSchema,
      }),
    // Refetch on failure as well as success. A 409 means someone (or the
    // sweeper) settled this request while the page was open, so the list on
    // screen is stale — leaving it alone strands the operator looking at a row
    // that will refuse every click.
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["approvals"] });
    },
    ...overrides,
  });
}

// ===========================================================================
// Alerts — page 7.5 active alerts on the dashboard.
// ===========================================================================

/**
 * GET /v1/alerts/active — currently firing alert rows.
 *
 * The control-plane returns HTTP 503 with `code: "alertmanager_not_configured"`
 * when `CF_CONTROL_ALERTMANAGER_URL` isn't set. That's an intentional
 * deployment signal ("no alerting configured"), not an outage — so we
 * skip retries and stop polling once we see it. Callers can identify
 * the state via `err.status === 503 && err.code === "alertmanager_not_configured"`
 * (or the exported `isAlertmanagerNotConfigured` helper) and render a
 * muted "not configured" affordance instead of a red error card.
 */
export function useAlertsActive(overrides?: QueryOverrides<Alert[]>) {
  const responseSchema = z.union([
    z.array(AlertSchema),
    z.object({ items: z.array(AlertSchema) }).transform((v) => v.items),
  ]);
  return useQuery<Alert[], ApiError>({
    queryKey: qk.alertsActive(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/alerts/active", { schema: responseSchema, signal }),
    // Alerts should feel live; keep the refresh cadence tight — but only
    // when Alertmanager is actually configured. Otherwise this hook
    // would hammer the 503 every 15s and clutter the browser console.
    refetchInterval: (query) =>
      isAlertmanagerNotConfigured(query.state.error) ? false : 15_000,
    retry: (failureCount, error) => {
      if (isAlertmanagerNotConfigured(error)) return false;
      return failureCount < 3;
    },
    ...overrides,
  });
}

// ===========================================================================
// Batch C5.7 — Alerts, silenced/suppressed view (row 7.6).
//
// The router does NOT expose a resolved-alert history endpoint —
// Alertmanager itself only retains currently-firing state (active +
// silenced + inhibited). `GET /v1/alerts` returns the full set; the
// server accepts `active`, `silenced`, `inhibited` toggles plus an
// optional `filter` matcher string, and forwards them to Alertmanager.
//
// This hook powers the "Silenced" tab on /alerts. Consumers pass
// `{active: false, silenced: true, inhibited: true}` and then filter
// client-side to rows where `status.state !== "active"` (i.e. rows
// Alertmanager reports as `suppressed`). The 503-not-configured gate
// mirrors `useAlertsActive` so both tabs render the same banner.
// ===========================================================================

export type AlertsListParams = {
  active?: boolean;
  silenced?: boolean;
  inhibited?: boolean;
  filter?: string;
};

export function useAlerts(
  params: AlertsListParams = {},
  overrides?: QueryOverrides<Alert[]>,
) {
  const responseSchema = z.union([
    z.array(AlertSchema),
    z.object({ items: z.array(AlertSchema) }).transform((v) => v.items),
  ]);
  return useQuery<Alert[], ApiError>({
    queryKey: qk.alerts(params as Record<string, unknown>),
    queryFn: ({ signal }) =>
      apiFetch("/v1/alerts", {
        query: params,
        schema: responseSchema,
        signal,
      }),
    // Silenced rows change on human timescales (operator toggles a
    // silence), so a slower cadence than the active tab is fine.
    refetchInterval: (query) =>
      isAlertmanagerNotConfigured(query.state.error) ? false : 30_000,
    retry: (failureCount, error) => {
      if (isAlertmanagerNotConfigured(error)) return false;
      return failureCount < 3;
    },
    ...overrides,
  });
}

/**
 * True when an `ApiError` (or any thrown value) is the control-plane's
 * intentional "Alertmanager not configured" 503. UI code branches on
 * this to show a muted config banner instead of a destructive error.
 */
export function isAlertmanagerNotConfigured(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const e = err as { status?: unknown; code?: unknown; detail?: unknown };
  if (e.status !== 503) return false;
  if (e.code === "alertmanager_not_configured") return true;
  return typeof e.detail === "string" && /alertmanager/i.test(e.detail);
}

// Re-export the primitive Run type for convenience: many routes will
// bind straight to a `Run` row without needing the whole page envelope.
export type { Run };

// ===========================================================================
// Batch C2 — daily-driver operator surface (P1).
//
// Pages this batch unblocks:
//   2.5 connections.$id.tsx        → useConnectorInstance (already exists)
//                                    + useConnectorHealth
//                                    + useConnectorCheckpoints
//                                    + usePatchConnectorInstance
//                                    + usePlanConnectorInstance
//                                    + useExecuteConnectorInstance (exists)
//   2.6 connections.$id.edit.tsx   → usePatchConnectorInstance
//                                    + useUpgradeConnectorInstance
//   2.7 teardown dialog on 2.5     → useTeardownConnectorInstance
//                                    + useDeleteConnectorInstance
//   3.3 plan-preview dialog on 2.5 → usePlanConnectorInstance
//   3.4 trigger-run dialog on 2.5  → useExecuteConnectorInstance (exists)
//   4.1 discover drawer            → useDiscoverConnectorInstance (exists)
//   5.1 secrets.tsx                → useSecretRefs, useCreateSecretRef
//   5.6 audit.tsx                  → useAudit
//  11.4 admin.system.tsx           → useSystemVersion (exists) + useDoctor
//
// Every mutation invalidates the caches it can plausibly dirty; see
// the "Design notes" at the top of this file.
// ===========================================================================

// ---------------------------------------------------------------------------
// Instance health / checkpoints — pages 2.5 / 2.6.
// ---------------------------------------------------------------------------

/**
 * GET /v1/connectors/{id}/health — health rollup for an instance.
 *
 * The server returns the runtime plane's health envelope verbatim
 * when configured, or a local {status, instance_id, state, checks}
 * shape when it isn't. Both are opaque records; the page renders a
 * badge + a raw-details expander.
 *
 * Polls every 15 s by default so the instance page can act as a
 * "watch this connection" surface. Callers can override via
 * `overrides.refetchInterval`.
 */
export function useConnectorHealth(
  id: string,
  overrides?: QueryOverrides<RuntimePassthrough>,
) {
  return useQuery<RuntimePassthrough, ApiError>({
    queryKey: qk.instanceHealth(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}/health`, {
        schema: RuntimePassthroughSchema,
        signal,
      }),
    enabled: Boolean(id),
    refetchInterval: 15_000,
    ...overrides,
  });
}

/** GET /v1/connectors/{id}/checkpoints — one row per capability. */
export function useConnectorCheckpoints(
  id: string,
  overrides?: QueryOverrides<Checkpoint[]>,
) {
  return useQuery<Checkpoint[], ApiError>({
    queryKey: qk.instanceCheckpoints(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}/checkpoints`, {
        schema: z.array(CheckpointSchema),
        signal,
      }),
    enabled: Boolean(id),
    ...overrides,
  });
}

// ---------------------------------------------------------------------------
// Instance mutations — pages 2.5 / 2.6 / 2.7.
// ---------------------------------------------------------------------------

/**
 * PATCH /v1/connectors/{id} — partial update of an instance.
 *
 * The server allows any subset of `display_name`, `default_capability`,
 * `config`, `state`. On success we invalidate the instance detail
 * cache **and** the list cache (state changes surface in filters).
 */
export function usePatchConnectorInstance(
  id: string,
  overrides?: UseMutationOptions<
    ConnectorInstance,
    ApiError,
    ConnectorInstanceUpdate
  >,
) {
  const qc = useQueryClient();
  return useMutation<ConnectorInstance, ApiError, ConnectorInstanceUpdate>({
    mutationFn: (body) =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body,
        schema: ConnectorInstanceSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.instance(id) });
      qc.invalidateQueries({ queryKey: ["connectors"] });
    },
    ...overrides,
  });
}

/**
 * POST /v1/connectors/{id}:upgrade?target_version=... — bump the
 * instance to a newer package version.
 *
 * `target_version` is a query param on the server, not a body. The
 * response is the updated `ConnectorInstance`.
 */
export function useUpgradeConnectorInstance(
  id: string,
  overrides?: UseMutationOptions<
    ConnectorInstance,
    ApiError,
    { target_version: string }
  >,
) {
  const qc = useQueryClient();
  return useMutation<ConnectorInstance, ApiError, { target_version: string }>({
    mutationFn: ({ target_version }) =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}:upgrade`, {
        method: "POST",
        query: { target_version },
        schema: ConnectorInstanceSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.instance(id) });
      qc.invalidateQueries({ queryKey: ["connectors"] });
    },
    ...overrides,
  });
}

/**
 * POST /v1/connectors/{id}:teardown — drain + delete.
 *
 * Distinct from `useDeleteConnectorInstance` below: teardown asks
 * the runtime plane to drain in-flight runs first (returns whatever
 * the runtime replied with under `upstream`). Delete is the hard,
 * row-level DELETE — use it only when the runtime has already
 * confirmed the connection is gone.
 */
export function useTeardownConnectorInstance(
  id: string,
  overrides?: UseMutationOptions<RuntimePassthrough, ApiError, void>,
) {
  const qc = useQueryClient();
  return useMutation<RuntimePassthrough, ApiError, void>({
    mutationFn: () =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}:teardown`, {
        method: "POST",
        schema: RuntimePassthroughSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.instance(id) });
      qc.invalidateQueries({ queryKey: ["connectors"] });
    },
    ...overrides,
  });
}

/**
 * DELETE /v1/connectors/{id} — remove the row.
 *
 * Server returns 204 No Content; hook resolves with `void`.
 */
export function useDeleteConnectorInstance(
  id: string,
  overrides?: UseMutationOptions<void, ApiError, void>,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, void>({
    mutationFn: async () => {
      await apiFetch(`/v1/connectors/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.instance(id) });
      qc.invalidateQueries({ queryKey: ["connectors"] });
    },
    ...overrides,
  });
}

/**
 * POST /v1/connectors/{id}:plan — dry-run plan for a capability.
 *
 * Body shape mirrors `useExecuteConnectorInstance`; the response is
 * a runtime-forwarded record and is rendered as raw JSON in the
 * plan-preview dialog (page 3.3).
 */
export function usePlanConnectorInstance(
  id: string,
  overrides?: UseMutationOptions<
    RuntimePassthrough,
    ApiError,
    ExecuteInstanceBody
  >,
) {
  return useMutation<RuntimePassthrough, ApiError, ExecuteInstanceBody>({
    mutationFn: (body) =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}:plan`, {
        method: "POST",
        body,
        schema: RuntimePassthroughSchema,
      }),
    ...overrides,
  });
}

// ---------------------------------------------------------------------------
// Secret refs — page 5.1, plus the wizard's autocomplete backfill.
// ---------------------------------------------------------------------------

/** GET /v1/secrets/refs?tenant_id=... — metadata only, never values. */
export function useSecretRefs(
  params: { tenant_id?: string } = {},
  overrides?: QueryOverrides<SecretRef[]>,
) {
  return useQuery<SecretRef[], ApiError>({
    queryKey: qk.secretRefs(params.tenant_id),
    queryFn: ({ signal }) =>
      apiFetch("/v1/secrets/refs", {
        query: params,
        schema: z.array(SecretRefSchema),
        signal,
      }),
    ...overrides,
  });
}

/** POST /v1/secrets/refs — register a new (tenant, alias, vault URI). */
export function useCreateSecretRef(
  overrides?: UseMutationOptions<SecretRef, ApiError, SecretRefCreate>,
) {
  const qc = useQueryClient();
  return useMutation<SecretRef, ApiError, SecretRefCreate>({
    mutationFn: (body) =>
      apiFetch("/v1/secrets/refs", {
        method: "POST",
        body,
        schema: SecretRefSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["secrets", "refs"] });
    },
    ...overrides,
  });
}

export interface StoreSecretMaterialBody {
  tenant_id: string;
  connector: string;
  connection: string;
  /** Field name -> plaintext credential. Sent once, never held. */
  values: Record<string, string>;
  register_refs?: boolean;
}

/**
 * POST /v1/secrets/material — hand credentials to the control plane so it
 * writes them into Vault and hands back `vault://` refs.
 *
 * This is the only call in the console that carries a secret value, and it
 * carries it exactly once: the response contains refs only, and nothing is
 * cached. The create-connection wizard uses it so operators never have to
 * learn Vault paths — see `connections_.new.tsx`.
 *
 * A 503 with `code: "vault_not_configured"` means the deployment hasn't
 * wired `CF_CONTROL_VAULT_URL`; a 401 means it has no token to write with.
 * Both are deployment states, not user errors — the wizard falls back to
 * asking for a `vault://` reference instead.
 */
export function useStoreSecretMaterial(
  overrides?: UseMutationOptions<
    SecretMaterial,
    ApiError,
    StoreSecretMaterialBody
  >,
) {
  const qc = useQueryClient();
  return useMutation<SecretMaterial, ApiError, StoreSecretMaterialBody>({
    mutationFn: (body) =>
      apiFetch("/v1/secrets/material", {
        method: "POST",
        body,
        schema: SecretMaterialSchema,
      }),
    onSuccess: () => {
      // The write registers refs, so the secrets list is now stale.
      qc.invalidateQueries({ queryKey: ["secrets", "refs"] });
    },
    ...overrides,
  });
}

/** True when the deployment can't store credentials on the user's behalf. */
export function isVaultWriteUnavailable(err: ApiError | null): boolean {
  if (!err) return false;
  return err.status === 503 || err.status === 401;
}

// ---------------------------------------------------------------------------
// Audit — page 5.6.
// ---------------------------------------------------------------------------

export interface AuditListParams {
  tenant_id?: string;
  actor?: string;
  action?: string;
  resource_type?: string;
  cursor?: string;
  limit?: number;
}

/**
 * GET /v1/audit — cursor-paginated audit log (newest first).
 *
 * The server ANDs every filter. Pagination cursors are opaque
 * (currently the ISO timestamp of the oldest row on the previous
 * page); pass `next_cursor` back verbatim to fetch the next page.
 */
export function useAudit(
  params: AuditListParams = {},
  overrides?: QueryOverrides<AuditPage>,
) {
  return useQuery<AuditPage, ApiError>({
    queryKey: qk.audit(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/audit", {
        query: params,
        schema: AuditPageSchema,
        signal,
      }),
    ...overrides,
  });
}

// ---------------------------------------------------------------------------
// Doctor — page 11.4.
// ---------------------------------------------------------------------------

/**
 * GET /v1/system/doctor — aggregate health of the control plane
 * itself (repository, artifact dir, proxy targets, graduation store,
 * signature verifier). Independent of `useConnectorHealth`, which
 * checks a single connector instance.
 *
 * Polls every 30 s so the admin page has a live indicator without
 * hammering the endpoint.
 */
export function useDoctor(overrides?: QueryOverrides<DoctorReport>) {
  return useQuery<DoctorReport, ApiError>({
    queryKey: qk.doctor(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/system/doctor", { schema: DoctorReportSchema, signal }),
    refetchInterval: 30_000,
    ...overrides,
  });
}

// ===========================================================================
// Batch C4 \u2014 governance + admin.
//
// Grouped by resource. Every mutation invalidates the narrowest key(s)
// it dirties (same rule as C2). Reads that already have a hook \u2014
// `useTenants`, `useConnectorPackages`, `useConnectorVersions`,
// `useDoctor` \u2014 are reused as-is by the C4.2\u2013C4.7 routes.
// ===========================================================================

// -------- Tenants ----------------------------------------------------------

/** GET /v1/tenants/{id} \u2014 one tenant (used by admin.tenants row drilldown). */
export function useTenant(id: string, overrides?: QueryOverrides<Tenant>) {
  return useQuery<Tenant, ApiError>({
    queryKey: qk.tenant(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/tenants/${encodeURIComponent(id)}`, {
        schema: TenantSchema,
        signal,
      }),
    enabled: !!id,
    staleTime: 60_000,
    ...overrides,
  });
}

/** POST /v1/tenants \u2014 create a new tenant (admin only). */
export function useCreateTenant(
  overrides?: UseMutationOptions<Tenant, ApiError, TenantCreate>,
) {
  const qc = useQueryClient();
  return useMutation<Tenant, ApiError, TenantCreate>({
    mutationFn: (body) =>
      apiFetch("/v1/tenants", {
        method: "POST",
        body,
        schema: TenantSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.tenants() });
    },
    ...overrides,
  });
}

// -------- Settings ---------------------------------------------------------

/**
 * GET /v1/settings \u2014 platform settings, optionally filtered by scope.
 *
 * Secret-shaped keys (suffix `_password`, `_token`, `_secret`, `_key`)
 * come back with `value == "***"` \u2014 the server masks; the UI just
 * displays whatever it receives.
 */
export function useSettings(
  params: { scope?: string } = {},
  overrides?: QueryOverrides<Setting[]>,
) {
  return useQuery<Setting[], ApiError>({
    queryKey: qk.settings(params.scope),
    queryFn: ({ signal }) =>
      apiFetch("/v1/settings", {
        query: params,
        schema: z.array(SettingSchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/** PUT /v1/settings/{scope}/{key} \u2014 upsert one setting. */
export function useSetSetting(
  overrides?: UseMutationOptions<
    Setting,
    ApiError,
    { scope: string; key: string; body: SettingUpsert }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    Setting,
    ApiError,
    { scope: string; key: string; body: SettingUpsert }
  >({
    mutationFn: ({ scope, key, body }) =>
      apiFetch(
        `/v1/settings/${encodeURIComponent(scope)}/${encodeURIComponent(key)}`,
        { method: "PUT", body, schema: SettingSchema },
      ),
    onSuccess: (_data, { scope, key }) => {
      qc.invalidateQueries({ queryKey: qk.setting(scope, key) });
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
    ...overrides,
  });
}

/** DELETE /v1/settings/{scope}/{key} \u2014 remove one setting. */
export function useDeleteSetting(
  overrides?: UseMutationOptions<
    void,
    ApiError,
    { scope: string; key: string }
  >,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, { scope: string; key: string }>({
    mutationFn: async ({ scope, key }) => {
      await apiFetch(
        `/v1/settings/${encodeURIComponent(scope)}/${encodeURIComponent(key)}`,
        { method: "DELETE" },
      );
    },
    onSuccess: (_v, { scope, key }) => {
      qc.invalidateQueries({ queryKey: qk.setting(scope, key) });
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
    ...overrides,
  });
}

// -------- Package lifecycle + upload --------------------------------------

/**
 * POST /v1/packages/{name}/versions/{version}/lifecycle \u2014 move a version
 * along the state machine (DRAFT \u2192 VERIFIED \u2192 PUBLISHED \u2192 DEPRECATED
 * \u2192 RETIRED, with the VERIFIED \u2192 DRAFT rewind). Backfills A.2 on
 * the connector detail page.
 */
export function useLifecyclePackage(
  overrides?: UseMutationOptions<
    LifecycleTransitionOut,
    ApiError,
    { name: string; version: string; body: LifecycleTransitionIn }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    LifecycleTransitionOut,
    ApiError,
    { name: string; version: string; body: LifecycleTransitionIn }
  >({
    mutationFn: ({ name, version, body }) =>
      apiFetch(
        `/v1/packages/${encodeURIComponent(name)}/versions/${encodeURIComponent(version)}/lifecycle`,
        {
          method: "POST",
          body,
          schema: LifecycleTransitionOutSchema,
        },
      ),
    onSuccess: (_data, { name }) => {
      qc.invalidateQueries({ queryKey: qk.package(name) });
      qc.invalidateQueries({ queryKey: qk.packageVersions(name) });
      qc.invalidateQueries({ queryKey: qk.packages() });
    },
    ...overrides,
  });
}

/**
 * POST /v1/packages \u2014 JSON dry-run publish of a manifest. The
 * multipart wheel-upload path is deliberately NOT wrapped here \u2014
 * that flow is CLI-first (`cf pkg publish`) and the console only
 * offers the manifest-only preview.
 *
 * `body` is the raw `PackageUpload` JSON (`{ manifest: {...} }`);
 * shape is server-validated and we return whatever the server sends
 * as an opaque record so this stays useful when the wire shape
 * grows fields.
 */
export function usePublishPackage(
  overrides?: UseMutationOptions<
    Record<string, unknown>,
    ApiError,
    Record<string, unknown>
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    Record<string, unknown>,
    ApiError,
    Record<string, unknown>
  >({
    mutationFn: (body) =>
      apiFetch("/v1/packages", {
        method: "POST",
        body,
        schema: RuntimePassthroughSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.packages() });
    },
    ...overrides,
  });
}

// -------- Waves ------------------------------------------------------------

/**
 * GET /v1/waves \u2014 aggregate view over the graduation store + ring
 * roster. Optional `package` / `capability` filter.
 */
export function useWaves(
  params: { package?: string; capability?: string } = {},
  overrides?: QueryOverrides<WaveSummary[]>,
) {
  return useQuery<WaveSummary[], ApiError>({
    queryKey: qk.waves(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/waves", {
        query: params,
        schema: z.array(WaveSummarySchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/** GET /v1/waves/{graduation_id} \u2014 one wave record + fan-out count. */
export function useWave(id: string, overrides?: QueryOverrides<WaveSummary>) {
  return useQuery<WaveSummary, ApiError>({
    queryKey: qk.wave(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/waves/${encodeURIComponent(id)}`, {
        schema: WaveSummarySchema,
        signal,
      }),
    enabled: !!id,
    staleTime: 30_000,
    ...overrides,
  });
}

// -------- Graduation reads + mutations ------------------------------------

/**
 * GET /v1/graduation/latest/{package}/{capability} \u2014 latest APPROVED
 * record. The server returns `null` when nothing is graduated yet,
 * so the hook's data type is `GraduationRecord | null`.
 */
export function useGraduationLatest(
  pkg: string,
  cap: string,
  overrides?: QueryOverrides<GraduationRecord | null>,
) {
  return useQuery<GraduationRecord | null, ApiError>({
    queryKey: qk.graduationLatest(pkg, cap),
    queryFn: ({ signal }) =>
      apiFetch(
        `/v1/graduation/latest/${encodeURIComponent(pkg)}/${encodeURIComponent(cap)}`,
        {
          // The endpoint responds `null` when nothing is graduated yet.
          schema: GraduationRecordSchema.nullable(),
          signal,
        },
      ),
    enabled: !!pkg && !!cap,
    staleTime: 30_000,
    ...overrides,
  });
}

/** GET /v1/graduation/by-package/{package} \u2014 every record for a package. */
export function useGraduationByPackage(
  pkg: string,
  overrides?: QueryOverrides<GraduationRecord[]>,
) {
  return useQuery<GraduationRecord[], ApiError>({
    queryKey: qk.graduationByPackage(pkg),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/graduation/by-package/${encodeURIComponent(pkg)}`, {
        schema: z.array(GraduationRecordSchema),
        signal,
      }),
    enabled: !!pkg,
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * Shared invalidation for the four graduation mutations. They all
 * touch the same records, so a single helper keeps invalidations
 * consistent. Wave lists include per-record fan-out counts, so
 * `qk.waves()` is included too.
 */
function _invalidateGraduation(
  qc: ReturnType<typeof useQueryClient>,
  record: GraduationRecord,
) {
  qc.invalidateQueries({ queryKey: qk.wave(record.id) });
  qc.invalidateQueries({ queryKey: ["waves"] });
  qc.invalidateQueries({
    queryKey: qk.graduationLatest(record.package, record.capability),
  });
  qc.invalidateQueries({
    queryKey: qk.graduationByPackage(record.package),
  });
}

/**
 * POST /v1/graduation/propose \u2014 register a proposal + pre-compute
 * the verdict. The payload wraps a `WaveScorecard` (opaque here \u2014
 * shaped and validated on the server; the console does not yet mint
 * scorecards, so this hook is included for completeness only).
 */
export function useProposeGraduation(
  overrides?: UseMutationOptions<
    { record: GraduationRecord; verdict: Record<string, unknown> },
    ApiError,
    Record<string, unknown>
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    { record: GraduationRecord; verdict: Record<string, unknown> },
    ApiError,
    Record<string, unknown>
  >({
    mutationFn: (body) =>
      apiFetch("/v1/graduation/propose", {
        method: "POST",
        body,
        // Server returns `{ record, verdict }`; the record is the
        // typed part, verdict shape is opaque here so a downstream
        // renderer can pretty-print it verbatim.
        schema: z.object({
          record: GraduationRecordSchema,
          verdict: z.record(z.unknown()),
        }),
      }),
    onSuccess: ({ record }) => _invalidateGraduation(qc, record),
    ...overrides,
  });
}

/** POST /v1/graduation/{id}/apply \u2014 approve a proposal. */
export function useApplyGraduation(
  overrides?: UseMutationOptions<
    GraduationRecord,
    ApiError,
    { id: string; body: GraduationDecisionRequest }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    GraduationRecord,
    ApiError,
    { id: string; body: GraduationDecisionRequest }
  >({
    mutationFn: ({ id, body }) =>
      apiFetch(`/v1/graduation/${encodeURIComponent(id)}/apply`, {
        method: "POST",
        body,
        schema: GraduationRecordSchema,
      }),
    onSuccess: (rec) => _invalidateGraduation(qc, rec),
    ...overrides,
  });
}

/** POST /v1/graduation/{id}/reject \u2014 reject with operator reasons. */
export function useRejectGraduation(
  overrides?: UseMutationOptions<
    GraduationRecord,
    ApiError,
    { id: string; body: GraduationDecisionRequest }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    GraduationRecord,
    ApiError,
    { id: string; body: GraduationDecisionRequest }
  >({
    mutationFn: ({ id, body }) =>
      apiFetch(`/v1/graduation/${encodeURIComponent(id)}/reject`, {
        method: "POST",
        body,
        schema: GraduationRecordSchema,
      }),
    onSuccess: (rec) => _invalidateGraduation(qc, rec),
    ...overrides,
  });
}

/**
 * POST /v1/graduation/{id}/rollback \u2014 reverse a previously-APPROVED
 * record. After success the wheel gate treats the capability as
 * not-graduated for its target wave.
 */
export function useRollbackGraduation(
  overrides?: UseMutationOptions<
    GraduationRecord,
    ApiError,
    { id: string; body: GraduationDecisionRequest }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    GraduationRecord,
    ApiError,
    { id: string; body: GraduationDecisionRequest }
  >({
    mutationFn: ({ id, body }) =>
      apiFetch(`/v1/graduation/${encodeURIComponent(id)}/rollback`, {
        method: "POST",
        body,
        schema: GraduationRecordSchema,
      }),
    onSuccess: (rec) => _invalidateGraduation(qc, rec),
    ...overrides,
  });
}

// -------- Personal access tokens ------------------------------------------

/** GET /v1/pats \u2014 list PATs (metadata only; plaintext is never returned). */
export function usePATs(
  params: { tenant_id?: string } = {},
  overrides?: QueryOverrides<PAT[]>,
) {
  return useQuery<PAT[], ApiError>({
    queryKey: qk.pats(params.tenant_id),
    queryFn: ({ signal }) =>
      apiFetch("/v1/pats", {
        query: params,
        schema: z.array(PATSchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/** GET /v1/pats/{id} \u2014 one PAT's metadata. */
export function usePAT(id: string, overrides?: QueryOverrides<PAT>) {
  return useQuery<PAT, ApiError>({
    queryKey: qk.pat(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/pats/${encodeURIComponent(id)}`, {
        schema: PATSchema,
        signal,
      }),
    enabled: !!id,
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * POST /v1/pats \u2014 issue a new PAT. The response is the only place
 * the plaintext token appears; callers must render it once and then
 * fall back to the masked list row.
 */
export function useCreatePAT(
  overrides?: UseMutationOptions<PATIssued, ApiError, PATCreate>,
) {
  const qc = useQueryClient();
  return useMutation<PATIssued, ApiError, PATCreate>({
    mutationFn: (body) =>
      apiFetch("/v1/pats", {
        method: "POST",
        body,
        schema: PATIssuedSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["pats"] });
    },
    ...overrides,
  });
}

/** POST /v1/pats/{id}:revoke \u2014 idempotent revoke. */
export function useRevokePAT(
  overrides?: UseMutationOptions<PAT, ApiError, string>,
) {
  const qc = useQueryClient();
  return useMutation<PAT, ApiError, string>({
    mutationFn: (id) =>
      apiFetch(`/v1/pats/${encodeURIComponent(id)}:revoke`, {
        method: "POST",
        schema: PATSchema,
      }),
    onSuccess: (pat) => {
      qc.invalidateQueries({ queryKey: qk.pat(pat.id) });
      qc.invalidateQueries({ queryKey: ["pats"] });
    },
    ...overrides,
  });
}

// ===========================================================================
// Batch C5 \u2014 policy bundles (row 11.7 admin.policies.tsx).
//
// Five hooks over the `/v1/policies/*` router. `usePolicyBundles` and
// `usePolicyBundle` are reads; `useUpsertPolicyBundle` /
// `useDeletePolicyBundle` are writes that narrowly invalidate the
// affected key(s); `useEvaluatePolicy` is a dry-run POST that never
// writes to the query cache (the response is transient dialog state).
//
// Tenant scoping. Bundles live in one of two scopes: tenant-scoped
// (tenant_id set) or global (tenant_id null, usable as fallback for
// every tenant). The gateway routes on `tenant_id` in the body / query
// string, not the URL path, so the query keys stay flat.
// ===========================================================================

/**
 * GET /v1/policies/bundles \u2014 list bundles.
 *
 * Filters:
 *   - tenant_id: restrict to one tenant's bundles (server-side).
 *   - include_global: include the global fallback bundles alongside
 *     the tenant-scoped ones. Defaults to true on the server; we
 *     surface it here so the admin UI can toggle the mixed view.
 */
export function usePolicyBundles(
  filters: { tenant_id?: string; include_global?: boolean } = {},
  overrides?: QueryOverrides<PolicyBundle[]>,
) {
  return useQuery<PolicyBundle[], ApiError>({
    queryKey: qk.policyBundles(filters),
    queryFn: ({ signal }) =>
      apiFetch("/v1/policies/bundles", {
        query: filters,
        schema: z.array(PolicyBundleSchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/** GET /v1/policies/bundles/{name} \u2014 read one bundle by (name, tenant?). */
export function usePolicyBundle(
  name: string,
  params: { tenant_id?: string } = {},
  overrides?: QueryOverrides<PolicyBundle>,
) {
  return useQuery<PolicyBundle, ApiError>({
    queryKey: qk.policyBundle(name, params.tenant_id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/policies/bundles/${encodeURIComponent(name)}`, {
        query: params,
        schema: PolicyBundleSchema,
        signal,
      }),
    enabled: !!name,
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * PUT /v1/policies/bundles/{name} \u2014 create or replace a bundle.
 *
 * The server re-compiles the Rego source and rejects malformed source
 * with a 400 that reads back through `ApiError.detail`; callers should
 * render `mutation.error?.detail` inline near the source editor.
 *
 * Invalidates the affected bundle key + the list (bundles are cheap;
 * a single-row invalidation isn't worth the extra state to track).
 */
export function useUpsertPolicyBundle(
  overrides?: UseMutationOptions<
    PolicyBundle,
    ApiError,
    { name: string; body: PolicyBundleUpsert }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    PolicyBundle,
    ApiError,
    { name: string; body: PolicyBundleUpsert }
  >({
    mutationFn: ({ name, body }) =>
      apiFetch(`/v1/policies/bundles/${encodeURIComponent(name)}`, {
        method: "PUT",
        body,
        schema: PolicyBundleSchema,
      }),
    onSuccess: (bundle) => {
      qc.invalidateQueries({
        queryKey: qk.policyBundle(
          // The server sets `id = resolve_bundle_id(tenant_id, name)`
          // but preserves `tenant_id` verbatim, so we can invalidate
          // by (name-from-id, tenant_id). Names never contain `::` so
          // the split is unambiguous.
          bundleName(bundle),
          bundle.tenant_id ?? undefined,
        ),
      });
      qc.invalidateQueries({ queryKey: ["policies", "bundles"] });
    },
    ...overrides,
  });
}

/** DELETE /v1/policies/bundles/{name} \u2014 idempotent-ish delete (404 on unknown). */
export function useDeletePolicyBundle(
  overrides?: UseMutationOptions<
    void,
    ApiError,
    { name: string; tenant_id?: string }
  >,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, { name: string; tenant_id?: string }>({
    mutationFn: async ({ name, tenant_id }) => {
      await apiFetch(`/v1/policies/bundles/${encodeURIComponent(name)}`, {
        method: "DELETE",
        query: tenant_id ? { tenant_id } : undefined,
      });
    },
    onSuccess: (_v, { name, tenant_id }) => {
      qc.invalidateQueries({ queryKey: qk.policyBundle(name, tenant_id) });
      qc.invalidateQueries({ queryKey: ["policies", "bundles"] });
    },
    ...overrides,
  });
}

/**
 * POST /v1/policies/evaluate \u2014 dry-run a decision request.
 *
 * This is a mutation (not a query) because callers submit it on
 * demand from a dialog, and the response should never be cached
 * across dialog opens. When `body.bundle` is set the request is
 * routed to the tenant-scoped cf-policy engine (with global
 * fallback); otherwise it falls back to the legacy OPA client.
 */
export function useEvaluatePolicy(
  overrides?: UseMutationOptions<
    PolicyEvaluateResponse,
    ApiError,
    PolicyEvaluateRequest
  >,
) {
  return useMutation<PolicyEvaluateResponse, ApiError, PolicyEvaluateRequest>({
    mutationFn: (body) =>
      apiFetch("/v1/policies/evaluate", {
        method: "POST",
        body,
        schema: PolicyEvaluateResponseSchema,
      }),
    ...overrides,
  });
}

// The server's `bundle.id` is `resolve_bundle_id(tenant_id, name)`:
// global bundles have `id === name`, tenant-scoped bundles have
// `id === "${tenant_id}::${name}"`. We invalidate keyed by the human
// `name`, not the composite id, so a caller who opened the detail
// page with just the name still sees a fresh row after an upsert.
function bundleName(bundle: PolicyBundle): string {
  const idx = bundle.id.indexOf("::");
  return idx === -1 ? bundle.id : bundle.id.slice(idx + 2);
}

// ===========================================================================
// Batch C5 — tenant quotas (row 11.2 admin.quotas.tsx).
//
// Five hooks over the `/v1/tenants/{tenant_id}/quota[/{connector}]`
// router. One read returning a `TenantQuotaSnapshot` (default row +
// per-connector override map), four writes: set/delete the default,
// set/delete a per-connector override. Every mutation invalidates the
// same narrow key — the whole tenant snapshot — because the router
// atomically re-derives the snapshot from the underlying registry and
// there's no separate cached row to update.
//
// Tenant scoping. Quotas are per-tenant: the tenant_id lives in the
// URL path, not a header, so the caller passes it explicitly. Same
// pattern as `useTenant(id)` in Batch C4.
// ===========================================================================

/** GET /v1/tenants/{tenant_id}/quota — read the tenant's quota snapshot. */
export function useTenantQuota(
  tenant_id: string,
  overrides?: QueryOverrides<TenantQuotaSnapshot>,
) {
  return useQuery<TenantQuotaSnapshot, ApiError>({
    queryKey: qk.tenantQuota(tenant_id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/tenants/${encodeURIComponent(tenant_id)}/quota`, {
        schema: TenantQuotaSnapshotSchema,
        signal,
      }),
    enabled: !!tenant_id,
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * PUT /v1/tenants/{tenant_id}/quota — upsert the tenant-wide default.
 * Server also appends an audit row (`quota.set`, scope=default).
 */
export function useSetTenantDefaultQuota(
  overrides?: UseMutationOptions<
    Quota,
    ApiError,
    { tenant_id: string; body: QuotaUpsert }
  >,
) {
  const qc = useQueryClient();
  return useMutation<Quota, ApiError, { tenant_id: string; body: QuotaUpsert }>(
    {
      mutationFn: ({ tenant_id, body }) =>
        apiFetch(`/v1/tenants/${encodeURIComponent(tenant_id)}/quota`, {
          method: "PUT",
          body,
          schema: QuotaSchema,
        }),
      onSuccess: (_v, { tenant_id }) => {
        qc.invalidateQueries({ queryKey: qk.tenantQuota(tenant_id) });
      },
      ...overrides,
    },
  );
}

/**
 * DELETE /v1/tenants/{tenant_id}/quota — clear the tenant-wide default.
 * Returns 204 on success, 404 if no default was set — the caller should
 * treat 404 as "already gone" only if it explicitly wants that behaviour.
 */
export function useDeleteTenantDefaultQuota(
  overrides?: UseMutationOptions<void, ApiError, { tenant_id: string }>,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, { tenant_id: string }>({
    mutationFn: async ({ tenant_id }) => {
      await apiFetch(`/v1/tenants/${encodeURIComponent(tenant_id)}/quota`, {
        method: "DELETE",
      });
    },
    onSuccess: (_v, { tenant_id }) => {
      qc.invalidateQueries({ queryKey: qk.tenantQuota(tenant_id) });
    },
    ...overrides,
  });
}

/**
 * PUT /v1/tenants/{tenant_id}/quota/{connector} — upsert a per-connector
 * override that wins over the tenant default for that connector only.
 */
export function useSetConnectorQuotaOverride(
  overrides?: UseMutationOptions<
    Quota,
    ApiError,
    { tenant_id: string; connector: string; body: QuotaUpsert }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    Quota,
    ApiError,
    { tenant_id: string; connector: string; body: QuotaUpsert }
  >({
    mutationFn: ({ tenant_id, connector, body }) =>
      apiFetch(
        `/v1/tenants/${encodeURIComponent(tenant_id)}/quota/${encodeURIComponent(
          connector,
        )}`,
        {
          method: "PUT",
          body,
          schema: QuotaSchema,
        },
      ),
    onSuccess: (_v, { tenant_id }) => {
      qc.invalidateQueries({ queryKey: qk.tenantQuota(tenant_id) });
    },
    ...overrides,
  });
}

/** DELETE /v1/tenants/{tenant_id}/quota/{connector} — remove one override. */
export function useDeleteConnectorQuotaOverride(
  overrides?: UseMutationOptions<
    void,
    ApiError,
    { tenant_id: string; connector: string }
  >,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, { tenant_id: string; connector: string }>({
    mutationFn: async ({ tenant_id, connector }) => {
      await apiFetch(
        `/v1/tenants/${encodeURIComponent(tenant_id)}/quota/${encodeURIComponent(
          connector,
        )}`,
        { method: "DELETE" },
      );
    },
    onSuccess: (_v, { tenant_id }) => {
      qc.invalidateQueries({ queryKey: qk.tenantQuota(tenant_id) });
    },
    ...overrides,
  });
}

// ===========================================================================
// Batch C5 — starter-template catalogue (row 11.5, tab on 2.1).
// ===========================================================================

/**
 * GET /v1/templates — starter cookiecutter catalogue.
 *
 * Static, tenant-independent list produced by the control plane from
 * `cf_cli.templates.iter_templates()`. The console renders it as a
 * "Templates" tab on the connectors catalog page (Web_page.md §2.1)
 * so operators can see the same starter list the CLI's
 * `cf new --list-templates` shows, and copy each `cf new` invocation
 * with variables pre-filled.
 *
 * Cached for 5 minutes: the list only changes when a new template is
 * added to `tools/cf/src/cf_cli/_templates/` and the control plane
 * restarts, so a long stale window is safe and keeps the tab-switch
 * feeling instant.
 */
export function useTemplates(overrides?: QueryOverrides<Template[]>) {
  return useQuery<Template[], ApiError>({
    queryKey: qk.templates(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/templates", { schema: z.array(TemplateSchema), signal }),
    staleTime: 5 * 60_000,
    ...overrides,
  });
}

// ===========================================================================
// Batch C5 — MCP server registry (row 9.1, `mcp-servers.tsx`).
//
// The MCP admin router (services/control-plane-api/src/control_plane_api/
// routers/mcp_admin.py) exposes an in-memory registry of external MCP
// servers the platform brokers for. This slice ships the three hooks
// the "MCP servers" console page needs:
//
//   - GET    /v1/mcp/servers         → useMcpServers
//   - POST   /v1/mcp/servers         → useRegisterMcpServer
//   - DELETE /v1/mcp/servers/{id}    → useDeregisterMcpServer
//
// Tools list + invocation feed (rows 9.2 / 9.3) live behind
// `/v1/mcp/tools?server=` and `/v1/mcp/invocations`; those hooks land
// with their own slices so the invalidation surface for this one stays
// small.
//
// Every mutation invalidates `qk.mcpServers()` — the whole list — because
// the server assigns the `id`/`created_at` and enforces the unique-name
// constraint, so re-reading is the only way to keep the UI honest.
// ===========================================================================

/**
 * GET /v1/mcp/servers — list registered MCP servers.
 *
 * The registry is in-memory and single-node today (Phase C convention;
 * see the router docstring). A 30 s stale window keeps the page snappy
 * while still catching CLI-side registrations within a tab-switch.
 */
export function useMcpServers(overrides?: QueryOverrides<McpServer[]>) {
  return useQuery<McpServer[], ApiError>({
    queryKey: qk.mcpServers(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/mcp/servers", {
        schema: z.array(McpServerSchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * POST /v1/mcp/servers — register an MCP server.
 *
 * Server responds 201 with the persisted `McpServerOut` (id +
 * created_at populated). 409 on duplicate `name`; the page surfaces
 * that error inline via the shared `ApiError` shape.
 */
export function useRegisterMcpServer(
  overrides?: UseMutationOptions<McpServer, ApiError, McpServerCreate>,
) {
  const qc = useQueryClient();
  return useMutation<McpServer, ApiError, McpServerCreate>({
    mutationFn: (body) =>
      apiFetch("/v1/mcp/servers", {
        method: "POST",
        body,
        schema: McpServerSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.mcpServers() });
    },
    ...overrides,
  });
}

/**
 * DELETE /v1/mcp/servers/{server_id} — de-register a server.
 *
 * 204 on success, 404 if the id is unknown. We take the `id` (not the
 * short `name`) because the router's path binds to the id — the name
 * is only used by the tools endpoint as a friendlier alias.
 */
export function useDeregisterMcpServer(
  overrides?: UseMutationOptions<void, ApiError, { id: string }>,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, { id: string }>({
    mutationFn: async ({ id }) => {
      await apiFetch(`/v1/mcp/servers/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.mcpServers() });
    },
    ...overrides,
  });
}

// ===========================================================================
// Batch C5.5 — MCP tools + invocations (rows 9.2 / 9.3).
//
// The MCP admin router exposes two more read-only endpoints beyond the
// server CRUD wired in C5.4:
//
//   - GET /v1/mcp/tools?server=<id-or-name>   → useMcpTools
//   - GET /v1/mcp/invocations?since=&server=&tool=&limit=
//                                              → useMcpInvocations
//
// Neither has a mutation surface (tools are discovered live or from
// the registration snapshot; invocations are audit-log projections),
// so there are no invalidation partners on this file — the C5.4 CRUD
// hooks already invalidate `qk.mcpServers()`, and re-registering a
// server naturally supersedes its tool cache on the next tab open.
// ===========================================================================

/**
 * GET /v1/mcp/tools?server=<id-or-name> — list tools published by an
 * MCP server.
 *
 * The server resolves `server` as either the id or the short `name`.
 * If the registered server has a `base_url`, the control plane tries
 * a live JSON-RPC `tools/list` call against it (2 s connect / 5 s
 * total) and falls back to the snapshot recorded at registration on
 * failure. Either way the wire shape is `list[McpToolOut]`.
 *
 * Cache lifetime is short (10 s) because tool descriptions can change
 * when the upstream MCP server is redeployed; the console user
 * expects the Tools tab to reflect a fresh `tools/list` when they
 * click into a server. `enabled` gates the query on a truthy server
 * key so the tab renders an empty state before the operator picks
 * one.
 */
export function useMcpTools(
  server: string | undefined,
  overrides?: QueryOverrides<McpTool[]>,
) {
  return useQuery<McpTool[], ApiError>({
    queryKey: qk.mcpTools(server ?? ""),
    queryFn: ({ signal }) =>
      apiFetch("/v1/mcp/tools", {
        query: { server },
        schema: z.array(McpToolSchema),
        signal,
      }),
    enabled: !!server,
    staleTime: 10_000,
    ...overrides,
  });
}

export interface CallMcpToolBody {
  server: string; // id or short name of a registered server
  name: string; // tool name from tools/list, e.g. servicenow__list_incidents
  arguments?: Record<string, unknown>;
}

/**
 * POST /v1/mcp/tools:call — invoke a tool live via the control plane's
 * JSON-RPC `tools/call` proxy (the Playground "test it" path).
 *
 * The control plane forwards the request to the server's `base_url`
 * with the caller's tenant + bearer, so the console never needs a
 * second base URL or a CORS surface onto northbound-mcp. The result is
 * normalised to `{ ok, is_error, result, error }`. A tool call
 * dispatches a real connector run upstream, so this can take a few
 * seconds; invalidate `["mcp","invocations"]` and `["runs"]` on success
 * so the audit + runs feeds refresh.
 */
export function useCallMcpTool(
  overrides?: UseMutationOptions<McpToolCallResult, ApiError, CallMcpToolBody>,
) {
  const qc = useQueryClient();
  return useMutation<McpToolCallResult, ApiError, CallMcpToolBody>({
    mutationFn: (body) =>
      apiFetch("/v1/mcp/tools:call", {
        method: "POST",
        body: { arguments: {}, ...body },
        schema: McpToolCallResultSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["mcp", "invocations"] });
      qc.invalidateQueries({ queryKey: ["runs"] });
    },
    ...overrides,
  });
}

export interface TriggerIngestionBody {
  connector: string;
  corpus: string;
  mode?: "backfill" | "delta" | "auto";
  connector_version?: string | null;
  since?: string | null;
}

/**
 * POST /v1/ingestion/trigger — start a Temporal ingestion (backfill/delta)
 * for one corpus. The control-plane proxies to the ingestion worker's
 * in-process trigger; the tenant is taken server-side from the caller's
 * verified principal. On success a new `ingest:{corpus}` run appears, so we
 * invalidate the runs feed.
 */
export function useTriggerIngestion(
  overrides?: UseMutationOptions<
    IngestTriggerResult,
    ApiError,
    TriggerIngestionBody
  >,
) {
  const qc = useQueryClient();
  return useMutation<IngestTriggerResult, ApiError, TriggerIngestionBody>({
    mutationFn: (body) =>
      apiFetch("/v1/ingestion/trigger", {
        method: "POST",
        body: { mode: "auto", ...body },
        schema: IngestTriggerResultSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["runs"] });
    },
    ...overrides,
  });
}

export interface McpInvocationsListParams {
  since?: string; // ISO 8601 timestamp
  server?: string;
  tool?: string;
  limit?: number; // 1..500, default 100 server-side
}

/**
 * GET /v1/mcp/invocations — recent MCP tool invocations, newest first.
 *
 * Read directly from the audit log, filtered to actions prefixed
 * `mcp.` (northbound-mcp writes `mcp.tool.invoked` after every call).
 * Every filter is optional and ANDed on the server; `since` narrows
 * to rows with `at >= since`, and `limit` caps the response between
 * 1 and 500 (server default 100).
 *
 * No pagination cursor — the endpoint returns "the newest N rows
 * matching the filter" in a single shot. When the operator wants
 * more, they widen `limit` or narrow `since`.
 */
export function useMcpInvocations(
  params: McpInvocationsListParams = {},
  overrides?: QueryOverrides<McpInvocation[]>,
) {
  return useQuery<McpInvocation[], ApiError>({
    queryKey: qk.mcpInvocations(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/mcp/invocations", {
        query: params,
        schema: z.array(McpInvocationSchema),
        signal,
      }),
    ...overrides,
  });
}

// ===========================================================================
// Batch C5.6 — Traces (rows 10.1 / 10.2).
//
// The traces router proxies Tempo (or a Jaeger-compat backend). Both
// endpoints return HTTP 503 with `code: "tempo_not_configured"` when
// `CF_CONTROL_TEMPO_URL` isn't set — mirrors the alerts-router pattern.
// UI code branches on `isTempoNotConfigured(err)` to render a muted
// deployment-gap banner instead of a red error state.
//
// - `useTracesByRun(run, limit)`  — `GET /v1/traces?run=&limit=`; the
//   server searches Tempo for traces tagged with `cf.run.id=<run>`.
//   `enabled` is gated on a truthy `run` so the empty-search state is
//   just "pick a run".
// - `useTraceDetail(trace_id)`    — `GET /v1/traces/{trace_id}`; the
//   response is Tempo's raw JSON (`batches` / `resourceSpans` / ...),
//   modelled here as `Record<string, unknown>` and rendered as pretty
//   JSON by the viewer.
// ===========================================================================

/**
 * GET /v1/traces?run=<run>&limit=<n> — search Tempo for traces tagged
 * with `cf.run.id=<run>`. Cached for 30s because Tempo search is
 * relatively expensive and the operator usually copies a run id in
 * from another tab.
 */
export function useTracesByRun(
  run: string | undefined,
  limit: number = 20,
  overrides?: QueryOverrides<TraceSearchResponse>,
) {
  return useQuery<TraceSearchResponse, ApiError>({
    queryKey: qk.traces({ run: run ?? "", limit }),
    queryFn: ({ signal }) =>
      apiFetch("/v1/traces", {
        query: { run, limit },
        schema: TraceSearchResponseSchema,
        signal,
      }),
    enabled: !!run,
    staleTime: 30_000,
    retry: (failureCount, error) => {
      if (isTempoNotConfigured(error)) return false;
      return failureCount < 3;
    },
    ...overrides,
  });
}

/**
 * GET /v1/traces/{trace_id} — Tempo's raw trace JSON, unshaped. The
 * response is Tempo's own `batches` / `resourceSpans` layout; we type
 * it as `Record<string, unknown>` and let the viewer render it.
 */
export function useTraceDetail(
  trace_id: string | undefined,
  overrides?: QueryOverrides<TraceDetail>,
) {
  return useQuery<TraceDetail, ApiError>({
    queryKey: qk.trace(trace_id ?? ""),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/traces/${encodeURIComponent(trace_id ?? "")}`, {
        schema: TraceDetailSchema,
        signal,
      }),
    enabled: !!trace_id,
    staleTime: 5 * 60_000,
    retry: (failureCount, error) => {
      if (isTempoNotConfigured(error)) return false;
      if (
        error &&
        typeof error === "object" &&
        (error as ApiError).status === 404
      ) {
        return false;
      }
      return failureCount < 3;
    },
    ...overrides,
  });
}

/**
 * True when an `ApiError` is the traces-router's intentional 503
 * "Tempo not configured" signal. UI code branches on this to render
 * a muted config banner instead of a destructive error card — same
 * pattern as `isAlertmanagerNotConfigured`.
 */
export function isTempoNotConfigured(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const e = err as { status?: unknown; code?: unknown; detail?: unknown };
  if (e.status !== 503) return false;
  if (e.code === "tempo_not_configured") return true;
  return typeof e.detail === "string" && /tempo/i.test(e.detail);
}

// ===========================================================================
// Batch C5.8 — Lineage (row 4.2).
//
// The lineage router (Phase D) is an in-process OpenLineage collector.
// Unlike alerts/traces/vault there's no "not_configured" state — the
// collector is always available; a dataset or run with no recorded
// events legitimately returns 404 with `detail: "no lineage recorded
// for..."`. UI code branches on `err.status === 404` to render an
// empty-state card, not a red error.
//
// Three hooks, one per read path:
//
//   - useLineage(dataset)          — GET /v1/lineage?dataset=ns:name
//   - useLineageDataset(ns, name)  — GET /v1/lineage/dataset/{ns}/{name}
//   - useLineageRun(runId)         — GET /v1/lineage/run/{run_id}
//
// The two dataset variants resolve to identical LineageQuery payloads;
// the console picks whichever is convenient given the caller's shape.
// `useLineage` accepts a single `ns:name` compact form (matching the
// server's `_parse_dataset_arg`), `useLineageDataset` takes them apart
// (useful when linking from a run detail page that already knows both).
// ===========================================================================

/**
 * True when an `ApiError` from a lineage endpoint is the "no events
 * recorded" 404 — the collector's way of saying "we know the dataset
 * / run exists as a concept but nothing has produced a lineage row
 * for it yet." UI code renders this as a muted empty-state instead
 * of a destructive error card.
 */
export function isLineageEmpty(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const e = err as { status?: unknown; detail?: unknown };
  if (e.status !== 404) return false;
  return typeof e.detail === "string" && /no lineage/i.test(e.detail);
}

/**
 * GET /v1/lineage?dataset=<ns:name> — one-hop upstream + downstream
 * neighbours. `dataset` must be in `namespace:name` form (matches
 * the server's `_parse_dataset_arg`); malformed input is a 400.
 * `enabled` is gated on a non-empty argument so the idle state is
 * simply "pick a dataset."
 */
export function useLineage(
  dataset: string | undefined,
  overrides?: QueryOverrides<LineageQuery>,
) {
  return useQuery<LineageQuery, ApiError>({
    queryKey: qk.lineageByDataset(dataset ?? ""),
    queryFn: ({ signal }) =>
      apiFetch("/v1/lineage", {
        query: { dataset },
        schema: LineageQuerySchema,
        signal,
      }),
    enabled: !!dataset && dataset.includes(":"),
    staleTime: 30_000,
    retry: (failureCount, error) => {
      // 400 (bad ref) and 404 (no lineage) are intentional; don't
      // hammer the collector with retries for either.
      if (error && typeof error === "object") {
        const s = (error as ApiError).status;
        if (s === 400 || s === 404) return false;
      }
      return failureCount < 3;
    },
    ...overrides,
  });
}

/**
 * GET /v1/lineage/dataset/{namespace}/{name} — path-style companion
 * to `useLineage`. Useful when calling from a page that already
 * carries the split `(namespace, name)` tuple (e.g. a run detail
 * table row). `name` may contain `/` (server declares it as a `:path`
 * converter); we `encodeURIComponent` the namespace but pass `name`
 * split-safe by rebuilding each segment.
 */
export function useLineageDataset(
  namespace: string | undefined,
  name: string | undefined,
  overrides?: QueryOverrides<LineageQuery>,
) {
  const path =
    namespace && name
      ? `/v1/lineage/dataset/${encodeURIComponent(namespace)}/${name
          .split("/")
          .map(encodeURIComponent)
          .join("/")}`
      : "";
  return useQuery<LineageQuery, ApiError>({
    queryKey: qk.lineageDataset(namespace ?? "", name ?? ""),
    queryFn: ({ signal }) =>
      apiFetch(path, {
        schema: LineageQuerySchema,
        signal,
      }),
    enabled: !!namespace && !!name,
    staleTime: 30_000,
    retry: (failureCount, error) => {
      if (error && typeof error === "object") {
        const s = (error as ApiError).status;
        if (s === 400 || s === 404) return false;
      }
      return failureCount < 3;
    },
    ...overrides,
  });
}

/**
 * GET /v1/lineage/run/{run_id} — the aggregated inputs+outputs and
 * every event recorded for a single run. Populated when the runtime
 * worker posts OpenLineage events tagged with the run id; a run that
 * ran before the collector saw traffic (or one that never emitted
 * events) legitimately 404s.
 */
export function useLineageRun(
  run_id: string | undefined,
  overrides?: QueryOverrides<LineageRun>,
) {
  return useQuery<LineageRun, ApiError>({
    queryKey: qk.lineageRun(run_id ?? ""),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/lineage/run/${encodeURIComponent(run_id ?? "")}`, {
        schema: LineageRunSchema,
        signal,
      }),
    enabled: !!run_id,
    staleTime: 30_000,
    retry: (failureCount, error) => {
      if (error && typeof error === "object") {
        const s = (error as ApiError).status;
        if (s === 400 || s === 404) return false;
      }
      return failureCount < 3;
    },
    ...overrides,
  });
}

// ===========================================================================
// Batch C5.9 — RBAC (row 5.3, `rbac.tsx`).
// ===========================================================================
//
// Endpoints wired (see services/control-plane-api/src/
// control_plane_api/routers/rbac.py):
//
//   - GET  /v1/rbac/roles                      → useRoles
//   - POST /v1/rbac/roles                      → useCreateRole
//   - GET  /v1/rbac/bindings?tenant_id=<id>?   → useBindings
//   - POST /v1/rbac/bindings                   → useCreateBinding
//
// The router surface is intentionally additive: no PATCH / DELETE.
// Docs (docs/web-console/web-console-api-plan.md:223) tag this as "Phase B — add
// PATCH/DELETE" and until that lands the console offers Create + List
// only. Both mutations invalidate the whole list they affect because
// the server assigns `created_at` (and the binding `id`), so a
// re-read is the honest way to sync.
//
// `useBindings(tenant_id?)` mirrors the router's optional filter
// exactly. Passing `undefined` returns bindings across every tenant
// (the router's default). The RBAC page uses that top-level view; if
// a future page wants "bindings for the currently-active tenant" it
// can wire `tenant_id` through and share this same hook.

/**
 * GET /v1/rbac/roles — list every role known to the control plane.
 *
 * Roles are global (not tenant-scoped) — the same `viewer` /
 * `operator` / `approver` / `admin` set applies everywhere. Cached
 * for 30 s; the mutation invalidates it on every create.
 */
export function useRoles(overrides?: QueryOverrides<Role[]>) {
  return useQuery<Role[], ApiError>({
    queryKey: qk.roles(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/rbac/roles", {
        schema: z.array(RoleSchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * POST /v1/rbac/roles — create a role.
 *
 * Server responds 201 with the persisted `RoleOut`. 409 on duplicate
 * `id`. The page surfaces both errors inline via the shared
 * `ApiError` shape (client-side `RoleCreateSchema.safeParse` catches
 * the pattern violation before the request even goes out).
 */
export function useCreateRole(
  overrides?: UseMutationOptions<Role, ApiError, RoleCreate>,
) {
  const qc = useQueryClient();
  return useMutation<Role, ApiError, RoleCreate>({
    mutationFn: (body) =>
      apiFetch("/v1/rbac/roles", {
        method: "POST",
        body,
        schema: RoleSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.roles() });
    },
    ...overrides,
  });
}

/**
 * GET /v1/rbac/bindings — list role bindings. Optionally scoped to
 * a single tenant via the router's `?tenant_id=` query param.
 *
 * Note that the router does NOT resolve a tenant from the auth
 * context here — passing `undefined` truly returns bindings across
 * every tenant. The console's RBAC page uses that for the top-level
 * view; per-tenant filters happen in-page via a dropdown that
 * threads the id down to this hook.
 */
export function useBindings(
  tenant_id?: string,
  overrides?: QueryOverrides<RoleBinding[]>,
) {
  return useQuery<RoleBinding[], ApiError>({
    queryKey: qk.bindings(tenant_id),
    queryFn: ({ signal }) =>
      apiFetch("/v1/rbac/bindings", {
        query: tenant_id ? { tenant_id } : undefined,
        schema: z.array(RoleBindingSchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * POST /v1/rbac/bindings — bind a principal to a role within a
 * tenant.
 *
 * The router 404s if the referenced tenant or role doesn't exist
 * (see rbac.py:65-70) and 409 on duplicate `(tenant, principal,
 * role)` — both surface as `ApiError` for the page to render inline.
 *
 * We invalidate `qk.bindings()` wholesale (every filter variant)
 * because a new binding could affect the "no filter" view AND the
 * `{tenant_id}` view; matching on the shared prefix is the simplest
 * correct answer.
 */
export function useCreateBinding(
  overrides?: UseMutationOptions<RoleBinding, ApiError, RoleBindingCreate>,
) {
  const qc = useQueryClient();
  return useMutation<RoleBinding, ApiError, RoleBindingCreate>({
    mutationFn: (body) =>
      apiFetch("/v1/rbac/bindings", {
        method: "POST",
        body,
        schema: RoleBindingSchema,
      }),
    onSuccess: () => {
      // Invalidate every `qk.bindings(...)` variant by matching the
      // shared ["rbac", "bindings"] prefix — React Query treats a
      // shorter queryKey array as a prefix match for invalidation.
      qc.invalidateQueries({ queryKey: ["rbac", "bindings"] });
    },
    ...overrides,
  });
}

// ===========================================================================
// Batch C5.10.1 — DLP profiles (row 6.1, `dlp.policies.tsx`).
// ===========================================================================
//
// Endpoints wired (see services/control-plane-api/src/
// control_plane_api/routers/dlp_admin.py):
//
//   - GET    /v1/dlp/policies              → useDlpProfiles
//   - POST   /v1/dlp/policies              → useCreateDlpProfile
//   - GET    /v1/dlp/policies/{name}       → useDlpProfile
//   - PUT    /v1/dlp/policies/{name}       → useUpsertDlpProfile
//   - DELETE /v1/dlp/policies/{name}       → useDeleteDlpProfile
//
// The router is full CRUD (unlike the additive-only RBAC surface), so
// we expose Create, Upsert, and Delete as three separate mutations
// with distinct cache-invalidation stories:
//
//   - Create → invalidate list.
//   - Upsert → invalidate list AND the single-profile key (edit dialog
//     was reading the old row, so its cache is now stale).
//   - Delete → invalidate list AND remove the single-profile key.
//
// All three read from the same in-memory `dlp_profile_store` on the
// gateway, so a wholesale list refetch is cheap and correct.

/**
 * GET /v1/dlp/policies — list every DLP profile the gateway knows about.
 *
 * Response is sorted by name (server-side). Cached for 30 s; every
 * mutation below invalidates the key.
 */
export function useDlpProfiles(overrides?: QueryOverrides<DlpProfile[]>) {
  return useQuery<DlpProfile[], ApiError>({
    queryKey: qk.dlpProfiles(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/dlp/policies", {
        schema: z.array(DlpProfileSchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * GET /v1/dlp/policies/{name} — read a single profile.
 *
 * Used by the edit dialog to prefetch the row so the form is fully
 * hydrated even if the caller navigated directly to /dlp/policies
 * (without the list-page load). Disabled when `name` is empty so
 * `useDlpProfile("")` from a not-yet-selected UI state is safe.
 */
export function useDlpProfile(
  name: string,
  overrides?: QueryOverrides<DlpProfile>,
) {
  return useQuery<DlpProfile, ApiError>({
    queryKey: qk.dlpProfile(name),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/dlp/policies/${encodeURIComponent(name)}`, {
        schema: DlpProfileSchema,
        signal,
      }),
    staleTime: 30_000,
    enabled: name.length > 0,
    ...overrides,
  });
}

/**
 * POST /v1/dlp/policies — create a new DLP profile.
 *
 * Server responds 201 with the persisted `DlpProfileOut`. 409 on
 * duplicate name (unique on `name`), 400 on malformed
 * data-class keys or action values. Both surface as inline
 * `ApiError`; client-side `DlpProfileUpsertSchema.safeParse` catches
 * the shape errors before the request goes out.
 */
export function useCreateDlpProfile(
  overrides?: UseMutationOptions<DlpProfile, ApiError, DlpProfileUpsert>,
) {
  const qc = useQueryClient();
  return useMutation<DlpProfile, ApiError, DlpProfileUpsert>({
    mutationFn: (body) =>
      apiFetch("/v1/dlp/policies", {
        method: "POST",
        body,
        schema: DlpProfileSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.dlpProfiles() });
    },
    ...overrides,
  });
}

/**
 * PUT /v1/dlp/policies/{name} — upsert a profile.
 *
 * Path name wins over body name (server drops the body's name field
 * for identity purposes). The server treats this as replace-or-
 * insert: no 404 on unknown name. We invalidate both the list AND
 * the single-profile key so an open edit dialog sees the fresh row.
 */
export function useUpsertDlpProfile(
  overrides?: UseMutationOptions<
    DlpProfile,
    ApiError,
    { name: string; body: DlpProfileUpsert }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    DlpProfile,
    ApiError,
    { name: string; body: DlpProfileUpsert }
  >({
    mutationFn: ({ name, body }) =>
      apiFetch(`/v1/dlp/policies/${encodeURIComponent(name)}`, {
        method: "PUT",
        body,
        schema: DlpProfileSchema,
      }),
    onSuccess: (_data, { name }) => {
      qc.invalidateQueries({ queryKey: qk.dlpProfiles() });
      qc.invalidateQueries({ queryKey: qk.dlpProfile(name) });
    },
    ...overrides,
  });
}

/**
 * DELETE /v1/dlp/policies/{name} — remove a profile.
 *
 * Server returns 204 (no body) on success; 404 if the name is
 * unknown. We invalidate the list and remove the single-profile key
 * outright so a subsequent read returns 404 rather than stale data.
 */
export function useDeleteDlpProfile(
  overrides?: UseMutationOptions<void, ApiError, string>,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, string>({
    mutationFn: (name) =>
      apiFetch(`/v1/dlp/policies/${encodeURIComponent(name)}`, {
        method: "DELETE",
      }),
    onSuccess: (_data, name) => {
      qc.invalidateQueries({ queryKey: qk.dlpProfiles() });
      qc.removeQueries({ queryKey: qk.dlpProfile(name) });
    },
    ...overrides,
  });
}

// ===========================================================================
// Batch C5.10.2 — DLP findings (row 6.2, `dlp.findings.tsx`).
// ===========================================================================
//
// Endpoint wired (see services/control-plane-api/src/
// control_plane_api/routers/dlp_admin.py):
//
//   - GET /v1/dlp/findings?tenant=&action=&profile=&since=&limit=
//     → useDlpFindings → DlpFinding[]
//
// Findings are a bounded in-process ring on the gateway (max 10k
// rows, FIFO eviction). This feed is "recent hits", not durable
// history — long-term retention belongs in the audit sink. The
// console renders newest-first; the router does the sort.
//
// Filter shape mirrors the router's query params exactly. All four
// fields are optional; passing `undefined` for `limit` lets the
// server pick its default (100). The corresponding `POST
// /v1/dlp/findings` endpoint is server-to-server (the DLP service
// pushes one row per REDACT/REFUSE verdict) and has no UI hook.

/**
 * Filter shape for `useDlpFindings`. Mirrors the router's query
 * parameters exactly.
 *
 * - `tenant` — exact-match filter (server does `r.tenant == tenant`).
 * - `action` — one of `"allow" | "redact" | "refuse"`. The server
 *   validates the pattern and 422s on garbage; we keep the type as
 *   `string` here so a page can still pass the literal from a
 *   dropdown without a cast dance.
 * - `profile` — exact-match filter on the profile name.
 * - `since` — ISO-8601 timestamp; server returns only rows with
 *   `r.at >= since`.
 * - `limit` — 1..500, default 100 (server-enforced).
 */
export interface DlpFindingsFilter {
  tenant?: string;
  action?: string;
  profile?: string;
  since?: string;
  limit?: number;
}

/**
 * GET /v1/dlp/findings — list recent DLP redact/refuse events.
 *
 * Response is newest-first; the ring keeps at most 10k rows so
 * `limit=500` (the max) is still cheap. Cached for 15 s — a shorter
 * TTL than the profile list because findings are the reason an
 * operator is on the page (they want fresh data), but not so short
 * that a manual Refresh feels dead.
 */
export function useDlpFindings(
  filter?: DlpFindingsFilter,
  overrides?: QueryOverrides<DlpFinding[]>,
) {
  return useQuery<DlpFinding[], ApiError>({
    queryKey: qk.dlpFindings(filter),
    queryFn: ({ signal }) => {
      const query: Record<string, string> = {};
      if (filter?.tenant) query.tenant = filter.tenant;
      if (filter?.action) query.action = filter.action;
      if (filter?.profile) query.profile = filter.profile;
      if (filter?.since) query.since = filter.since;
      if (filter?.limit !== undefined) query.limit = String(filter.limit);
      return apiFetch("/v1/dlp/findings", {
        query: Object.keys(query).length > 0 ? query : undefined,
        schema: z.array(DlpFindingSchema),
        signal,
      });
    },
    staleTime: 15_000,
    ...overrides,
  });
}

// ===========================================================================
// Batch C5.10.3 — Residency rules (row 6.3, `residency.tsx`).
// ===========================================================================
//
// Endpoints wired (see services/control-plane-api/src/
// control_plane_api/routers/residency.py):
//
//   - GET    /v1/residency/rules              → useResidencyRules
//   - POST   /v1/residency/rules              → useCreateResidencyRule
//   - GET    /v1/residency/rules/{id}         → useResidencyRule
//   - PUT    /v1/residency/rules/{id}         → useUpsertResidencyRule
//   - DELETE /v1/residency/rules/{id}         → useDeleteResidencyRule
//
// A rule is `(tenant, package?, capability?) → allowed_regions[]`
// where matching is most-specific-first at dispatch. The scheduler
// pulls rules via a Phase D dispatch hook (out of scope for the
// console); this router owns only the editable overlay.
//
// The router's PUT semantics are UPDATE-only: a missing id returns
// 404 (residency.py:319). That's stricter than the DLP profile PUT
// (which is replace-or-insert) so `useUpsertResidencyRule` invalidates
// the single-rule key on both success and error, and never optimistically
// writes.

/**
 * GET /v1/residency/rules — list every residency rule.
 *
 * Server sorts by specificity (most-specific first) then tenant then
 * id. Cached for 30 s; every mutation below invalidates the key.
 */
export function useResidencyRules(overrides?: QueryOverrides<ResidencyRule[]>) {
  return useQuery<ResidencyRule[], ApiError>({
    queryKey: qk.residencyRules(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/residency/rules", {
        schema: z.array(ResidencyRuleSchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * GET /v1/residency/rules/{id} — read a single rule.
 *
 * Used by the edit dialog to prefetch the row so the form is fully
 * hydrated. Disabled when `id` is empty so `useResidencyRule("")`
 * from a not-yet-selected UI state is safe.
 */
export function useResidencyRule(
  id: string,
  overrides?: QueryOverrides<ResidencyRule>,
) {
  return useQuery<ResidencyRule, ApiError>({
    queryKey: qk.residencyRule(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/residency/rules/${encodeURIComponent(id)}`, {
        schema: ResidencyRuleSchema,
        signal,
      }),
    staleTime: 30_000,
    enabled: id.length > 0,
    ...overrides,
  });
}

/**
 * POST /v1/residency/rules — create a new residency rule.
 *
 * Server responds 201 with the persisted `ResidencyRuleOut`. 409 on
 * duplicate `(tenant, package, capability)` scope, 400 on malformed
 * region names or "capability without package". Both surface as
 * inline `ApiError`; client-side `ResidencyRuleUpsertSchema.safeParse`
 * catches the shape errors before the request goes out.
 */
export function useCreateResidencyRule(
  overrides?: UseMutationOptions<ResidencyRule, ApiError, ResidencyRuleUpsert>,
) {
  const qc = useQueryClient();
  return useMutation<ResidencyRule, ApiError, ResidencyRuleUpsert>({
    mutationFn: (body) =>
      apiFetch("/v1/residency/rules", {
        method: "POST",
        body,
        schema: ResidencyRuleSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.residencyRules() });
    },
    ...overrides,
  });
}

/**
 * PUT /v1/residency/rules/{id} — update an existing rule.
 *
 * Unlike the DLP profile PUT (replace-or-insert), the residency PUT
 * is UPDATE-only: server returns 404 if the id is unknown
 * (residency.py:319). We invalidate both the list AND the single-rule
 * key so an open edit dialog sees the fresh row after save.
 */
export function useUpsertResidencyRule(
  overrides?: UseMutationOptions<
    ResidencyRule,
    ApiError,
    { id: string; body: ResidencyRuleUpsert }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    ResidencyRule,
    ApiError,
    { id: string; body: ResidencyRuleUpsert }
  >({
    mutationFn: ({ id, body }) =>
      apiFetch(`/v1/residency/rules/${encodeURIComponent(id)}`, {
        method: "PUT",
        body,
        schema: ResidencyRuleSchema,
      }),
    onSuccess: (_data, { id }) => {
      qc.invalidateQueries({ queryKey: qk.residencyRules() });
      qc.invalidateQueries({ queryKey: qk.residencyRule(id) });
    },
    ...overrides,
  });
}

/**
 * DELETE /v1/residency/rules/{id} — remove a rule.
 *
 * Server returns 204 on success; 404 if the id is unknown. We
 * invalidate the list and remove the single-rule key outright so a
 * subsequent read returns 404 rather than stale data.
 */
export function useDeleteResidencyRule(
  overrides?: UseMutationOptions<void, ApiError, string>,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, string>({
    mutationFn: (id) =>
      apiFetch(`/v1/residency/rules/${encodeURIComponent(id)}`, {
        method: "DELETE",
      }),
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: qk.residencyRules() });
      qc.removeQueries({ queryKey: qk.residencyRule(id) });
    },
    ...overrides,
  });
}

// ===========================================================================
// Batch C5.10.4 — Quarantine (row 6.4, `quarantine.tsx`).
// ===========================================================================
//
// Endpoints wired (see services/control-plane-api/src/
// control_plane_api/routers/quarantine.py):
//
//   - GET  /v1/quarantine?tenant=&source=&state=&limit=
//     → useQuarantine
//   - GET  /v1/quarantine/{id}
//     → useQuarantineEntry
//   - POST /v1/quarantine/{id}:release   {actor, note?}
//     → useReleaseQuarantine
//   - POST /v1/quarantine/{id}:purge     {actor, note?}
//     → usePurgeQuarantine
//
// The `POST /v1/quarantine` create endpoint is server-to-server (the
// DLP / DLQ / scanner services push entries) so there is no UI hook
// for it.
//
// Release and purge each transition the entry to a terminal state.
// Repeating a transition returns 409 (quarantine.py:transition) —
// the UI hides the action buttons for terminal rows so operators
// never see a button whose only outcome is 409.

/**
 * Filter shape for `useQuarantine`. All fields optional; empty
 * filter means "server default" (newest first, limit 100).
 *
 * - `tenant` — exact-match filter.
 * - `source` — one of `"dlp" | "dlq" | "scanner"`; server 422s on
 *   others but we keep the type as string for dropdown ergonomics.
 * - `state`  — one of `"quarantined" | "released" | "purged"`.
 * - `limit`  — 1..500, default 100.
 */
export interface QuarantineFilter {
  tenant?: string;
  source?: string;
  state?: string;
  limit?: number;
}

/**
 * GET /v1/quarantine — list quarantine entries, newest first.
 *
 * Cached for 15 s (parity with DLP findings). Every mutation
 * invalidates the whole list key prefix, since a release/purge may
 * change what's visible under any filter combination.
 */
export function useQuarantine(
  filter?: QuarantineFilter,
  overrides?: QueryOverrides<QuarantineEntry[]>,
) {
  return useQuery<QuarantineEntry[], ApiError>({
    queryKey: qk.quarantine(filter),
    queryFn: ({ signal }) => {
      const query: Record<string, string> = {};
      if (filter?.tenant) query.tenant = filter.tenant;
      if (filter?.source) query.source = filter.source;
      if (filter?.state) query.state = filter.state;
      if (filter?.limit !== undefined) query.limit = String(filter.limit);
      return apiFetch("/v1/quarantine", {
        query: Object.keys(query).length > 0 ? query : undefined,
        schema: z.array(QuarantineEntrySchema),
        signal,
      });
    },
    staleTime: 15_000,
    ...overrides,
  });
}

/**
 * GET /v1/quarantine/{id} — read one entry.
 *
 * Used by the detail drawer to prefetch the full record. Disabled
 * when id is empty.
 */
export function useQuarantineEntry(
  id: string,
  overrides?: QueryOverrides<QuarantineEntry>,
) {
  return useQuery<QuarantineEntry, ApiError>({
    queryKey: qk.quarantineEntry(id),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/quarantine/${encodeURIComponent(id)}`, {
        schema: QuarantineEntrySchema,
        signal,
      }),
    staleTime: 15_000,
    enabled: id.length > 0,
    ...overrides,
  });
}

/**
 * POST /v1/quarantine/{id}:release — move an entry to `released`.
 *
 * 409 on transitioning an already-terminal row. Invalidates the
 * list prefix AND the single-entry key so open drawers see the
 * fresh state.
 */
export function useReleaseQuarantine(
  overrides?: UseMutationOptions<
    QuarantineEntry,
    ApiError,
    { id: string; body: QuarantineActionBody }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    QuarantineEntry,
    ApiError,
    { id: string; body: QuarantineActionBody }
  >({
    mutationFn: ({ id, body }) =>
      apiFetch(`/v1/quarantine/${encodeURIComponent(id)}:release`, {
        method: "POST",
        body,
        schema: QuarantineEntrySchema,
      }),
    onSuccess: (_data, { id }) => {
      qc.invalidateQueries({ queryKey: ["quarantine", "list"] });
      qc.invalidateQueries({ queryKey: qk.quarantineEntry(id) });
    },
    ...overrides,
  });
}

/**
 * POST /v1/quarantine/{id}:purge — move an entry to `purged`.
 *
 * Semantics: the row is *not* deleted — quarantine.py keeps the
 * metadata so an auditor can enumerate purge history. "Purged" here
 * means "sealed as un-releasable"; the underlying payload was never
 * stored to begin with. 409 on transitioning an already-terminal
 * row.
 */
export function usePurgeQuarantine(
  overrides?: UseMutationOptions<
    QuarantineEntry,
    ApiError,
    { id: string; body: QuarantineActionBody }
  >,
) {
  const qc = useQueryClient();
  return useMutation<
    QuarantineEntry,
    ApiError,
    { id: string; body: QuarantineActionBody }
  >({
    mutationFn: ({ id, body }) =>
      apiFetch(`/v1/quarantine/${encodeURIComponent(id)}:purge`, {
        method: "POST",
        body,
        schema: QuarantineEntrySchema,
      }),
    onSuccess: (_data, { id }) => {
      qc.invalidateQueries({ queryKey: ["quarantine", "list"] });
      qc.invalidateQueries({ queryKey: qk.quarantineEntry(id) });
    },
    ...overrides,
  });
}

// ===========================================================================
// Batch C6.3 — Global search / command palette (row 1.4).
// ===========================================================================
//
// Endpoint wired (see services/control-plane-api/src/
// control_plane_api/routers/search.py):
//
//   - GET /v1/search?q=&kind=&limit=  → useSearch → SearchResponse
//
// Contract highlights:
//
//   - `q` is required and must be 1..256 chars (server 422s on empty
//     or oversized). The hook enforces `q.length >= 1` client-side
//     via `enabled` so it never fires a doomed request; the max is
//     effectively guarded by the search input's `maxLength=256`.
//   - `kind` narrows to one of `tenant|package|connector|secret_ref`;
//     omitted means "all four indexes". We keep the parameter as a
//     plain `string | undefined` so dropdown values don't need a
//     cast; the server enforces the pattern.
//   - `limit` defaults 20, capped 100.
//   - Response shape is `{ items, truncated }`. `truncated=true`
//     means the palette should show a "refine your query" hint.
//
// Caching: 30 s. Search results move as underlying resources change
// (a new connector shows up in the "connector" fan-out immediately),
// but a 30 s stale window is long enough to feel snappy while the
// user types and short enough that a freshly created resource
// appears on the next re-focus. The palette also passes
// `refetchOnWindowFocus: true` so re-opening after switching away
// re-runs the query without needing a manual clear.

/**
 * GET /v1/search — cross-index quick search.
 *
 * The hook stays disabled until `q` is a non-empty string, so
 * calling it with `""` (or `undefined`) is a valid "not yet"
 * signal. This lets the palette component call the hook
 * unconditionally on every render and rely on `q` to gate the
 * network hit.
 */
export function useSearch(
  q: string,
  kind?: SearchHitKind,
  limit?: number,
  overrides?: QueryOverrides<SearchResponse>,
) {
  const enabled = typeof q === "string" && q.trim().length > 0;
  return useQuery<SearchResponse, ApiError>({
    queryKey: qk.search(q.trim(), kind, limit),
    queryFn: ({ signal }) =>
      apiFetch("/v1/search", {
        schema: SearchResponseSchema,
        query: { q: q.trim(), kind, limit },
        signal,
      }),
    enabled,
    staleTime: 30_000,
    refetchOnWindowFocus: true,
    ...overrides,
  });
}

// ===========================================================================
// Batch C7 — Phase 5.5 tail (rows 3.6 / 4.3 / 9.4 / 12.2).
// ===========================================================================
//
// The gateway proxies four surfaces we consume here. Every hook goes
// through `apiFetch` so a 503 (upstream not deployed) surfaces as
// `ApiError.code === "upstream_unavailable"` and the pages can render
// the "Not deployed yet" banner uniformly.

// ---------------------------------------------------------------------------
// C7.2 — Schema registry (row 4.3).
// ---------------------------------------------------------------------------
//
// Read-only for now (POST/PUT land with the compat-check tab in a
// later slice). Endpoints wired:
//
//   - GET /v1/schemas                        → useSchemaSubjects
//   - GET /v1/schemas/{subject}/versions     → useSchemaVersions
//   - GET /v1/schemas/{subject}/versions/{v} → useSchemaVersion
//   - GET /v1/schemas/{subject}/config       → useSchemaConfig
//
// Cache is 30 s: subjects/versions are additive (a new version never
// mutates an old one) so we can afford a slightly stale view.

/** GET /v1/schemas — list of subject names. */
export function useSchemaSubjects(overrides?: QueryOverrides<string[]>) {
  return useQuery<string[], ApiError>({
    queryKey: qk.schemaSubjects(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/schemas", {
        schema: z.array(z.string()),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

/** GET /v1/schemas/{subject}/versions — list of version integers. */
export function useSchemaVersions(
  subject: string | undefined,
  overrides?: QueryOverrides<number[]>,
) {
  const enabled = typeof subject === "string" && subject.length > 0;
  return useQuery<number[], ApiError>({
    queryKey: qk.schemaVersions(subject ?? ""),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/schemas/${encodeURIComponent(subject!)}/versions`, {
        schema: z.array(z.number().int()),
        signal,
      }),
    enabled,
    staleTime: 30_000,
    ...overrides,
  });
}

/**
 * GET /v1/schemas/{subject}/versions/{version} — one immutable
 * version. `version` may be a positive integer or the string
 * literal "latest".
 */
export function useSchemaVersion(
  subject: string | undefined,
  version: number | "latest" | undefined,
  overrides?: QueryOverrides<SchemaSubjectVersion>,
) {
  const enabled =
    typeof subject === "string" &&
    subject.length > 0 &&
    (typeof version === "number" || version === "latest");
  return useQuery<SchemaSubjectVersion, ApiError>({
    queryKey: qk.schemaVersion(subject ?? "", version ?? "latest"),
    queryFn: ({ signal }) =>
      apiFetch(
        `/v1/schemas/${encodeURIComponent(subject!)}/versions/${version}`,
        {
          schema: SchemaSubjectVersionSchema,
          signal,
        },
      ),
    enabled,
    // Immutable — cache aggressively so version-flipping is instant.
    staleTime: 5 * 60_000,
    ...overrides,
  });
}

/** GET /v1/schemas/{subject}/config — effective compatibility mode. */
export function useSchemaConfig(
  subject: string | undefined,
  overrides?: QueryOverrides<SchemaSubjectConfig>,
) {
  const enabled = typeof subject === "string" && subject.length > 0;
  return useQuery<SchemaSubjectConfig, ApiError>({
    queryKey: qk.schemaConfig(subject ?? ""),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/schemas/${encodeURIComponent(subject!)}/config`, {
        schema: SchemaSubjectConfigSchema,
        signal,
      }),
    enabled,
    staleTime: 30_000,
    ...overrides,
  });
}

// ---------------------------------------------------------------------------
// C7.4 — Webhook subscriptions (row 12.2).
// ---------------------------------------------------------------------------
//
// Endpoints wired:
//   - GET    /v1/subscriptions        → useSubscriptions
//   - GET    /v1/subscriptions/{id}   → useSubscription
//   - POST   /v1/subscriptions        → useCreateSubscription
//   - DELETE /v1/subscriptions/{id}   → useDeleteSubscription
//
// `useCreateSubscription` returns the SubscriptionCreated shape so
// the page can show the raw secret exactly once (there's no rotate;
// the server never surfaces it again).

/** GET /v1/subscriptions — list subscriptions, optionally scoped by tenant. */
export function useSubscriptions(
  filters?: { tenant_id?: string },
  overrides?: QueryOverrides<Subscription[]>,
) {
  return useQuery<Subscription[], ApiError>({
    queryKey: qk.subscriptions(filters?.tenant_id),
    queryFn: ({ signal }) =>
      apiFetch("/v1/subscriptions", {
        schema: z.array(SubscriptionSchema),
        query: filters,
        signal,
      }),
    staleTime: 15_000,
    ...overrides,
  });
}

/** GET /v1/subscriptions/{id} — read one subscription. */
export function useSubscription(
  id: string | undefined,
  overrides?: QueryOverrides<Subscription>,
) {
  const enabled = typeof id === "string" && id.length > 0;
  return useQuery<Subscription, ApiError>({
    queryKey: qk.subscription(id ?? ""),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/subscriptions/${encodeURIComponent(id!)}`, {
        schema: SubscriptionSchema,
        signal,
      }),
    enabled,
    staleTime: 15_000,
    ...overrides,
  });
}

/**
 * POST /v1/subscriptions — register a webhook target.
 *
 * On success invalidates the list. The returned `SubscriptionCreated`
 * carries `secret` exactly once — callers must surface it immediately
 * (no rotation endpoint exists).
 */
export function useCreateSubscription(
  overrides?: UseMutationOptions<
    SubscriptionCreated,
    ApiError,
    SubscriptionCreate
  >,
) {
  const qc = useQueryClient();
  return useMutation<SubscriptionCreated, ApiError, SubscriptionCreate>({
    mutationFn: (body) =>
      apiFetch("/v1/subscriptions", {
        method: "POST",
        body,
        schema: SubscriptionCreatedSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["subscriptions"] });
    },
    ...overrides,
  });
}

/** DELETE /v1/subscriptions/{id} — remove a subscription. */
export function useDeleteSubscription(
  overrides?: UseMutationOptions<void, ApiError, string>,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, string>({
    mutationFn: async (id) => {
      await apiFetch(`/v1/subscriptions/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["subscriptions"] });
    },
    ...overrides,
  });
}

// ---------------------------------------------------------------------------
// C7.3 — MCP consent policies (row 9.4).
// ---------------------------------------------------------------------------
//
// Endpoint wired:
//   - GET /v1/mcp/policies  → useMcpPolicies
//
// The endpoint currently returns an empty list until the policy plane
// grows an `mcp_bindings()` iterator — the console renders a "no
// bindings yet" empty state. Mutations (POST/PUT/DELETE) are Phase
// 5.5 hardening; the page ships a disabled "New binding" button.

/** GET /v1/mcp/policies — read-only subject/tool/server grants. */
export function useMcpPolicies(overrides?: QueryOverrides<McpPolicyBinding[]>) {
  return useQuery<McpPolicyBinding[], ApiError>({
    queryKey: qk.mcpPolicies(),
    queryFn: ({ signal }) =>
      apiFetch("/v1/mcp/policies", {
        schema: z.array(McpPolicyBindingSchema),
        signal,
      }),
    staleTime: 30_000,
    ...overrides,
  });
}

// ---------------------------------------------------------------------------
// C7.1 — Connector schedule (row 3.6).
// ---------------------------------------------------------------------------
//
// BLOCKED-5.5: `/v1/connectors/{id}/schedule` isn't mounted yet. The
// hooks compile and return the right shape today so the page's
// happy-path renders as soon as the endpoint lands. Until then the
// GET typically errors with `upstream_unavailable`; the page turns
// that into a friendly banner.

/** GET /v1/connectors/{id}/schedule — read the schedule (if any). */
export function useConnectorSchedule(
  id: string | undefined,
  overrides?: QueryOverrides<ConnectorSchedule>,
) {
  const enabled = typeof id === "string" && id.length > 0;
  return useQuery<ConnectorSchedule, ApiError>({
    queryKey: qk.connectorSchedule(id ?? ""),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id!)}/schedule`, {
        schema: ConnectorScheduleSchema,
        signal,
      }),
    enabled,
    staleTime: 30_000,
    // Don't retry a 404 forever — the endpoint may not be mounted.
    retry: (count, err) => (err?.status === 404 ? false : count < 2),
    ...overrides,
  });
}

/** PUT /v1/connectors/{id}/schedule — upsert a schedule. */
export function useSetConnectorSchedule(
  id: string,
  overrides?: UseMutationOptions<
    ConnectorSchedule,
    ApiError,
    ConnectorScheduleUpsert
  >,
) {
  const qc = useQueryClient();
  return useMutation<ConnectorSchedule, ApiError, ConnectorScheduleUpsert>({
    mutationFn: (body) =>
      apiFetch(`/v1/connectors/${encodeURIComponent(id)}/schedule`, {
        method: "PUT",
        body,
        schema: ConnectorScheduleSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.connectorSchedule(id) });
    },
    ...overrides,
  });
}

// ===========================================================================
// Pipeline plane — /pipelines list, the builder, and the Test tab (P6).
//
// Endpoints (docs/connectors/pipelines.md §3):
//   GET    /v1/sinks/types              → useSinkTypes        (palette)
//   GET    /v1/pipeline-templates       → usePipelineTemplates (gallery, P7)
//   GET    /v1/pipelines                → usePipelines
//   GET    /v1/pipelines/{id}           → usePipeline
//   POST   /v1/pipelines                → useCreatePipeline
//   PATCH  /v1/pipelines/{id}           → useUpdatePipeline
//   DELETE /v1/pipelines/{id}           → useDeletePipeline
//   POST   /v1/pipelines/{id}:run       → useRunPipeline
//   GET    /v1/pipelines/{id}/runs      → usePipelineRuns
//   GET    /v1/pipelines/{id}/runs/{r}  → usePipelineRun
// ===========================================================================

/**
 * GET /v1/sinks/types — the sink palette.
 *
 * A static server-side catalogue, so this is cached hard: the builder reads it
 * on every node click and re-fetching a constant per interaction is waste.
 */
export function useSinkTypes(
  params: { kind?: string; status?: string } = {},
  overrides?: QueryOverrides<SinkType[]>,
) {
  return useQuery<SinkType[], ApiError>({
    queryKey: qk.sinkTypes(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/sinks/types", {
        query: params,
        schema: z.array(SinkTypeSchema),
        signal,
      }),
    staleTime: 5 * 60_000,
    ...overrides,
  });
}

/**
 * GET /v1/pipeline-templates — the template gallery (P7).
 *
 * Static and tenant-independent like the sink palette, so cached just as hard.
 * A template is only ever read: picking one pre-fills the builder locally and
 * the create call that follows is an ordinary `POST /v1/pipelines`.
 *
 * A sibling path rather than `/v1/pipelines/templates`: the pipelines router
 * matches any slug as a pipeline id, so nesting would make `templates` a
 * reserved word for every method (see the router's module docstring).
 */
export function usePipelineTemplates(
  params: { category?: string } = {},
  overrides?: QueryOverrides<PipelineTemplate[]>,
) {
  return useQuery<PipelineTemplate[], ApiError>({
    queryKey: qk.pipelineTemplates(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/pipeline-templates", {
        query: params,
        schema: z.array(PipelineTemplateSchema),
        signal,
      }),
    staleTime: 5 * 60_000,
    ...overrides,
  });
}

/** GET /v1/pipelines — tenant-scoped list for the `/pipelines` page. */
export function usePipelines(
  params: { state?: string } = {},
  overrides?: QueryOverrides<Pipeline[]>,
) {
  return useQuery<Pipeline[], ApiError>({
    queryKey: qk.pipelines(params),
    queryFn: ({ signal }) =>
      apiFetch("/v1/pipelines", {
        query: params,
        schema: z.array(PipelineSchema),
        signal,
      }),
    ...overrides,
  });
}

/** GET /v1/pipelines/{id} — one pipeline, for the detail page and builder. */
export function usePipeline(
  id: string | undefined,
  overrides?: QueryOverrides<Pipeline>,
) {
  return useQuery<Pipeline, ApiError>({
    queryKey: qk.pipeline(id ?? ""),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/pipelines/${encodeURIComponent(id!)}`, {
        schema: PipelineSchema,
        signal,
      }),
    enabled: Boolean(id),
    ...overrides,
  });
}

/** POST /v1/pipelines — save a pipeline built on the canvas. */
export function useCreatePipeline(
  overrides?: UseMutationOptions<Pipeline, ApiError, PipelineCreate>,
) {
  const qc = useQueryClient();
  return useMutation<Pipeline, ApiError, PipelineCreate>({
    mutationFn: (body) =>
      apiFetch("/v1/pipelines", {
        method: "POST",
        body,
        schema: PipelineSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["pipelines"] });
    },
    ...overrides,
  });
}

/**
 * PATCH /v1/pipelines/{id} — save an edit.
 *
 * Sparse: send only what changed. The server re-validates every supplied
 * field exactly as at create time, so a rejected edit leaves the stored
 * pipeline untouched.
 */
export function useUpdatePipeline(
  id: string,
  overrides?: UseMutationOptions<Pipeline, ApiError, PipelineUpdate>,
) {
  const qc = useQueryClient();
  return useMutation<Pipeline, ApiError, PipelineUpdate>({
    mutationFn: (body) =>
      apiFetch(`/v1/pipelines/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body,
        schema: PipelineSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["pipelines"] });
    },
    ...overrides,
  });
}

/** DELETE /v1/pipelines/{id}. */
export function useDeletePipeline(
  overrides?: UseMutationOptions<void, ApiError, string>,
) {
  const qc = useQueryClient();
  return useMutation<void, ApiError, string>({
    mutationFn: async (id) => {
      await apiFetch(`/v1/pipelines/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["pipelines"] });
    },
    ...overrides,
  });
}

/**
 * POST /v1/pipelines/{id}:run — fire a manual run (the Test tab's button).
 *
 * Returns while the source run is still executing and every sink delivery is
 * `pending`: the fan-out happens when the source run completes. Callers poll
 * `usePipelineRun` for the outcome.
 */
export function useRunPipeline(
  id: string,
  overrides?: UseMutationOptions<PipelineRun, ApiError, void>,
) {
  const qc = useQueryClient();
  return useMutation<PipelineRun, ApiError, void>({
    mutationFn: () =>
      apiFetch(`/v1/pipelines/${encodeURIComponent(id)}:run`, {
        method: "POST",
        schema: PipelineRunSchema,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.pipelineRuns(id) });
    },
    ...overrides,
  });
}

/** GET /v1/pipelines/{id}/runs — run history, newest first. */
export function usePipelineRuns(
  id: string | undefined,
  params: { limit?: number } = {},
  overrides?: QueryOverrides<PipelineRun[]>,
) {
  return useQuery<PipelineRun[], ApiError>({
    queryKey: qk.pipelineRuns(id ?? "", params),
    queryFn: ({ signal }) =>
      apiFetch(`/v1/pipelines/${encodeURIComponent(id!)}/runs`, {
        query: params,
        schema: z.array(PipelineRunSchema),
        signal,
      }),
    enabled: Boolean(id),
    ...overrides,
  });
}

/** Pipeline-run statuses that will never change again. */
const PIPELINE_RUN_TERMINAL = new Set([
  "succeeded",
  "failed",
  "partial",
  "cancelled",
  "skipped",
]);

/** True once a pipeline run has reached a status that cannot change. */
export function isPipelineRunTerminal(run: PipelineRun | undefined): boolean {
  return run !== undefined && PIPELINE_RUN_TERMINAL.has(run.status);
}

/**
 * GET /v1/pipelines/{id}/runs/{runId} — one run, polled until terminal.
 *
 * The Test tab shows the async hand-off as it happens (`running` →
 * `succeeded`), which is the whole point of the REST path, so this polls
 * rather than waiting for a manual refresh. Polling stops at a terminal
 * status so an idle tab is not a permanent request loop — including at
 * `awaiting_approval`, which is terminal *for the poll* but not for the run:
 * it can sit there for hours until a human decides, and the P4 reconciler is
 * what moves it on.
 */
export function usePipelineRun(
  pipelineId: string | undefined,
  runId: string | undefined,
  overrides?: QueryOverrides<PipelineRun>,
) {
  return useQuery<PipelineRun, ApiError>({
    queryKey: qk.pipelineRun(pipelineId ?? "", runId ?? ""),
    queryFn: ({ signal }) =>
      apiFetch(
        `/v1/pipelines/${encodeURIComponent(pipelineId!)}/runs/${encodeURIComponent(runId!)}`,
        { schema: PipelineRunSchema, signal },
      ),
    enabled: Boolean(pipelineId && runId),
    refetchInterval: (query) => {
      const run = query.state.data;
      if (isPipelineRunTerminal(run)) return false;
      return run?.status === "awaiting_approval" ? 15_000 : 2_000;
    },
    ...overrides,
  });
}
