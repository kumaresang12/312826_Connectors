/**
 * Route: /connectors/$slug — page 2.2 (MVP) of the console.
 *
 * Wiring plan reference: docs/web-console/web-console-api-plan.md §11.L2, row 2.2.
 * The `$slug` param is the connector package **name** (dotted id, e.g.
 * "acme-crm"); we kept the filename to avoid moving URLs from the
 * Lovable template's routing.
 *
 * Data comes from:
 *   - GET /v1/packages                          via useConnectorPackages()
 *   - GET /v1/packages/{name}/versions          via useConnectorVersions()
 *   - GET /v1/connectors?package_name={name}    via useConnectorInstances()
 *
 * There is intentionally no server "single-package" endpoint yet, so
 * we resolve the row locally from the catalog cache — this makes the
 * back/forward navigation from 2.1 → 2.2 free (no extra round-trip).
 *
 * The capability list renders from the latest version's `capabilities`,
 * which the version list endpoint projects from the manifest. An earlier
 * revision of this comment claimed the endpoint did not expose them; it
 * does, so the data costs no extra round-trip.
 *
 * What we do NOT render yet, because the real API doesn't expose it:
 *   - long-form description, category, auth-types, icon      (not on ConnectorPackage)
 *   - per-instance last-run summary                          (needs a runs join;
 *                                                             §3.1 owns that view)
 *
 * When those land server-side we grow this page without breaking shape.
 */

import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import {
  ArrowLeft,
  Boxes,
  Play,
  Sparkles,
  ShieldCheck,
  ShieldAlert,
  Package,
} from "lucide-react";
import { useMemo } from "react";

import {
  CapabilityList,
  hasInboundCapability,
  InboundCapabilityNote,
} from "@/components/capability-list";
import { PageHeader } from "@/components/page-header";
import { ProviderIcon } from "@/components/provider-icon";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import type { ApiError } from "@/lib/api/client";
import {
  useConnectorInstances,
  useConnectorPackages,
  useConnectorVersions,
} from "@/lib/api/hooks";
import type {
  ConnectorInstance,
  ConnectorPackage,
  ConnectorVersion,
} from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/connectors_/$slug")({
  head: ({ params }) => ({
    meta: [{ title: `${params.slug} · plumbr` }],
  }),
  component: ConnectorDetail,
});

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

/** Instance state → StatusBadge status. */
function instanceBadgeStatus(state: string): "running" | "succeeded" | "failed" {
  if (state === "active") return "running";
  if (state === "paused") return "succeeded"; // neutral-positive
  return "failed"; // disabled / unknown
}

/** Version-lifecycle → pill classes. Mirrors PackageLifecycle enum. */
const lifecycleStyles: Record<string, string> = {
  published: "bg-success/15 text-success",
  draft: "bg-muted text-muted-foreground",
  deprecated: "bg-destructive/15 text-destructive",
  yanked: "bg-destructive/15 text-destructive",
};

function lifecyclePill(value: string) {
  return (
    <span
      className={cn(
        "rounded-full px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider",
        lifecycleStyles[value] ?? "bg-muted text-muted-foreground",
      )}
    >
      {value}
    </span>
  );
}

/**
 * Sort versions newest-first using a lenient SemVer-ish comparator that
 * degrades to lexicographic. The server returns rows unordered.
 */
function sortByVersionDesc(a: ConnectorVersion, b: ConnectorVersion): number {
  const parse = (v: string): number[] =>
    v
      .split(/[.\-+]/)
      .map((seg) => Number.parseInt(seg, 10))
      .filter((n) => Number.isFinite(n));
  const av = parse(a.version);
  const bv = parse(b.version);
  const len = Math.max(av.length, bv.length);
  for (let i = 0; i < len; i += 1) {
    const diff = (bv[i] ?? 0) - (av[i] ?? 0);
    if (diff !== 0) return diff;
  }
  return b.version.localeCompare(a.version);
}

function formatShortDateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function ConnectorDetail() {
  const navigate = useNavigate();
  const { slug } = Route.useParams();
  const name = slug; // TanStack file-router param; we treat as package name.

  const packagesQuery = useConnectorPackages();
  const versionsQuery = useConnectorVersions(name);
  const instancesQuery = useConnectorInstances({ package_name: name });

  const pkg: ConnectorPackage | undefined = useMemo(
    () => packagesQuery.data?.find((p) => p.name === name),
    [packagesQuery.data, name],
  );

  const versions = useMemo<ConnectorVersion[]>(
    () => (versionsQuery.data ? [...versionsQuery.data].sort(sortByVersionDesc) : []),
    [versionsQuery.data],
  );
  const latest = versions[0];
  const instances = instancesQuery.data ?? [];

  // -------------------------------------------------------------------------
  // Load / error / not-found gates
  // -------------------------------------------------------------------------

  if (packagesQuery.isLoading) return <SkeletonShell />;

  if (packagesQuery.error) {
    return (
      <ErrorShell
        title="Couldn't load connector catalog"
        error={packagesQuery.error}
      />
    );
  }

  if (!pkg) {
    return (
      <div className="mx-auto max-w-3xl space-y-4 p-6 lg:p-8">
        <Link
          to="/connectors"
          className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-4 w-4" /> Back to catalog
        </Link>
        <Card className="border-border/60">
          <CardContent className="p-10 text-center space-y-2">
            <div className="font-display text-lg">Package not found</div>
            <p className="text-sm text-muted-foreground">
              No connector named{" "}
              <span className="font-mono text-foreground">{name}</span> is
              registered in this control plane.
            </p>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6 lg:p-8">
      <Link
        to="/connectors"
        className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="h-4 w-4" /> Back to catalog
      </Link>

      <PageHeader
        eyebrow={
          <span className="inline-flex items-center gap-2">
            <span>Connector</span>
            {latest ? lifecyclePill(latest.lifecycle) : null}
          </span>
        }
        title={pkg.display_name}
        description={`Published by ${pkg.vendor}`}
        actions={
          <>
            <Button
              variant="outline"
              onClick={() => navigate({ to: "/admin/packages" })}
            >
              <Package className="mr-1.5 h-4 w-4" /> Manage in admin
            </Button>
            <Button
              variant="outline"
              onClick={() => navigate({ to: "/connections/new" })}
            >
              <Sparkles className="mr-1.5 h-4 w-4" /> New connection
            </Button>
            <Button
              className="bg-brand hover:bg-brand/90 text-brand-foreground"
              disabled
              title="Test capability lands with §2.5 (spec browser)"
            >
              <Play className="mr-1.5 h-4 w-4" /> Test capability
            </Button>
          </>
        }
      />

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="space-y-6 min-w-0">
          {/* --- Identity card ------------------------------------------- */}
          <Card className="border-border/60">
            <CardContent className="p-5 space-y-4">
              <div className="flex items-start gap-4">
                <div className="flex h-14 w-14 items-center justify-center rounded-xl border border-border/60 bg-brand-soft/50 text-brand">
                  <ProviderIcon provider={pkg.vendor} className="h-7 w-7" />
                </div>
                <div className="min-w-0 space-y-1">
                  <div className="font-mono text-xs text-muted-foreground">
                    {pkg.name}
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                    {latest ? <span>v{latest.version}</span> : <span>no versions</span>}
                    <span>·</span>
                    <span>{pkg.vendor}</span>
                    <span>·</span>
                    <span>registered {formatShortDateTime(pkg.created_at)}</span>
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3 pt-2 sm:grid-cols-4">
                {[
                  {
                    label: "Latest version",
                    value: latest ? `v${latest.version}` : "—",
                  },
                  {
                    label: "Versions",
                    value: versionsQuery.isLoading
                      ? "…"
                      : `${versions.length}`,
                  },
                  { label: "Vendor", value: pkg.vendor },
                  {
                    label: "Installed",
                    value: instancesQuery.isLoading
                      ? "…"
                      : `${instances.length}`,
                  },
                ].map((s) => (
                  <div
                    key={s.label}
                    className="rounded-md border border-border/60 bg-muted/20 p-3"
                  >
                    <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
                      {s.label}
                    </div>
                    <div className="mt-1 font-medium">{s.value}</div>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>

          {/* --- Capabilities --------------------------------------------- */}
          <Card className="border-border/60">
            <CardContent className="p-5 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="font-display text-lg">Capabilities</h3>
                {latest ? (
                  <span className="text-xs text-muted-foreground">
                    v{latest.version}
                  </span>
                ) : null}
              </div>
              {versionsQuery.error ? (
                <InlineError
                  message="Couldn't load capabilities."
                  error={versionsQuery.error}
                />
              ) : versionsQuery.isLoading ? (
                <div className="h-20 rounded-md border border-dashed border-border/60 animate-pulse bg-muted/10" />
              ) : (
                <>
                  <CapabilityList
                    capabilities={latest?.capabilities ?? []}
                    emptyHint="No versions published yet, so there are no capabilities to show."
                  />
                  {hasInboundCapability(latest?.capabilities ?? []) ? (
                    <InboundCapabilityNote />
                  ) : null}
                </>
              )}
            </CardContent>
          </Card>

          {/* --- Versions table ------------------------------------------ */}
          <Card className="border-border/60">
            <CardContent className="p-5 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="font-display text-lg">Versions</h3>
                <span className="text-xs text-muted-foreground">
                  {versionsQuery.isLoading
                    ? "loading…"
                    : `${versions.length} published`}
                </span>
              </div>
              {versionsQuery.error ? (
                <InlineError
                  message="Couldn't load version history."
                  error={versionsQuery.error}
                />
              ) : versionsQuery.isLoading ? (
                <div className="h-20 rounded-md border border-dashed border-border/60 animate-pulse bg-muted/10" />
              ) : versions.length === 0 ? (
                <EmptyBlock
                  title="No versions published"
                  body="Upload a signed wheel to publish the first version."
                />
              ) : (
                <div className="divide-y divide-border/60 rounded-lg border border-border/60 overflow-hidden">
                  {versions.map((v) => (
                    <div
                      key={v.id}
                      className="flex items-center justify-between px-4 py-2.5 text-sm hover:bg-muted/30"
                    >
                      <div className="flex min-w-0 items-center gap-3">
                        <span className="rounded bg-brand-soft px-2 py-0.5 font-mono text-[11px] text-brand">
                          v{v.version}
                        </span>
                        {lifecyclePill(v.lifecycle)}
                        {v.wheel_filename ? (
                          <span className="truncate font-mono text-[11px] text-muted-foreground">
                            {v.wheel_filename}
                          </span>
                        ) : null}
                      </div>
                      <div className="flex shrink-0 items-center gap-3 text-xs text-muted-foreground">
                        {v.signature_verified ? (
                          <span className="inline-flex items-center gap-1 text-success">
                            <ShieldCheck className="h-3.5 w-3.5" />
                            verified
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1">
                            <ShieldAlert className="h-3.5 w-3.5" />
                            unverified
                          </span>
                        )}
                        <span>{formatShortDateTime(v.created_at)}</span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          {/* --- Instances table ---------------------------------------- */}
          <Card className="border-border/60">
            <CardContent className="p-5 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="font-display text-lg">Instances</h3>
                <span className="text-xs text-muted-foreground">
                  {instancesQuery.isLoading
                    ? "loading…"
                    : `${instances.length} in this workspace`}
                </span>
              </div>
              {instancesQuery.error ? (
                <InlineError
                  message="Couldn't load instances."
                  error={instancesQuery.error}
                />
              ) : instancesQuery.isLoading ? (
                <div className="h-16 rounded-md border border-dashed border-border/60 animate-pulse bg-muted/10" />
              ) : instances.length === 0 ? (
                <EmptyBlock
                  title="No instances yet"
                  body="Create a connection to spin one up."
                />
              ) : (
                <div className="divide-y divide-border/60 rounded-lg border border-border/60 overflow-hidden">
                  {instances.map((i: ConnectorInstance) => (
                    <div
                      key={i.id}
                      className="flex items-center justify-between px-4 py-3 text-sm hover:bg-muted/30"
                    >
                      <div className="flex items-center gap-3">
                        <div className="flex h-8 w-8 items-center justify-center rounded-md border border-border/60 bg-brand-soft/40 text-brand">
                          <Boxes className="h-4 w-4" />
                        </div>
                        <div>
                          <div className="font-medium">{i.display_name}</div>
                          <div className="font-mono text-[11px] text-muted-foreground">
                            {i.id} · v{i.package_version}
                          </div>
                        </div>
                      </div>
                      <div className="flex items-center gap-3">
                        <span className="text-xs text-muted-foreground">
                          updated {formatShortDateTime(i.updated_at)}
                        </span>
                        <StatusBadge status={instanceBadgeStatus(i.state)} />
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* --- Governance sidebar ---------------------------------------- */}
        <aside className="lg:sticky lg:top-6 h-fit space-y-3">
          <div className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
            Governance
          </div>
          <Card className="border-border/60">
            <CardContent className="p-4 space-y-3 text-sm">
              <div className="flex items-start gap-2">
                {latest?.signature_verified ? (
                  <ShieldCheck className="h-4 w-4 text-success shrink-0 mt-0.5" />
                ) : (
                  <ShieldAlert className="h-4 w-4 text-muted-foreground shrink-0 mt-0.5" />
                )}
                <div>
                  <div className="font-medium">
                    {latest?.signature_verified
                      ? "Signed & verified"
                      : "Signature pending"}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {latest?.signature_verifier
                      ? `Verified by ${latest.signature_verifier}.`
                      : "The control plane records Sigstore signatures at publish time. Unsigned versions can still be pulled but will surface here as unverified."}
                  </div>
                </div>
              </div>
              <div className="rounded-md border border-border/60 bg-muted/20 p-3 text-xs space-y-1">
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Latest lifecycle</span>
                  <span className="font-medium uppercase">
                    {latest?.lifecycle ?? "—"}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Wheel</span>
                  <span className="font-mono">
                    {latest?.wheel_sha256
                      ? `${latest.wheel_sha256.slice(0, 12)}…`
                      : "—"}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Size</span>
                  <span className="font-medium">
                    {latest?.wheel_size
                      ? `${(latest.wheel_size / 1024).toFixed(1)} KB`
                      : "—"}
                  </span>
                </div>
              </div>
            </CardContent>
          </Card>
        </aside>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Small presentational helpers
// ---------------------------------------------------------------------------

function SkeletonShell() {
  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6 lg:p-8">
      <div className="h-4 w-32 rounded bg-muted/40 animate-pulse" />
      <div className="h-16 rounded bg-muted/30 animate-pulse" />
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="space-y-6">
          <div className="h-40 rounded-lg border border-border/60 bg-muted/10 animate-pulse" />
          <div className="h-40 rounded-lg border border-border/60 bg-muted/10 animate-pulse" />
          <div className="h-32 rounded-lg border border-border/60 bg-muted/10 animate-pulse" />
        </div>
        <div className="h-48 rounded-lg border border-border/60 bg-muted/10 animate-pulse" />
      </div>
    </div>
  );
}

function ErrorShell(props: { title: string; error: ApiError }) {
  return (
    <div className="mx-auto max-w-3xl space-y-4 p-6 lg:p-8">
      <Link
        to="/connectors"
        className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="h-4 w-4" /> Back to catalog
      </Link>
      <Card className="border-destructive/40">
        <CardContent className="p-6 space-y-2">
          <div className="font-display text-lg text-destructive">
            {props.title}
          </div>
          <p className="text-sm text-muted-foreground">
            {props.error.detail ?? props.error.message}
          </p>
        </CardContent>
      </Card>
    </div>
  );
}

function InlineError(props: { message: string; error: ApiError }) {
  return (
    <div className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm">
      <div className="font-medium text-destructive">{props.message}</div>
      <div className="text-xs text-muted-foreground">
        {props.error.detail ?? props.error.message}
      </div>
    </div>
  );
}

function EmptyBlock(props: { title: string; body: string }) {
  return (
    <div className="rounded-md border border-dashed border-border/60 p-6 text-center text-sm">
      <div className="font-medium">{props.title}</div>
      <p className="mt-1 text-xs text-muted-foreground">{props.body}</p>
    </div>
  );
}