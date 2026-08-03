/**
 * Route 1.3 — Dashboard (Overview).
 *
 * First Layer-2 conversion per `docs/web-console/web-console-api-plan.md` §11.L2.
 * Everything on this page reads from the control-plane over the Layer-1
 * plumbing in `src/lib/api/{client,schemas,hooks}.ts`. No mock imports.
 *
 * Endpoints exercised:
 *   - GET /v1/system/version        (useSystemVersion)   — header chip
 *   - GET /v1/connectors            (useConnectorInstances) — active count
 *   - GET /v1/runs?limit=100        (useRuns)            — success rate + recent
 *   - GET /v1/alerts/active         (useAlertsActive)    — active alerts panel
 *
 * The Approvals-inbox / DLQ panels shipped with the Lovable template
 * are intentionally NOT wired here yet: their routes will convert in
 * their own slices (§4.3 approvals, §7.1 DLQ) and calling those
 * endpoints from the dashboard would double the surface area of this
 * commit. The fourth stat tile and the right-column panel therefore
 * surface Active alerts, which IS a wired MVP endpoint (§7.5).
 */

import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  Boxes,
  Plug,
  Sparkles,
} from "lucide-react";

import { PageHeader } from "@/components/page-header";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { ApiError } from "@/lib/api/client";
import {
  isAlertmanagerNotConfigured,
  useAlertsActive,
  useConnectorInstances,
  useRuns,
  useSystemVersion,
} from "@/lib/api/hooks";
import type { Alert, ConnectorInstance, Run } from "@/lib/api/schemas";

export const Route = createFileRoute("/")({
  head: () => ({
    meta: [
      { title: "Dashboard · plumbr" },
      { name: "description", content: "Live snapshot of your reinvention.ai connectors." },
    ],
  }),
  component: Overview,
});

// ---------------------------------------------------------------------------
// Small building blocks
// ---------------------------------------------------------------------------

function Stat(props: {
  label: string;
  value: string | number;
  hint?: string;
  icon: React.ComponentType<{ className?: string }>;
  href: string;
  loading?: boolean;
  error?: ApiError | null;
}) {
  const { label, value, hint, icon: Icon, href, loading, error } = props;
  return (
    <Link to={href} className="group">
      <Card className="border-border/60 transition hover:border-brand/40 hover:shadow-[var(--shadow-glow)]">
        <CardHeader className="flex flex-row items-center justify-between pb-2 space-y-0">
          <CardTitle className="text-sm font-medium text-muted-foreground">
            {label}
          </CardTitle>
          <Icon className="h-4 w-4 text-brand" />
        </CardHeader>
        <CardContent>
          <div className="flex items-baseline justify-between">
            <div className="font-display text-3xl">
              {loading ? <span className="text-muted-foreground">…</span> : error ? "—" : value}
            </div>
            {hint && !loading && !error && (
              <span className="text-xs text-muted-foreground">{hint}</span>
            )}
          </div>
          <div className="mt-1 flex items-center gap-1 text-xs text-muted-foreground group-hover:text-brand transition">
            {error ? (
              <span className="text-destructive">{error.title}</span>
            ) : (
              <>
                View <ArrowUpRight className="h-3 w-3" />
              </>
            )}
          </div>
        </CardContent>
      </Card>
    </Link>
  );
}

// ---------------------------------------------------------------------------
// Derivations
// ---------------------------------------------------------------------------

const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;

function isTerminal(status: string): boolean {
  return status === "succeeded" || status === "failed" || status === "cancelled";
}

function computeSuccessRate(runs: readonly Run[]): { rate: number | null; total: number } {
  const cutoff = Date.now() - SEVEN_DAYS_MS;
  const recentTerminal = runs.filter((r) => {
    if (!isTerminal(r.status)) return false;
    const startedAt = Date.parse(r.started_at);
    return Number.isFinite(startedAt) && startedAt >= cutoff;
  });
  if (recentTerminal.length === 0) return { rate: null, total: 0 };
  const successes = recentTerminal.filter((r) => r.status === "succeeded").length;
  return { rate: Math.round((successes / recentTerminal.length) * 1000) / 10, total: recentTerminal.length };
}

function countActive(instances: readonly ConnectorInstance[]): number {
  return instances.filter((i) => i.state === "active").length;
}

