/**
 * Route: /alerts — pages 7.5 (MVP) and 7.6 (C5.7) of the console.
 *
 * Wiring plan reference: docs/web-console/web-console-api-plan.md §11.L2, rows 7.5
 * (Active) and 7.6 (Silenced).
 *
 * Data comes from:
 *   - GET /v1/alerts/active                                    via useAlertsActive()
 *   - GET /v1/alerts?active=false&silenced=true&inhibited=true via useAlerts()
 *
 * The wire shape is Alertmanager-derived (see
 * services/control-plane-api/src/control_plane_api/routers/alerts.py
 * :: AlertOut). `fingerprint` is the stable row id; `severity` is
 * lifted from `labels` by the server; `annotations.summary` /
 * `annotations.description` carry the human-readable copy.
 *
 * Server-side filtering is limited (the alerts router forwards
 * `active` / `silenced` / `inhibited` bools to Alertmanager). The
 * toolbar's severity chip + search box are therefore client-side
 * only. Alertmanager itself remains the source of truth; this page
 * is a read-only view — silence / ack flows land in a later slice
 * once the router grows POST /v1/alerts/{fingerprint}/silence.
 *
 * On the Silenced tab we ask the server for the full set with
 * `active=false` and then keep only rows whose Alertmanager
 * `status.state !== "active"` (i.e. `suppressed`). Alertmanager
 * doesn't retain resolved-alert history, so a true post-mortem
 * timeline ("which alerts fired last week and when did they
 * resolve?") isn't shipped here — that needs a control-plane
 * side alert-event log, which is a future server change.
 *
 * When Alertmanager isn't configured the router returns 503 with
 * `code: "alertmanager_not_configured"`; we surface that as an
 * inline banner rather than a red error state, because it's a
 * deployment gap not an outage.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  Bell,
  BellOff,
  Filter,
  Search,
  RefreshCw,
  SlidersHorizontal,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui/tabs";
import {
  useAlerts,
  useAlertsActive,
  isAlertmanagerNotConfigured,
} from "@/lib/api/hooks";
import type { ApiError } from "@/lib/api/client";
import type { Alert as AlertRow } from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/alerts")({
  head: () => ({
    meta: [
      { title: "Alerts · plumbr" },
      {
        name: "description",
        content: "Every alert the control plane's Alertmanager knows about.",
      },
    ],
  }),
  component: AlertsPage,
});

// Severity chip order — anything else falls into "other".
const SEVERITIES = ["critical", "warning", "info"] as const;
type Severity = (typeof SEVERITIES)[number] | "all";

// The two tabs we ship today. "silenced" is the honest name for
// what Alertmanager calls a `suppressed` row (silenced or inhibited);
// it is NOT a resolved-alert history, because Alertmanager doesn't
// retain resolved-state timestamps.
type TabKey = "active" | "silenced";

function alertTitle(a: AlertRow): string {
  return (
    a.annotations?.summary ?? a.labels?.alertname ?? a.fingerprint.slice(0, 12)
  );
}

function alertDetail(a: AlertRow): string | undefined {
  return a.annotations?.description;
}

function severityClass(sev: string | null | undefined): string {
  switch (sev) {
    case "critical":
      return "bg-destructive/10 text-destructive ring-destructive/30";
    case "warning":
      return "bg-warning/10 text-warning ring-warning/30";
    case "info":
      return "bg-brand-soft text-brand ring-brand/30";
    default:
      return "bg-muted text-muted-foreground ring-border";
  }
}

// A row is "silenced" (from the operator's point of view) if Alertmanager
// tags it as suppressed OR the row carries a non-empty `silenced_by` /
// `inhibited_by` list. The state string is the primary signal; the id
// lists are the belt-and-braces fallback for older upstream builds.
function isSuppressed(a: AlertRow): boolean {
  const state = a.status?.state;
  if (state && state !== "active") return true;
  if ((a.status?.silenced_by?.length ?? 0) > 0) return true;
  if ((a.status?.inhibited_by?.length ?? 0) > 0) return true;
  return false;
}

// ---------------------------------------------------------------------------
// Page shell — tabs + shared header. Both tabs share the "not configured"
// banner path because that state is a property of the deployment, not the
// individual query. The refresh button drives whichever tab is active.
// ---------------------------------------------------------------------------

function AlertsPage() {
  const [tab, setTab] = useState<TabKey>("active");

  const activeQ = useAlertsActive();
  // Ask the server for everything that isn't currently firing. We keep
  // silenced + inhibited on so the response includes both flavours of
  // "suppressed" — a client-side pass then drops any row Alertmanager
  // still reports as active (there shouldn't be any, but the API
  // contract doesn't strictly forbid it).
  const silencedQ = useAlerts(
    { active: false, silenced: true, inhibited: true },
    { enabled: tab === "silenced" },
  );

  const notConfigured =
    isAlertmanagerNotConfigured(activeQ.error) ||
    isAlertmanagerNotConfigured(silencedQ.error);

  const refreshing =
    tab === "active" ? activeQ.isFetching : silencedQ.isFetching;
  const onRefresh = () => {
    if (tab === "active") activeQ.refetch();
    else silencedQ.refetch();
  };

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Runtime"
        title="Alerts"
        description="Every alert Alertmanager knows about — firing now, plus what operators have silenced."
        actions={
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" asChild>
              <Link to="/admin/settings">
                <SlidersHorizontal className="mr-1.5 h-4 w-4" />
                Configure alert routing
              </Link>
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={onRefresh}
              disabled={refreshing}
            >
              <RefreshCw
                className={cn("mr-1.5 h-4 w-4", refreshing && "animate-spin")}
              />
              Refresh
            </Button>
          </div>
        }
      />

      {notConfigured && (
        <Alert>
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>Alertmanager isn't configured</AlertTitle>
          <AlertDescription>
            Set{" "}
            <code className="rounded bg-muted px-1">
              CF_CONTROL_ALERTMANAGER_URL
            </code>{" "}
            on the control-plane API service and restart to see alerts here.
          </AlertDescription>
        </Alert>
      )}

      <Tabs value={tab} onValueChange={(v) => setTab(v as TabKey)}>
        <TabsList>
          <TabsTrigger value="active" className="gap-1.5">
            <Bell className="h-3.5 w-3.5" />
            Active
            <span className="rounded bg-muted/60 px-1 font-mono text-[10px]">
              {activeQ.data?.length ?? 0}
            </span>
          </TabsTrigger>
          <TabsTrigger value="silenced" className="gap-1.5">
            <BellOff className="h-3.5 w-3.5" />
            Silenced
            <span className="rounded bg-muted/60 px-1 font-mono text-[10px]">
              {(silencedQ.data ?? []).filter(isSuppressed).length}
            </span>
          </TabsTrigger>
        </TabsList>

        <TabsContent value="active" className="mt-4">
          <AlertsList
            rows={activeQ.data ?? []}
            isLoading={activeQ.isLoading}
            error={activeQ.error}
            notConfigured={notConfigured}
            kind="active"
          />
        </TabsContent>

        <TabsContent value="silenced" className="mt-4">
          <AlertsList
            rows={(silencedQ.data ?? []).filter(isSuppressed)}
            isLoading={silencedQ.isLoading}
            error={silencedQ.error}
            notConfigured={notConfigured}
            kind="silenced"
          />
        </TabsContent>
      </Tabs>
    </div>
  );
}

// ---------------------------------------------------------------------------
// AlertsList — the toolbar + row list. Rendered once per tab; each
// instance owns its own search + severity filter so switching tabs
// doesn't reset the other tab's toolbar state.
// ---------------------------------------------------------------------------

function AlertsList({
  rows,
  isLoading,
  error,
  notConfigured,
  kind,
}: {
  rows: AlertRow[];
  isLoading: boolean;
  error: ApiError | null;
  notConfigured: boolean;
  kind: "active" | "silenced";
}) {
  const [q, setQ] = useState("");
  const [severity, setSeverity] = useState<Severity>("all");

  const counts = useMemo(() => {
    const acc: Record<string, number> = { all: rows.length };
    for (const a of rows) {
      const sev = a.severity ?? "other";
      acc[sev] = (acc[sev] ?? 0) + 1;
    }
    return acc;
  }, [rows]);

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return rows.filter((a) => {
      if (severity !== "all" && (a.severity ?? "other") !== severity) {
        return false;
      }
      if (!needle) return true;
      const hay = [
        a.fingerprint,
        a.severity ?? "",
        alertTitle(a),
        alertDetail(a) ?? "",
        ...Object.entries(a.labels ?? {}).map(([k, v]) => `${k}=${v}`),
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(needle);
    });
  }, [rows, q, severity]);

  return (
    <div className="space-y-4">
      {error && !notConfigured && (
        <Alert variant="destructive">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>Could not load alerts</AlertTitle>
          <AlertDescription>
            {error.status}: {error.title}
            {error.detail ? ` — ${error.detail}` : ""}
          </AlertDescription>
        </Alert>
      )}

      <Card>
        <CardContent className="space-y-4 p-4">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative min-w-[220px] flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Search fingerprint, label, summary…"
                className="h-9 pl-9"
              />
            </div>
            <div className="flex items-center gap-1 rounded-md border border-border/60 bg-muted/30 p-1 text-xs">
              <Filter className="ml-1 h-3.5 w-3.5 text-muted-foreground" />
              <SeverityChip
                label="All"
                active={severity === "all"}
                count={counts.all ?? 0}
                onClick={() => setSeverity("all")}
              />
              {SEVERITIES.map((s) => (
                <SeverityChip
                  key={s}
                  label={s}
                  active={severity === s}
                  count={counts[s] ?? 0}
                  onClick={() => setSeverity(s)}
                />
              ))}
            </div>
          </div>

          {isLoading && (
            <div className="p-8 text-center text-sm text-muted-foreground">
              Loading alerts…
            </div>
          )}

          {!isLoading && !error && filtered.length === 0 && (
            <EmptyState kind={kind} hasRowsButFiltered={rows.length > 0} />
          )}

          {filtered.length > 0 && (
            <div className="divide-y divide-border/60 overflow-hidden rounded-md border border-border/60">
              {filtered.map((a) => (
                <AlertRowView key={a.fingerprint} row={a} kind={kind} />
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function EmptyState({
  kind,
  hasRowsButFiltered,
}: {
  kind: "active" | "silenced";
  hasRowsButFiltered: boolean;
}) {
  const Icon = kind === "active" ? Bell : BellOff;
  const heading =
    kind === "active" ? "All quiet." : "Nothing silenced right now.";
  const body = hasRowsButFiltered
    ? "No alerts match the current filter."
    : kind === "active"
      ? "No alerts are firing right now."
      : "No alerts are silenced or inhibited. When operators silence a firing alert, it will show up here.";

  return (
    <div className="flex flex-col items-center gap-2 p-10 text-center">
      <Icon className="h-6 w-6 text-muted-foreground" />
      <div className="text-sm font-medium">{heading}</div>
      <div className="text-xs text-muted-foreground">{body}</div>
    </div>
  );
}

function SeverityChip(props: {
  label: string;
  active: boolean;
  count: number;
  onClick: () => void;
}) {
  return (
    <button
      onClick={props.onClick}
      className={cn(
        "flex items-center gap-1.5 rounded px-2 py-1 text-xs capitalize transition",
        props.active
          ? "bg-background text-foreground shadow-sm"
          : "text-muted-foreground hover:text-foreground",
      )}
    >
      {props.label}
      <span className="rounded bg-muted/60 px-1 font-mono text-[10px]">
        {props.count}
      </span>
    </button>
  );
}

function AlertRowView({
  row,
  kind,
}: {
  row: AlertRow;
  kind: "active" | "silenced";
}) {
  const title = alertTitle(row);
  const detail = alertDetail(row);
  const sev = row.severity ?? "other";
  const labels = Object.entries(row.labels ?? {})
    .filter(([k]) => k !== "severity" && k !== "alertname")
    .slice(0, 6);

  const silencedBy = row.status?.silenced_by ?? [];
  const inhibitedBy = row.status?.inhibited_by ?? [];

  return (
    <div className="flex flex-col gap-2 bg-background/40 px-4 py-3 hover:bg-muted/20">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span
              className={cn(
                "rounded px-1.5 py-0.5 text-[10px] font-mono uppercase ring-1 ring-inset",
                severityClass(row.severity),
              )}
            >
              {sev}
            </span>
            <span className="truncate text-sm font-medium">{title}</span>
            {kind === "silenced" && (
              <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] uppercase text-muted-foreground ring-1 ring-inset ring-border">
                {silencedBy.length > 0 ? "silenced" : "inhibited"}
              </span>
            )}
          </div>
          {detail && (
            <div className="mt-1 line-clamp-2 text-xs text-muted-foreground">
              {detail}
            </div>
          )}
          {kind === "silenced" && silencedBy.length > 0 && (
            <div className="mt-1 text-[11px] text-muted-foreground">
              Silence id{silencedBy.length > 1 ? "s" : ""}:{" "}
              <span className="font-mono">{silencedBy.join(", ")}</span>
            </div>
          )}
          {kind === "silenced" && inhibitedBy.length > 0 && (
            <div className="mt-1 text-[11px] text-muted-foreground">
              Inhibited by:{" "}
              <span className="font-mono">{inhibitedBy.join(", ")}</span>
            </div>
          )}
        </div>
        <div className="shrink-0 text-right text-[11px] text-muted-foreground">
          <div>
            {kind === "active" ? "Firing" : "Started"}{" "}
            {formatRelative(row.starts_at)}
          </div>
          <div className="font-mono">{row.fingerprint.slice(0, 12)}</div>
        </div>
      </div>
      {labels.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {labels.map(([k, v]) => (
            <span
              key={k}
              className="rounded bg-muted/40 px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground"
            >
              {k}={v}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
