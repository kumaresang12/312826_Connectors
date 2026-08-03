/**
 * Route: /connections/$id — page 2.5 of the console (Batch C2.2).
 *
 * Wiring plan reference: docs/web-console/UI.md §"Batch C2" row 2.5 and
 * docs/web-console/web-console-api-plan.md §11.L2 row 2.5.
 *
 * File is intentionally named `connections_.$id.tsx` (underscore
 * before the dot) so TanStack file routing treats it as a top-level
 * route mapping to `/connections/$id`, NOT as a child of
 * `connections.tsx`. This mirrors the same pattern used by
 * `connectors_.$slug.tsx` and `runs_.$runId.tsx`. Without the
 * underscore the router would try to render this page inside an
 * `<Outlet />` on the connections list — the exact class of bug we
 * hit earlier and are deliberately avoiding.
 *
 * This slice (C2.2) is the hub: it renders the instance header,
 * an overview card, a health rollup, a checkpoint table, and the
 * most recent runs for the instance. It also lays out the action
 * buttons that later slices bring to life:
 *
 *   - "Trigger run"    -> DONE (C2.5, 3.4 dialog, uses useExecuteConnectorInstance)
 *   - "Plan preview"   -> DONE (C2.4, 3.3 dialog, uses usePlanConnectorInstance)
 *   - "Teardown"       -> DONE (C2.3, 2.7 dialog, uses useTeardownConnectorInstance)
 *   - "Edit"           -> DONE (C2.6, 2.6 form on `/connections/$id/edit`,
 *                        uses usePatchConnectorInstance + useUpgradeConnectorInstance)
 *   - "Discover"       -> DONE (C2.7, 4.1 drawer, uses useDiscoverConnectorInstance;
 *                        shares `<DiscoveredAssets>` with wizard step 4)
 *
 * With C2.7 landed, all five header actions are live — the placeholder
 * `PendingAction` helper that carried them through the intermediate
 * slices is gone.
 *
 * Data comes from:
 *   - GET /v1/connectors/{id}                via useConnectorInstance()
 *   - GET /v1/connectors/{id}/health         via useConnectorHealth()  [15 s poll]
 *   - GET /v1/connectors/{id}/checkpoints    via useConnectorCheckpoints()
 *   - GET /v1/runs?instance_id={id}&limit=5  via useRuns()
 *   - GET /v1/packages                       via useConnectorPackages()
 *                                            (label cache — vendor + display name)
 *   - GET /v1/packages/{name}/versions       via useConnectorVersions()
 *                                            (capabilities + secret fields of the
 *                                            PINNED version, not the latest)
 */

import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import {
  ArrowLeft,
  Boxes,
  Check,
  Clock,
  Code2,
  Cog,
  Compass,
  Copy,
  ExternalLink,
  HeartPulse,
  History,
  KeyRound,
  Loader2,
  Play,
  Sparkles,
  Trash2,
  Zap,
} from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import {
  CapabilityList,
  hasInboundCapability,
  InboundCapabilityNote,
} from "@/components/capability-list";
import {
  canonicalVaultRef,
  CredentialFields,
  CredentialModeHint,
} from "@/components/credential-fields";
import { ErrorCard, PageSkeleton } from "@/components/page-skeleton";
import { DiscoveredAssets } from "@/components/discovered-assets";
import { PageHeader } from "@/components/page-header";
import { ProviderIcon } from "@/components/provider-icon";
import { StatusBadge } from "@/components/status-badge";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { API_BASE_URL, ApiError, getActiveTenant } from "@/lib/api/client";
import {
  isVaultWriteUnavailable,
  useConnectorCheckpoints,
  useConnectorHealth,
  useConnectorInstance,
  useConnectorPackages,
  useConnectorVersions,
  useDeleteConnectorInstance,
  useDiscoverConnectorInstance,
  useExecuteConnectorInstance,
  usePatchConnectorInstance,
  usePlanConnectorInstance,
  useRuns,
  useStoreSecretMaterial,
  useTeardownConnectorInstance,
} from "@/lib/api/hooks";
import type {
  Checkpoint,
  ConnectorInstance,
  ConnectorPackage,
  ExecuteResult,
  Run,
  RuntimePassthrough,
} from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/connections_/$id")({
  head: ({ params }) => ({
    meta: [{ title: `Connection ${params.id} · plumbr` }],
  }),
  component: ConnectionDetail,
});

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

/**
 * Best-effort extraction of the top-level `status` from the runtime
 * health envelope. The server returns the runtime plane's response
 * verbatim when configured, or a local `{status, instance_id, state,
 * checks}` shape otherwise. We read `status` if it is a string and
 * fall through to "unknown" otherwise — never throw.
 */
function extractHealthStatus(payload: RuntimePassthrough | undefined): string {
  if (!payload) return "unknown";
  const s = payload["status"];
  return typeof s === "string" && s.length > 0 ? s : "unknown";
}

/** Health status -> pill classes. Keeps the palette in one place. */
const healthStyles: Record<string, string> = {
  ok: "bg-success/15 text-success",
  healthy: "bg-success/15 text-success",
  degraded: "bg-warning/15 text-warning",
  warn: "bg-warning/15 text-warning",
  unhealthy: "bg-destructive/15 text-destructive",
  fail: "bg-destructive/15 text-destructive",
  unknown: "bg-muted text-muted-foreground",
};