function formatDurationMs(started: string, finished: string | null | undefined): string {
  if (!finished) return "—";
  const a = Date.parse(started);
  const b = Date.parse(finished);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return "—";
  return `${((b - a) / 1000).toFixed(2)}s`;
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function Overview() {
  const navigate = useNavigate();
  const versionQ = useSystemVersion();
  const instancesQ = useConnectorInstances();
  // 100 rows is plenty for a 7-day rolling window on a demo tenant; the
  // runs list page will do proper cursor pagination.
  const runsQ = useRuns({ limit: 100 });
  const alertsQ = useAlertsActive();

  const instances = instancesQ.data ?? [];
  const runs: Run[] = runsQ.data?.items ?? [];
  const alerts: Alert[] = alertsQ.data ?? [];

  // Alertmanager is optional: when CF_CONTROL_ALERTMANAGER_URL is unset the
  // control-plane returns 503 with code="alertmanager_not_configured". That is
  // an expected operational state, not an error — surface "n/a" on the tile
  // and a muted note in the side card instead of a red failure banner.
  const alertsUnconfigured = isAlertmanagerNotConfigured(alertsQ.error);
  const alertsRealError = alertsQ.error && !alertsUnconfigured ? alertsQ.error : null;

  const activeInstances = countActive(instances);
  const { rate, total: successBase } = computeSuccessRate(runs);

  return (
    <div className="mx-auto max-w-7xl space-y-8 p-6 lg:p-8">
      <PageHeader
        eyebrow="Overview"
        title="Your connectors, at a glance."
        description={
          versionQ.data
            ? `Connected to ${versionQ.data.service} v${versionQ.data.version}.`
            : versionQ.isLoading
              ? "Connecting to control plane…"
              : versionQ.error
                ? `Control plane unreachable: ${versionQ.error.title}`
                : "Every connector, connection, and run — one control plane."
        }
        actions={
          <>
            <Button variant="outline" onClick={() => navigate({ to: "/runs" })}>
              Open runs
            </Button>
            <Button
              onClick={() => navigate({ to: "/connections/new" })}
              className="bg-brand hover:bg-brand/90 text-brand-foreground"
            >
              <Sparkles className="mr-1.5 h-4 w-4" /> New connection
            </Button>
          </>
        }
      />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat
          label="Active instances"
          value={activeInstances}
          hint={`of ${instances.length}`}
          icon={Boxes}
          href="/connectors"
          loading={instancesQ.isLoading}
          error={instancesQ.error ?? null}
        />
        <Stat
          label="Connections"
          value={instances.length}
          icon={Plug}
          href="/connections"
          loading={instancesQ.isLoading}
          error={instancesQ.error ?? null}
        />
        <Stat
          label="Run success (7d)"
          value={rate === null ? "n/a" : `${rate}%`}
          hint={successBase > 0 ? `${successBase} runs` : "no runs"}
          icon={Activity}
          href="/runs"
          loading={runsQ.isLoading}
          error={runsQ.error ?? null}
        />
        <Stat
          label="Active alerts"
          value={alertsUnconfigured ? "n/a" : alerts.length}
          hint={alertsUnconfigured ? "Alertmanager not configured" : undefined}
          icon={AlertTriangle}
          href="/alerts"
          loading={alertsQ.isLoading}
          error={alertsRealError}
        />
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="font-display text-2xl font-normal">Recent runs</CardTitle>
            <Button variant="ghost" size="sm" asChild>
              <Link to="/runs">All runs →</Link>
            </Button>
          </CardHeader>
          <CardContent className="space-y-1">
            {runsQ.isLoading && (
              <div className="px-2 py-2 text-sm text-muted-foreground">Loading…</div>
            )}
            {runsQ.error && (
              <div className="px-2 py-2 text-sm text-destructive">
                {runsQ.error.title}
                {runsQ.error.detail ? ` — ${runsQ.error.detail}` : ""}
              </div>
            )}
            {!runsQ.isLoading && !runsQ.error && runs.length === 0 && (
              <div className="px-2 py-2 text-sm text-muted-foreground">
                No runs yet. Dispatch a connector from{" "}
                <Link to="/connectors" className="text-brand hover:underline">
                  the catalog
                </Link>
                .
              </div>
            )}
            {runs.slice(0, 6).map((r) => (
              <Link
                key={r.id}
                to="/runs/$runId"
                params={{ runId: r.id }}
                className="flex items-center justify-between rounded-md px-2 py-2 text-sm hover:bg-muted/60"
              >
                <div className="flex items-center gap-3 min-w-0">
                  <StatusBadge status={r.status} />
                  <span className="font-mono text-xs text-muted-foreground w-24 truncate">
                    {r.id}
                  </span>
                  <span className="truncate">{r.capability}</span>
                </div>
                <div className="flex items-center gap-4 text-xs text-muted-foreground">
                  <span>attempt {r.attempts}</span>
                  <span className="font-mono">
                    {formatDurationMs(r.started_at, r.finished_at)}
                  </span>
                </div>
              </Link>
            ))}
          </CardContent>
        </Card>

        <div className="space-y-6">
          <Card>
            <CardHeader className="flex flex-row items-center justify-between">
              <CardTitle className="font-display text-lg font-normal inline-flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 text-brand" /> Active alerts
              </CardTitle>
              <Button variant="ghost" size="sm" asChild>
                <Link to="/dlq">Open →</Link>
              </Button>
            </CardHeader>
            <CardContent className="space-y-2 text-sm">
              {alertsQ.isLoading && (
                <div className="text-xs text-muted-foreground">Loading…</div>
              )}
              {alertsUnconfigured && (
                <div className="text-xs text-muted-foreground">
                  Alertmanager isn't configured on this environment.
                </div>
              )}
              {alertsRealError && (
                <div className="text-xs text-destructive">
                  {alertsRealError.title}
                </div>
              )}
              {!alertsQ.isLoading && !alertsQ.error && alerts.length === 0 && (
                <div className="text-xs text-muted-foreground">All quiet.</div>
              )}
              {alerts.slice(0, 5).map((a) => (
                <div key={a.id} className="rounded-md border border-border/60 p-2.5">
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-[11px] text-muted-foreground">
                      {a.id}
                    </span>
                    <span className="rounded bg-brand-soft px-1.5 py-0.5 font-mono text-[10px] text-brand">
                      {a.severity}
                    </span>
                  </div>
                  <div className="mt-0.5 truncate">{a.title}</div>
                  {a.detail && (
                    <div className="mt-0.5 truncate text-xs text-muted-foreground">
                      {a.detail}
                    </div>
                  )}
                </div>
              ))}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