function healthPillClass(status: string): string {
  return healthStyles[status.toLowerCase()] ?? healthStyles["unknown"];
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function ConnectionDetail() {
  const { id } = Route.useParams();
  const navigate = useNavigate();

  const instanceQuery = useConnectorInstance(id);
  const healthQuery = useConnectorHealth(id);
  const checkpointsQuery = useConnectorCheckpoints(id);
  const runsQuery = useRuns({ instance_id: id, limit: 5 });
  const packagesQuery = useConnectorPackages();

  const versionsQuery = useConnectorVersions(
    instanceQuery.data?.package_name ?? "",
  );

  const packagesByName = useMemo(() => {
    const map = new Map<string, ConnectorPackage>();
    for (const p of packagesQuery.data ?? []) {
      map.set(p.name, p);
    }
    return map;
  }, [packagesQuery.data]);

  // Capabilities come from the version this connection is PINNED to, not
  // the newest one in the registry. Publishing a version never moves an
  // existing connection, so showing the latest would advertise
  // capabilities this connection cannot actually run.
  const pinnedCapabilities = useMemo(() => {
    const pinned = (versionsQuery.data ?? []).find(
      (v) => v.version === instanceQuery.data?.package_version,
    );
    return pinned?.capabilities ?? [];
  }, [versionsQuery.data, instanceQuery.data?.package_version]);

  // Initial load: show the shared skeleton so first paint matches the
  // rest of the console. Once we have the instance we can render even
  // if the auxiliary queries are still in flight.
  if (instanceQuery.isLoading) {
    return <PageSkeleton rows={4} label="Loading connection…" />;
  }

  if (instanceQuery.isError) {
    return (
      <div className="mx-auto max-w-5xl space-y-6 p-6 lg:p-8">
        <BackLink />
        <ErrorCard
          error={instanceQuery.error}
          title="Failed to load connection."
          onRetry={() => instanceQuery.refetch()}
        />
      </div>
    );
  }

  const instance = instanceQuery.data;
  if (!instance) {
    // Query resolved without data (shouldn't happen on 2xx — this is
    // just to keep TS narrow and to fail loudly if the server ever
    // returns null).
    return (
      <div className="mx-auto max-w-5xl space-y-6 p-6 lg:p-8">
        <BackLink />
        <Card>
          <CardContent className="py-8 text-center text-sm text-muted-foreground">
            Connection not found.
          </CardContent>
        </Card>
      </div>
    );
  }

  const pkg = packagesByName.get(instance.package_name);
  const healthStatus = extractHealthStatus(healthQuery.data);
  const checkpoints = checkpointsQuery.data ?? [];
  const runs = runsQuery.data?.items ?? [];

  return (
    <TooltipProvider delayDuration={150}>
      <div className="mx-auto max-w-6xl space-y-6 p-6 lg:p-8">
        <BackLink />

        <PageHeader
          eyebrow="Connection"
          title={instance.display_name}
          description={
            <span className="font-mono text-xs">{instance.name}</span>
          }
          actions={
            <div className="flex flex-wrap items-center gap-2">
              <TriggerRunButton
                instanceId={instance.id}
                instanceDisplayName={instance.display_name}
              />
              <PlanPreviewButton
                instanceId={instance.id}
                instanceDisplayName={instance.display_name}
              />
              <DiscoverButton
                instanceId={instance.id}
                instanceDisplayName={instance.display_name}
              />
              <Button
                asChild
                variant="outline"
                type="button"
              >
                <Link
                  to="/connections/$id/edit"
                  params={{ id: instance.id }}
                >
                  <Cog className="mr-1.5 h-4 w-4" />
                  Edit
                </Link>
              </Button>
              <TeardownButton
                instanceId={instance.id}
                instanceDisplayName={instance.display_name}
                instanceName={instance.name}
              />
            </div>
          }
        />

        {/* Overview + Health, side-by-side on wide screens. */}
        <div className="grid gap-4 lg:grid-cols-3">
          <Card className="lg:col-span-2">
            <CardContent className="space-y-4 p-6">
              <SectionHeading icon={<Boxes className="h-4 w-4" />}>
                Overview
              </SectionHeading>
              <dl className="grid grid-cols-1 gap-4 text-sm sm:grid-cols-2">
                <Field label="Package">
                  <div className="flex items-center gap-2">
                    <div className="flex h-7 w-7 items-center justify-center rounded-md border border-border/60 bg-brand-soft/40 text-brand">
                      <ProviderIcon
                        provider={pkg?.vendor || instance.package_name}
                        className="h-4 w-4"
                      />
                    </div>
                    <div>
                      <div className="font-medium">
                        {pkg?.display_name ?? instance.package_name}
                      </div>
                      {pkg?.vendor ? (
                        <div className="text-[11px] text-muted-foreground">
                          {pkg.vendor}
                        </div>
                      ) : null}
                    </div>
                  </div>
                </Field>
                <Field label="Version">
                  <span className="inline-flex items-center gap-1 rounded-md bg-muted px-2 py-0.5 font-mono text-xs">
                    {instance.package_version}
                  </span>
                </Field>
                <Field label="State">
                  <StatusBadge status={instance.state} />
                </Field>
                <Field label="Default capability">
                  {instance.default_capability ? (
                    <code className="font-mono text-xs">
                      {instance.default_capability}
                    </code>
                  ) : (
                    <span className="text-muted-foreground">—</span>
                  )}
                </Field>
                <Field label="Created">
                  <span className="text-muted-foreground">
                    {formatRelative(instance.created_at)}
                  </span>
                </Field>
                <Field label="Updated">
                  <span className="text-muted-foreground">
                    {formatRelative(instance.updated_at)}
                  </span>
                </Field>
              </dl>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="space-y-4 p-6">
              <SectionHeading icon={<HeartPulse className="h-4 w-4" />}>
                Health
              </SectionHeading>
              {healthQuery.isLoading ? (
                <div className="text-sm text-muted-foreground">Checking…</div>
              ) : healthQuery.isError ? (
                <div className="space-y-1 text-sm">
                  <div className="text-destructive">
                    Health check failed.
                  </div>
                  <div className="text-muted-foreground">
                    {healthQuery.error?.message ?? "Unknown error."}
                  </div>
                </div>
              ) : (
                <div className="space-y-3">
                  <div
                    className={cn(
                      "inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium capitalize",
                      healthPillClass(healthStatus),
                    )}
                  >
                    {healthStatus}
                  </div>
                  <div className="text-[11px] text-muted-foreground">
                    Auto-refreshes every 15 s.
                  </div>
                  {healthQuery.data ? (
                    <details className="text-xs">
                      <summary className="cursor-pointer text-muted-foreground hover:text-foreground">
                        Raw response
                      </summary>
                      <pre className="mt-2 max-h-48 overflow-auto rounded-md bg-muted/50 p-2 font-mono text-[11px]">
                        {JSON.stringify(healthQuery.data, null, 2)}
                      </pre>
                    </details>
                  ) : null}
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Capabilities — what this connection's pinned version can do */}
        <Card>
          <CardContent className="space-y-4 p-6">
            <SectionHeading icon={<Zap className="h-4 w-4" />}>
              Capabilities
              <span className="ml-1 font-normal text-muted-foreground">
                v{instance.package_version}
              </span>
            </SectionHeading>
            {versionsQuery.isLoading ? (
              <div className="text-sm text-muted-foreground">Loading…</div>
            ) : versionsQuery.isError ? (
              <div className="text-sm text-destructive">
                Failed to load capabilities.
              </div>
            ) : (
              <>
                <CapabilityList
                  capabilities={pinnedCapabilities}
                  emptyHint={`Version ${instance.package_version} is no longer in the registry, so its capabilities can't be listed.`}
                />
                {hasInboundCapability(pinnedCapabilities) ? (
                  <InboundCapabilityNote />
                ) : null}
              </>
            )}
          </CardContent>
        </Card>

        {/* Credentials — re-store the secrets this connection resolves */}
        <UpdateCredentialsCard instance={instance} />

        {/* Use in code — SDK snippet */}
        <UseInCodeCard
          connectionName={instance.name}
          packageName={instance.package_name}
          defaultCapability={instance.default_capability}
        />

        {/* Checkpoints */}
        <Card>
          <CardContent className="space-y-4 p-6">
            <SectionHeading icon={<Clock className="h-4 w-4" />}>
              Checkpoints
            </SectionHeading>
            {checkpointsQuery.isLoading ? (
              <div className="text-sm text-muted-foreground">Loading…</div>
            ) : checkpointsQuery.isError ? (
              <div className="text-sm text-destructive">
                Failed to load checkpoints.
              </div>
            ) : checkpoints.length === 0 ? (
              <div className="rounded-md border border-dashed border-border/60 py-6 text-center text-sm text-muted-foreground">
                No checkpoints yet. Once this connection resumes a
                capability the runtime will record its position here.
              </div>
            ) : (
              <div className="overflow-hidden rounded-md border border-border/60">
                <table className="w-full text-sm">
                  <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
                    <tr>
                      <th className="px-4 py-2 text-left font-medium">
                        Capability
                      </th>
                      <th className="px-4 py-2 text-left font-medium">
                        Sequence
                      </th>
                      <th className="px-4 py-2 text-left font-medium">
                        Updated
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {checkpoints.map((c: Checkpoint) => (
                      <tr key={c.id} className="border-t border-border/60">
                        <td className="px-4 py-2">
                          <code className="font-mono text-xs">
                            {c.capability}
                          </code>
                        </td>
                        <td className="px-4 py-2 font-mono text-xs">
                          {c.sequence}
                        </td>
                        <td className="px-4 py-2 text-muted-foreground">
                          {formatRelative(c.updated_at)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>

        {/* Recent runs */}
        <Card>
          <CardContent className="space-y-4 p-6">
            <div className="flex items-center justify-between">
              <SectionHeading icon={<History className="h-4 w-4" />}>
                Recent runs
              </SectionHeading>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => navigate({ to: "/runs" })}
              >
                See all
                <ExternalLink className="ml-1.5 h-3 w-3" />
              </Button>
            </div>
            {runsQuery.isLoading ? (
              <div className="text-sm text-muted-foreground">Loading…</div>
            ) : runsQuery.isError ? (
              <div className="text-sm text-destructive">
                Failed to load runs.
              </div>
            ) : runs.length === 0 ? (
              <div className="rounded-md border border-dashed border-border/60 py-6 text-center text-sm text-muted-foreground">
                No runs yet.
              </div>
            ) : (
              <div className="overflow-hidden rounded-md border border-border/60">
                <table className="w-full text-sm">
                  <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
                    <tr>
                      <th className="px-4 py-2 text-left font-medium">
                        Run id
                      </th>
                      <th className="px-4 py-2 text-left font-medium">
                        Capability
                      </th>
                      <th className="px-4 py-2 text-left font-medium">
                        Status
                      </th>
                      <th className="px-4 py-2 text-left font-medium">
                        Started
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((r: Run) => (
                      <tr
                        key={r.id}
                        className="border-t border-border/60 hover:bg-muted/30"
                      >
                        <td className="px-4 py-2">
                          <Link
                            to="/runs/$runId"
                            params={{ runId: r.id }}
                            className="font-mono text-xs text-brand hover:underline"
                          >
                            {r.id.slice(0, 12)}…
                          </Link>
                        </td>
                        <td className="px-4 py-2">
                          <code className="font-mono text-xs">
                            {r.capability}
                          </code>
                        </td>
                        <td className="px-4 py-2">
                          <StatusBadge status={r.status} />
                        </td>
                        <td className="px-4 py-2 text-muted-foreground">
                          {formatRelative(r.started_at)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </TooltipProvider>
  );
}

// ---------------------------------------------------------------------------
// Presentational bits (kept local; not worth a shared module yet)
// ---------------------------------------------------------------------------

function BackLink() {
  return (
    <Link
      to="/connections"
      className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft className="h-3.5 w-3.5" />
      All connections
    </Link>
  );
}

function SectionHeading({
  icon,
  children,
}: {
  icon: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-center gap-2 text-sm font-medium">
      <span className="text-muted-foreground">{icon}</span>
      {children}
    </div>
  );
}

function Field({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="space-y-1">
      <dt className="text-xs uppercase tracking-wider text-muted-foreground">
        {label}
      </dt>
      <dd>{children}</dd>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Use in code — cf-client SDK snippet
// ---------------------------------------------------------------------------

/**
 * "Update credentials" card — re-store the secrets behind this connection.
 *
 * The create wizard is the only other place credentials are entered, and
 * it only runs once. Without this card a mistyped secret means deleting
 * and recreating the whole connection, because the value itself lives in
 * Vault and nothing in the console could reach it.
 *
 * Two things happen on save, in this order:
 *   1. The values are written to Vault (same write-through endpoint the
 *      wizard uses; the console never persists them).
 *   2. If the connection's config referenced a *different* path than the
 *      one we just wrote — which happens whenever the Vault path segment
 *      doesn't match the connection name, as with hand-built connections
 *      — the config is PATCHed to point at the refs we actually wrote.
 *      Skipping this would store the credential somewhere the connection
 *      never reads, and the run would keep failing identically.
 */
function UpdateCredentialsCard({ instance }: { instance: ConnectorInstance }) {
  const versionsQuery = useConnectorVersions(instance.package_name);
  const secretFields = useMemo(() => {
    const version = (versionsQuery.data ?? []).find(
      (v) => v.version === instance.package_version,
    );
    return (version?.config_schema ?? []).filter((f) => f.secret);
  }, [versionsQuery.data, instance.package_version]);

  const [values, setValues] = useState<Record<string, string>>({});
  const [open, setOpen] = useState(false);
  const storeM = useStoreSecretMaterial();
  const updateM = usePatchConnectorInstance(instance.id);

  const filled = Object.fromEntries(
    Object.entries(values)
      .map(([k, v]) => [k, v.trim()] as const)
      .filter(([, v]) => v !== ""),
  );
  const busy = storeM.isPending || updateM.isPending;

  async function save() {
    const stored = await storeM
      .mutateAsync({
        tenant_id: instance.tenant_id,
        connector: instance.package_name,
        connection: instance.name,
        values: filled,
      })
      .catch((e: unknown) => {
        const err = e as ApiError;
        toast.error(
          isVaultWriteUnavailable(err)
            ? "This deployment can't store credentials for you"
            : "Could not store credentials",
          { description: errorLine(err) },
        );
        return null;
      });
    if (!stored) return;

    // Realign any config key whose ref doesn't match what we just wrote.
    const drifted = Object.entries(stored.refs).filter(
      ([field, uri]) => instance.config[field] !== uri,
    );
    if (drifted.length > 0) {
      try {
        await updateM.mutateAsync({
          config: { ...instance.config, ...Object.fromEntries(drifted) },
        });
      } catch (e) {
        toast.error("Stored the credentials, but could not update the config", {
          description: errorLine(e as ApiError),
        });
        return;
      }
    }

    setValues({});
    setOpen(false);
    const fields = Object.keys(stored.refs).join(", ");
    toast.success(`Stored ${fields} in Vault`, {
      description:
        drifted.length > 0
          ? `Config repointed to the new reference${drifted.length > 1 ? "s" : ""}. Re-run to verify.`
          : "Re-run the connection to verify.",
    });
  }

  if (versionsQuery.isLoading || secretFields.length === 0) return null;

  return (
    <Card>
      <CardContent className="space-y-4 p-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <SectionHeading icon={<KeyRound className="h-4 w-4" />}>
              Credentials
            </SectionHeading>
            <p className="mt-1 text-sm text-muted-foreground">
              {secretFields.length} secret{secretFields.length > 1 ? "s" : ""} resolved
              from Vault at run time. Re-enter to rotate or correct them — the value
              is written straight to Vault and never stored here.
            </p>
          </div>
          {!open && (
            <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
              Update credentials
            </Button>
          )}
        </div>

        {/* Where each secret currently resolves from. Surfaces the
            path-vs-name mismatch that silently breaks a re-store. */}
        <ul className="space-y-1">
          {secretFields.map((f) => {
            const current = instance.config[f.name];
            const canonical = canonicalVaultRef(
              instance.tenant_id,
              instance.package_name,
              instance.name,
              f.name,
            );
            const drifts = typeof current === "string" && current !== canonical;
            return (
              <li key={f.name} className="flex flex-wrap items-center gap-2 text-xs">
                <code className="rounded bg-muted px-1 py-0.5 font-mono">{f.name}</code>
                {typeof current === "string" ? (
                  <code className="min-w-0 break-all font-mono text-[11px] text-muted-foreground">
                    {current}
                  </code>
                ) : (
                  <span className="text-muted-foreground">not referenced in config</span>
                )}
                {drifts && (
                  <span className="text-[11px] text-warning">
                    · saving will repoint this to the connection&apos;s own path
                  </span>
                )}
              </li>
            );
          })}
        </ul>

        {open && (
          <div className="space-y-3 rounded-lg border border-border/60 bg-muted/20 p-4">
            <CredentialFields
              fields={secretFields}
              values={values}
              onChange={(field, value) =>
                setValues((prev) => ({ ...prev, [field]: value }))
              }
              idPrefix={`update-${instance.id}`}
              disabled={busy}
            />
            <CredentialModeHint mode="store" />
            <div className="flex justify-end gap-2">
              <Button
                variant="ghost"
                size="sm"
                disabled={busy}
                onClick={() => {
                  setValues({});
                  setOpen(false);
                }}
              >
                Cancel
              </Button>
              <Button
                size="sm"
                disabled={busy || Object.keys(filled).length === 0}
                onClick={() => void save()}
                className="bg-brand text-brand-foreground hover:bg-brand/90"
              >
                {busy && <Loader2 className="mr-2 h-3.5 w-3.5 animate-spin" />}
                Store in Vault
              </Button>
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/**
 * Resolve the browser-visible control-plane base URL the same way the
 * Playground's raw client does: prefer an absolute `API_BASE_URL`, else
 * join it onto the current origin. Used verbatim in the copy-paste snippet
 * so the reader can run it against the exact stack they're looking at.
 */
function resolveApiBase(): string {
  const origin =
    typeof window !== "undefined"
      ? window.location.origin
      : "http://localhost:8080";
  const base = API_BASE_URL || origin;
  if (/^https?:\/\//.test(base)) return base;
  return `${origin}${base.startsWith("/") ? "" : "/"}${base}`;
}

/**
 * "Use in code" card: shows copy-paste `cf-client` snippets (sync / async /
 * in-process) prefilled with this connection's name, tenant, and default
 * capability. Credentials are referenced via an env var — never embedded.
 */
function UseInCodeCard({
  connectionName,
  packageName,
  defaultCapability,
}: {
  connectionName: string;
  packageName: string;
  defaultCapability: string | null | undefined;
}) {
  const [copied, setCopied] = useState(false);
  const [tab, setTab] = useState<"sync" | "async" | "local">("sync");

  const base = resolveApiBase();
  const tenant = getActiveTenant() || "your-tenant";
  const cap = defaultCapability || "list_records";
  // Connector wheels are published as cf-connector-<name> with dashes.
  const wheel = `cf-connector-${packageName.replace(/_/g, "-")}`;

  const snippets: Record<typeof tab, string> = {
    sync: `import os
from cf_client import Client

cf = Client(
    "${base}",
    token=os.environ["CF_PLUMBR_TOKEN"],
    tenant="${tenant}",
)

# Fetch the connection and stream records from a capability.
conn = cf.connection("${connectionName}")
for record in conn.records("${cap}", {}):
    print(record)`,
    async: `import asyncio, os
from cf_client import AsyncClient


async def main() -> None:
    cf = AsyncClient(
        "${base}",
        token=os.environ["CF_PLUMBR_TOKEN"],
        tenant="${tenant}",
    )
    conn = await cf.connection("${connectionName}")
    result = await conn.execute("${cap}", {})
    print(result.ok, len(result), "records via run", result.run_id)


asyncio.run(main())`,
    local: `import os
from cf_client import Client
from cf_client.secrets import resolver_from_env

# pip install ${wheel} "cf-client[vault]"
# Runs the connector plugin in-process; resolves vault:// refs locally
# via CF_VAULT_ADDR / CF_VAULT_TOKEN.
cf = Client(
    "${base}",
    token=os.environ["CF_PLUMBR_TOKEN"],
    tenant="${tenant}",
    mode="local",
    secrets=resolver_from_env(),
)
for record in cf.connection("${connectionName}").stream("${cap}"):
    print(record)`,
  };

  async function copy() {
    try {
      await navigator.clipboard.writeText(snippets[tab]);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      toast.error("Could not copy to clipboard.");
    }
  }

  return (
    <Card>
      <CardContent className="space-y-4 p-6">
        <div className="flex items-center justify-between">
          <SectionHeading icon={<Code2 className="h-4 w-4" />}>
            Use in code
          </SectionHeading>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={copy}
            className="h-7 px-2 text-xs"
          >
            {copied ? (
              <Check className="mr-1.5 h-3.5 w-3.5" />
            ) : (
              <Copy className="mr-1.5 h-3.5 w-3.5" />
            )}
            {copied ? "Copied" : "Copy"}
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">
          Drive this connection from Python with the{" "}
          <code className="font-mono">cf-client</code> SDK
          (<code className="font-mono">pip install cf-client</code>). Set{" "}
          <code className="font-mono">CF_PLUMBR_TOKEN</code> to a platform
          token before running.
        </p>
        <Tabs value={tab} onValueChange={(v) => setTab(v as typeof tab)}>
          <TabsList className="h-8">
            <TabsTrigger value="sync" className="text-xs">
              Sync
            </TabsTrigger>
            <TabsTrigger value="async" className="text-xs">
              Async
            </TabsTrigger>
            <TabsTrigger value="local" className="text-xs">
              In-process
            </TabsTrigger>
          </TabsList>
          {(["sync", "async", "local"] as const).map((key) => (
            <TabsContent key={key} value={key} className="mt-3">
              <pre className="max-h-80 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs leading-relaxed">
                {snippets[key]}
              </pre>
            </TabsContent>
          ))}
        </Tabs>
      </CardContent>
    </Card>
  );
}


// ---------------------------------------------------------------------------
// Teardown button + dialog (Batch C2.3 — page 2.7 in the wiring plan)
// ---------------------------------------------------------------------------

/**
 * Human-readable summary of an `ApiError` for the inline banner
 * inside the teardown dialog. Mirrors the same helper used in
 * `connections_.new.tsx` — kept local rather than shared until a
 * third caller needs it, since the shape is trivial and the wording
 * often wants per-page tweaks (e.g. surface `upstream.detail` when
 * the runtime plane is the one that refused).
 */
function errorLine(err: ApiError | null): string {
  if (!err) return "";
  const upstream = err.extra?.upstream as { detail?: string } | undefined;
  if (upstream?.detail) return `${err.status}: ${upstream.detail}`;
  return `${err.status} ${err.title}: ${err.detail}`;
}

/**
 * Destructive-confirm dialog wrapped around
 * `useTeardownConnectorInstance`. Two branches:
 *
 * 1. **Happy path.** `POST /v1/connectors/{id}:teardown` — the
 *    control plane drains the runtime, then deletes the row. On
 *    success we toast + navigate back to `/connections` so the
 *    now-gone row isn't visible on the detail page for a beat while
 *    the query cache invalidates.
 *
 * 2. **"Already gone" fallback.** If teardown returns 404 the row
 *    has been deleted out from under us (another operator, or a
 *    background reconciler). We surface a one-click "Remove from
 *    console" using `useDeleteConnectorInstance` — the hard,
 *    row-level DELETE — so the user isn't stranded on a dead page.
 *    Any other error stays in the dialog as a banner with a Retry.
 *
 * The dialog is uncontrolled from the parent's perspective: the
 * button owns its own `open` state so `ConnectionDetail`'s render
 * tree stays clean. Layout of the button itself matches the
 * `PendingAction destructive` variant it replaces so the header
 * doesn't visually shift when this batch lands.
 */
function TeardownButton({
  instanceId,
  instanceDisplayName,
  instanceName,
}: {
  instanceId: string;
  instanceDisplayName: string;
  instanceName: string;
}) {
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);

  const teardown = useTeardownConnectorInstance(instanceId);
  const remove = useDeleteConnectorInstance(instanceId);

  // "Already gone" == teardown failed with 404. We keep the dialog
  // open, hide the primary destructive action, and offer a plain
  // Remove so the operator can clear the stale row in one click.
  const alreadyGone = teardown.isError && teardown.error?.status === 404;

  const busy = teardown.isPending || remove.isPending;

  function onConfirm() {
    teardown.mutate(undefined, {
      onSuccess: () => {
        toast.success(`Teardown started for ${instanceDisplayName}`, {
          description: `Connection ${instanceName} is being decommissioned.`,
        });
        setOpen(false);
        navigate({ to: "/connections" });
      },
      // Errors are rendered inline in the dialog; no toast on error
      // so the operator can read the detail without dismissing.
    });
  }

  function onRemove() {
    remove.mutate(undefined, {
      onSuccess: () => {
        toast.success(`Removed ${instanceDisplayName} from the console`);
        setOpen(false);
        navigate({ to: "/connections" });
      },
    });
  }

  // Reset transient error state whenever the dialog is closed so
  // reopening it doesn't show a stale banner from a previous
  // attempt.
  function onOpenChange(next: boolean) {
    if (!next) {
      teardown.reset();
      remove.reset();
    }
    setOpen(next);
  }

  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <Button
        type="button"
        variant="destructive"
        onClick={() => setOpen(true)}
      >
        <Trash2 className="mr-1.5 h-4 w-4" />
        Teardown
      </Button>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Tear down this connection?</AlertDialogTitle>
          <AlertDialogDescription asChild>
            <div className="space-y-2 text-sm text-muted-foreground">
              <p>
                This will ask the runtime plane to drain any in-flight
                runs for{" "}
                <span className="font-medium text-foreground">
                  {instanceDisplayName}
                </span>{" "}
                (<code className="font-mono text-xs">{instanceName}</code>)
                and then delete the connection. This action cannot be
                undone.
              </p>
              <p>
                Scheduled runs and webhooks tied to this connection
                will stop firing. Historical run rows are preserved.
              </p>
            </div>
          </AlertDialogDescription>
        </AlertDialogHeader>

        {teardown.isError ? (
          <Alert variant="destructive">
            <AlertDescription className="text-xs">
              {alreadyGone
                ? "This connection no longer exists on the control plane. Remove it from the console to clear the stale row."
                : errorLine(teardown.error)}
            </AlertDescription>
          </Alert>
        ) : null}

        {remove.isError ? (
          <Alert variant="destructive">
            <AlertDescription className="text-xs">
              {errorLine(remove.error)}
            </AlertDescription>
          </Alert>
        ) : null}

        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
          {alreadyGone ? (
            <Button
              type="button"
              variant="destructive"
              onClick={onRemove}
              disabled={busy}
            >
              {remove.isPending ? "Removing…" : "Remove from console"}
            </Button>
          ) : (
            <Button
              type="button"
              variant="destructive"
              onClick={onConfirm}
              disabled={busy}
            >
              {teardown.isPending ? "Tearing down…" : "Tear down"}
            </Button>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}



// ---------------------------------------------------------------------------
// Plan-preview button + dialog (Batch C2.4 — page 3.3 in the wiring plan)
// ---------------------------------------------------------------------------

/**
 * Non-destructive preview dialog wrapped around
 * `usePlanConnectorInstance`. Two inputs — a capability slug and a
 * JSON "input" body — get POSTed to `/v1/connectors/{id}:plan`; the
 * runtime plane returns a serialisable ExecutionPlan record which we
 * render as pretty-printed JSON with a copy-to-clipboard affordance.
 *
 * Why local, not shared: the trigger-run dialog in C2.5 will need
 * almost the same form shape but a very different result panel
 * (a run id + link, not a JSON plan). Keeping this one route-local
 * until 3.4 lands avoids inventing a premature abstraction; the two
 * dialogs will likely share a `<CapabilityInputForm>` once they both
 * exist. The button/tooltip layout matches the `PendingAction` it
 * replaces so the header doesn't visually shift.
 *
 * Form validation intentionally mirrors `connections_.new.tsx`:
 * we parse the JSON on submit and surface `Error.message` inline —
 * no schema check on the value shape because the runtime plane owns
 * that contract per-capability.
 */
function PlanPreviewButton({
  instanceId,
  instanceDisplayName,
}: {
  instanceId: string;
  instanceDisplayName: string;
}) {
  const [open, setOpen] = useState(false);
  const [capability, setCapability] = useState("");
  const [inputText, setInputText] = useState("{}");
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const plan = usePlanConnectorInstance(instanceId);

  // Reset local state whenever the dialog closes so the next open is
  // a clean slate — otherwise a stale result would flash in for a
  // beat before the user re-submitted.
  function onOpenChange(next: boolean) {
    setOpen(next);
    if (!next) {
      setJsonError(null);
      setCopied(false);
      plan.reset();
    }
  }

  function submit() {
    let input: Record<string, unknown>;
    try {
      input = JSON.parse(inputText || "{}") as Record<string, unknown>;
      setJsonError(null);
    } catch (e) {
      setJsonError((e as Error).message);
      return;
    }
    plan.mutate({
      capability: capability.trim() || undefined,
      input,
    });
  }

  async function copyResult() {
    if (!plan.data) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify(plan.data, null, 2));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard API refused (permissions, non-secure origin). Fall
      // back to a toast so the user still has feedback; the raw JSON
      // is visible on screen and can be copied manually.
      toast.error("Could not copy to clipboard.");
    }
  }

  const busy = plan.isPending;
  const errorText = plan.isError ? errorLine(plan.error) : "";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            type="button"
            variant="outline"
            onClick={() => setOpen(true)}
          >
            <Sparkles className="mr-1.5 h-4 w-4" />
            Plan preview
          </Button>
        </TooltipTrigger>
        <TooltipContent side="bottom" className="max-w-[240px] text-xs">
          Dry-run a capability against this connection and view the plan
          without executing it.
        </TooltipContent>
      </Tooltip>

      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Preview a plan</DialogTitle>
          <DialogDescription>
            Runs <code className="font-mono">:plan</code> on{" "}
            <span className="font-medium">{instanceDisplayName}</span> and
            shows the serialisable execution plan the runtime would build.
            No data is written and no run is created.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="plan-capability">Capability</Label>
            <Input
              id="plan-capability"
              value={capability}
              onChange={(e) => setCapability(e.target.value)}
              placeholder="e.g. list_orders"
              autoComplete="off"
              spellCheck={false}
              className="font-mono text-sm"
            />
            <p className="text-xs text-muted-foreground">
              Optional. Leave blank to let the runtime pick the default
              capability advertised by this connector.
            </p>
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="plan-input">Input (JSON)</Label>
            <Textarea
              id="plan-input"
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              rows={6}
              spellCheck={false}
              className="font-mono text-xs"
            />
            {jsonError ? (
              <p className="text-xs text-destructive">
                Invalid JSON: {jsonError}
              </p>
            ) : (
              <p className="text-xs text-muted-foreground">
                Sent verbatim as the <code className="font-mono">input</code>{" "}
                arg to the plan call.
              </p>
            )}
          </div>

          {errorText ? (
            <Alert variant="destructive">
              <AlertDescription className="text-xs">
                {errorText}
              </AlertDescription>
            </Alert>
          ) : null}

          {plan.data ? (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between">
                <Label>Plan</Label>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={copyResult}
                  className="h-7 px-2 text-xs"
                >
                  {copied ? "Copied" : "Copy JSON"}
                </Button>
              </div>
              <pre className="max-h-72 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs">
                {JSON.stringify(plan.data, null, 2)}
              </pre>
            </div>
          ) : null}
        </div>

        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="ghost" disabled={busy}>
              Close
            </Button>
          </DialogClose>
          <Button type="button" onClick={submit} disabled={busy}>
            {busy ? "Planning…" : plan.data ? "Re-run" : "Preview plan"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}


// ---------------------------------------------------------------------------
// TriggerRunButton — Batch C2.5, row 3.4.
// ---------------------------------------------------------------------------

/**
 * Header primary-action: manually trigger a run against a capability.
 *
 * Wraps `useExecuteConnectorInstance` (POST /v1/connectors/{id}:execute).
 * The hook already invalidates the `["runs"]` cache prefix on success,
 * so the "Recent runs" table on the same page re-fetches automatically
 * — no explicit invalidation here.
 *
 * Why local, not shared: same reasoning as `PlanPreviewButton` — the
 * two dialogs have almost the same form shape but very different
 * result panels (a JSON plan viewer over there vs. a run summary
 * + link here). They'll likely share a `<CapabilityInputForm>` in a
 * later slice; keeping this route-local until then avoids inventing
 * a premature abstraction. The button/tooltip layout matches the
 * `PendingAction primary` it replaced so the header doesn't shift.
 *
 * Extra field vs. plan: an optional `Idempotency key`. The server's
 * `:execute` endpoint accepts one and echoes it back on `ExecuteResult`.
 * Manually-triggered runs are exactly where a stable key matters, so
 * we expose it — leaving it blank lets the runtime mint one.
 *
 * Form validation intentionally mirrors `PlanPreviewButton` and the
 * wizard's `configText` handling in `connections_.new.tsx`: JSON is
 * parsed on submit and `Error.message` surfaces inline.
 */
function TriggerRunButton({
  instanceId,
  instanceDisplayName,
}: {
  instanceId: string;
  instanceDisplayName: string;
}) {
  const [open, setOpen] = useState(false);
  const [capability, setCapability] = useState("");
  const [inputText, setInputText] = useState("{}");
  const [idempotencyKey, setIdempotencyKey] = useState("");
  const [jsonError, setJsonError] = useState<string | null>(null);

  const execute = useExecuteConnectorInstance(instanceId);

  // Reset local state whenever the dialog closes so the next open is a
  // clean slate — otherwise a stale success panel or error banner
  // would flash in for a beat before the user re-submitted.
  function onOpenChange(next: boolean) {
    setOpen(next);
    if (!next) {
      setJsonError(null);
      execute.reset();
    }
  }

  function submit() {
    let input: Record<string, unknown>;
    try {
      input = JSON.parse(inputText || "{}") as Record<string, unknown>;
      setJsonError(null);
    } catch (e) {
      setJsonError((e as Error).message);
      return;
    }
    execute.mutate({
      capability: capability.trim() || undefined,
      input,
      idempotency_key: idempotencyKey.trim() || undefined,
    });
  }

  const busy = execute.isPending;
  const errorText = execute.isError ? errorLine(execute.error) : "";
  const result: ExecuteResult | undefined = execute.data;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            type="button"
            variant="default"
            onClick={() => setOpen(true)}
          >
            <Play className="mr-1.5 h-4 w-4" />
            Trigger run
          </Button>
        </TooltipTrigger>
        <TooltipContent side="bottom" className="max-w-[240px] text-xs">
          Execute a capability against this connection. Creates a new run
          you can open in Runs.
        </TooltipContent>
      </Tooltip>

      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Trigger a run</DialogTitle>
          <DialogDescription>
            Runs <code className="font-mono">:execute</code> on{" "}
            <span className="font-medium">{instanceDisplayName}</span>.
            A new run is created and dispatched to the runtime; data may
            be written per the capability's contract.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="run-capability">Capability</Label>
            <Input
              id="run-capability"
              value={capability}
              onChange={(e) => setCapability(e.target.value)}
              placeholder="e.g. list_orders"
              autoComplete="off"
              spellCheck={false}
              className="font-mono text-sm"
            />
            <p className="text-xs text-muted-foreground">
              Optional. Leave blank to let the runtime pick the default
              capability advertised by this connector.
            </p>
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="run-input">Input (JSON)</Label>
            <Textarea
              id="run-input"
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              rows={6}
              spellCheck={false}
              className="font-mono text-xs"
            />
            {jsonError ? (
              <p className="text-xs text-destructive">
                Invalid JSON: {jsonError}
              </p>
            ) : (
              <p className="text-xs text-muted-foreground">
                Sent verbatim as the <code className="font-mono">input</code>{" "}
                arg to the execute call.
              </p>
            )}
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="run-idempotency">Idempotency key</Label>
            <Input
              id="run-idempotency"
              value={idempotencyKey}
              onChange={(e) => setIdempotencyKey(e.target.value)}
              placeholder="Optional — the runtime mints one if blank"
              autoComplete="off"
              spellCheck={false}
              className="font-mono text-sm"
            />
            <p className="text-xs text-muted-foreground">
              Retrying with the same key deduplicates against the last
              successful run for this connection.
            </p>
          </div>

          {errorText ? (
            <Alert variant="destructive">
              <AlertDescription className="text-xs">
                {errorText}
              </AlertDescription>
            </Alert>
          ) : null}

          {result ? (
            <div className="space-y-1.5">
              <Label>Run created</Label>
              <div className="rounded-md border bg-muted/40 p-3">
                <dl className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-2">
                  <div>
                    <dt className="text-muted-foreground">Run id</dt>
                    <dd className="font-mono">{result.run_id}</dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">Status</dt>
                    <dd>
                      <StatusBadge status={result.status} />
                    </dd>
                  </div>
                  {result.capability ? (
                    <div>
                      <dt className="text-muted-foreground">Capability</dt>
                      <dd className="font-mono">{result.capability}</dd>
                    </div>
                  ) : null}
                  {result.idempotency_key ? (
                    <div>
                      <dt className="text-muted-foreground">
                        Idempotency key
                      </dt>
                      <dd className="font-mono">{result.idempotency_key}</dd>
                    </div>
                  ) : null}
                </dl>
              </div>
            </div>
          ) : null}
        </div>

        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="ghost" disabled={busy}>
              Close
            </Button>
          </DialogClose>
          {result ? (
            <Button asChild variant="default">
              <Link
                to="/runs/$runId"
                params={{ runId: result.run_id }}
                onClick={() => setOpen(false)}
              >
                Open run
              </Link>
            </Button>
          ) : (
            <Button type="button" onClick={submit} disabled={busy}>
              {busy ? "Triggering…" : "Trigger run"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// DiscoverButton — Batch C2.7, row 4.1.
// ---------------------------------------------------------------------------

/**
 * Read-only "Discover" drawer for the connector instance.
 *
 * Fires `POST /v1/connectors/{id}:discover` via
 * `useDiscoverConnectorInstance` and renders the returned catalog with
 * the shared `<DiscoveredAssets>` component that the create-connection
 * wizard (page 2.3, step 4) also uses. That shared renderer was
 * extracted from `connections_.new.tsx` as part of this slice so both
 * surfaces stay in lock-step; see `components/discovered-assets.tsx`.
 *
 * Why a Sheet (right-side drawer) rather than a Dialog: the catalog
 * for a real database or SaaS target easily runs to hundreds of
 * assets, and a right-rail drawer scrolls without shifting the whole
 * page underneath — the same reason `docs/web-console/UI.md` §4.1 calls this the
 * "discover drawer" rather than a dialog. Trigger is a header action
 * button; open state is local (`useState`) rather than a route param
 * so the URL doesn't churn.
 *
 * Idempotent close: on `onOpenChange(false)` we call
 * `discover.reset()` so the next open starts from an idle state and
 * a stale success payload doesn't flash in for a beat before the
 * user hits "Run" again.
 */
function DiscoverButton({
  instanceId,
  instanceDisplayName,
}: {
  instanceId: string;
  instanceDisplayName: string;
}) {
  const [open, setOpen] = useState(false);
  const discover = useDiscoverConnectorInstance(instanceId);

  function onOpenChange(next: boolean) {
    setOpen(next);
    if (!next) {
      discover.reset();
    }
  }

  const status: "idle" | "running" | "ok" | "error" = discover.isPending
    ? "running"
    : discover.isSuccess
    ? "ok"
    : discover.isError
    ? "error"
    : "idle";

  const errorText = discover.isError ? errorLine(discover.error) : "";

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            type="button"
            variant="outline"
            onClick={() => setOpen(true)}
          >
            <Compass className="mr-1.5 h-4 w-4" />
            Discover
          </Button>
        </TooltipTrigger>
        <TooltipContent side="bottom" className="max-w-[240px] text-xs">
          Re-probe the target for its discoverable catalog. Read-only —
          no data is written and no run is created.
        </TooltipContent>
      </Tooltip>

      <SheetContent
        side="right"
        className="flex w-full flex-col gap-0 p-0 sm:max-w-xl"
      >
        <SheetHeader className="space-y-2 border-b p-6">
          <SheetTitle>Discover catalog</SheetTitle>
          <SheetDescription>
            Runs <code className="font-mono">:discover</code> on{" "}
            <span className="font-medium">{instanceDisplayName}</span> and
            shows the assets the connector reports. Result is
            connector-specific; unknown shapes fall back to raw JSON.
          </SheetDescription>
        </SheetHeader>

        <div className="flex-1 space-y-4 overflow-y-auto p-6">
          {status === "idle" && (
            <div className="rounded-lg border border-dashed border-border/60 bg-muted/20 p-6 text-center text-sm text-muted-foreground">
              Click <span className="font-medium">Run discover</span> to
              probe the target.
            </div>
          )}

          {status === "running" && (
            <div className="flex items-center gap-2 rounded-lg border border-border/60 bg-muted/20 p-4 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              Probing target…
            </div>
          )}

          {status === "error" && (
            <Alert variant="destructive">
              <AlertDescription className="text-xs">
                {errorText}
              </AlertDescription>
            </Alert>
          )}

          {status === "ok" && discover.data && (
            <DiscoveredAssets data={discover.data} />
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t p-4">
          <Button
            type="button"
            variant="ghost"
            onClick={() => setOpen(false)}
            disabled={status === "running"}
          >
            Close
          </Button>
          <Button
            type="button"
            onClick={() => discover.mutate()}
            disabled={status === "running"}
          >
            {status === "running"
              ? "Running…"
              : status === "ok"
              ? "Re-run"
              : "Run discover"}
          </Button>
        </div>
      </SheetContent>
    </Sheet>
  );
}
