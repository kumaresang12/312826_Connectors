/**
 * Route: /traces — page 10.1 of the console (Batch C5.6).
 *
 * Wiring plan reference: docs/web-console/UI.md row 10.1
 * ("Traces list — NEW-HOOK, `traces.tsx` (new), P3") and the C5.6
 * status block.
 *
 * Endpoint wired (see services/control-plane-api/src/
 * control_plane_api/routers/traces.py):
 *
 *   - GET /v1/traces?run=<run_id>&limit=<n>
 *     → useTracesByRun → TraceSearchResponse { traces: TraceSummary[] }
 *
 * The traces router proxies Tempo (or a Jaeger-compat backend).
 * Both endpoints return 503 with `code: "tempo_not_configured"`
 * when `CF_CONTROL_TEMPO_URL` isn't set — we surface that as a
 * muted inline banner (parity with `alerts.tsx` for Alertmanager).
 *
 * UX shape (mirrors `mcp.invocations.tsx`):
 *   - PageHeader with a Refresh action.
 *   - Filter bar (run id + limit) with drafted-then-applied inputs.
 *   - Empty state when no `run` has been searched yet.
 *   - Table one row per trace. Row click navigates to the detail
 *     route `/traces/$traceId`.
 *
 * Server-side filtering is limited to `cf.run.id` because the plumbr
 * runtime tags spans with it and that's the only user story the
 * console needs to service today. Grafana is the right place for
 * arbitrary TraceQL.
 */

import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import {
  Activity,
  Filter,
  RefreshCw,
  Search,
  Waypoints,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { isTempoNotConfigured, useTracesByRun } from "@/lib/api/hooks";
import type { TraceSummary } from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/traces")({
  head: () => ({
    meta: [
      { title: "Traces \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Search distributed traces by run id via the control plane's Tempo proxy.",
      },
    ],
  }),
  component: TracesPage,
});


// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/**
 * Format Tempo's `start_time_unix_nano` (a 19-digit int, delivered as
 * a string to avoid JS Number precision loss) as an ISO timestamp.
 *
 * We divide the nanosecond string down to milliseconds using BigInt so
 * the wide value survives the round-trip; the JS `Date` constructor
 * only needs millisecond precision anyway. Returns `null` for anything
 * unparseable so callers can fall back to a dash.
 */
function formatStartTime(nanos: string | null | undefined): string | null {
  if (!nanos) return null;
  try {
    const ms = Number(BigInt(nanos) / 1_000_000n);
    if (!Number.isFinite(ms) || ms <= 0) return null;
    return new Date(ms).toISOString();
  } catch {
    return null;
  }
}

/** Format `duration_ms` with a sensible unit. */
function formatDurationMs(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "\u2014";
  if (ms < 1) return `${(ms * 1000).toFixed(0)} \u00b5s`;
  if (ms < 1000) return `${ms.toFixed(1)} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function TracesPage() {
  const navigate = useNavigate();

  // Drafted-then-applied filter inputs (parity with audit.tsx /
  // mcp.invocations.tsx). Nothing fires until the operator clicks
  // Apply — Tempo search is not free, and typing a run id one char at
  // a time would issue a query per keystroke.
  const [draftRun, setDraftRun] = useState("");
  const [draftLimit, setDraftLimit] = useState<string>("20");
  const [appliedRun, setAppliedRun] = useState<string>("");
  const [appliedLimit, setAppliedLimit] = useState<number>(20);

  const q = useTracesByRun(appliedRun || undefined, appliedLimit);
  const notConfigured = isTempoNotConfigured(q.error);

  const traces: TraceSummary[] = useMemo(
    () => q.data?.traces ?? [],
    [q.data],
  );

  const apply = () => {
    setAppliedRun(draftRun.trim());
    const parsed = Number.parseInt(draftLimit, 10);
    if (Number.isFinite(parsed) && parsed >= 1 && parsed <= 200) {
      setAppliedLimit(parsed);
    } else {
      setAppliedLimit(20);
      setDraftLimit("20");
    }
  };

  const clear = () => {
    setDraftRun("");
    setDraftLimit("20");
    setAppliedRun("");
    setAppliedLimit(20);
  };

  const hasFilter = appliedRun.length > 0;
  const showingEmpty = hasFilter && !q.isLoading && !q.isError && traces.length === 0;
  const showingInitial = !hasFilter && !q.isLoading;

  return (
    <div className="flex flex-col gap-6 p-6">
      <PageHeader
        icon={Waypoints}
        title="Traces"
        description="Search distributed traces by run id. Tempo (or Jaeger-compat) is the upstream; the console proxies through the control plane."
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => q.refetch()}
            disabled={!hasFilter || q.isFetching || notConfigured}
          >
            <RefreshCw
              className={cn("mr-2 h-4 w-4", q.isFetching && "animate-spin")}
            />
            Refresh
          </Button>
        }
      />

      {notConfigured ? (
        <Alert>
          <AlertTitle>Tracing backend not configured</AlertTitle>
          <AlertDescription>
            The control plane returned{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-xs">
              tempo_not_configured
            </code>
            . Set <code className="rounded bg-muted px-1 py-0.5 text-xs">CF_CONTROL_TEMPO_URL</code>{" "}
            on the gateway to a Tempo (or Jaeger-compat) endpoint that carries
            spans tagged with <code>cf.run.id</code>. This page is otherwise
            functional {"\u2014"} no restart required once the setting lands.
          </AlertDescription>
        </Alert>
      ) : null}

      {/* Filter bar */}
      <Card>
        <CardContent className="flex flex-col gap-3 p-4 md:flex-row md:items-end">
          <div className="flex flex-1 flex-col gap-1.5">
            <Label htmlFor="traces-run">Run id</Label>
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
              <Input
                id="traces-run"
                value={draftRun}
                onChange={(e) => setDraftRun(e.target.value)}
                placeholder="run_01H..."
                className="pl-8"
                onKeyDown={(e) => {
                  if (e.key === "Enter") apply();
                }}
              />
            </div>
          </div>
          <div className="flex w-32 flex-col gap-1.5">
            <Label htmlFor="traces-limit">Limit</Label>
            <Input
              id="traces-limit"
              type="number"
              min={1}
              max={200}
              value={draftLimit}
              onChange={(e) => setDraftLimit(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") apply();
              }}
            />
          </div>
          <div className="flex gap-2">
            <Button onClick={apply} disabled={!draftRun.trim() || notConfigured}>
              <Filter className="mr-2 h-4 w-4" />
              Apply
            </Button>
            {hasFilter ? (
              <Button variant="ghost" onClick={clear}>
                <X className="mr-2 h-4 w-4" />
                Clear
              </Button>
            ) : null}
          </div>
        </CardContent>
      </Card>

      {/* Results */}
      {showingInitial ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-2 p-10 text-center text-sm text-muted-foreground">
            <Activity className="h-8 w-8 opacity-40" />
            <p>Enter a run id to search Tempo.</p>
            <p className="text-xs">
              Tip: copy a run id from{" "}
              <Link to="/runs" className="underline hover:text-foreground">
                Runs
              </Link>
              . The runtime plane tags every span with{" "}
              <code>cf.run.id</code>.
            </p>
          </CardContent>
        </Card>
      ) : null}

      {q.isLoading && hasFilter ? (
        <Card>
          <CardContent className="p-6 text-sm text-muted-foreground">
            Searching Tempo{"\u2026"}
          </CardContent>
        </Card>
      ) : null}

      {q.isError && !notConfigured ? (
        <Alert variant="destructive">
          <AlertTitle>Trace search failed</AlertTitle>
          <AlertDescription>
            {q.error?.detail || q.error?.title || "Unknown error"}
          </AlertDescription>
        </Alert>
      ) : null}

      {showingEmpty ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-2 p-10 text-center text-sm text-muted-foreground">
            <Search className="h-8 w-8 opacity-40" />
            <p>No traces match that run id.</p>
            <p className="text-xs">
              Tempo may not have received spans yet, or its retention window
              has elapsed.
            </p>
          </CardContent>
        </Card>
      ) : null}

      {traces.length > 0 ? (
        <Card>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-[280px]">Trace id</TableHead>
                <TableHead>Root service</TableHead>
                <TableHead>Root operation</TableHead>
                <TableHead className="w-[110px] text-right">Duration</TableHead>
                <TableHead className="w-[220px]">Started</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {traces.map((t) => {
                const started = formatStartTime(t.start_time_unix_nano);
                return (
                  <TableRow
                    key={t.trace_id}
                    className="cursor-pointer"
                    onClick={() =>
                      navigate({
                        to: "/traces/$traceId",
                        params: { traceId: t.trace_id },
                      })
                    }
                  >
                    <TableCell className="font-mono text-xs">
                      {t.trace_id}
                    </TableCell>
                    <TableCell>{t.root_service ?? "\u2014"}</TableCell>
                    <TableCell>{t.root_operation ?? "\u2014"}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {formatDurationMs(t.duration_ms)}
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {started ?? "\u2014"}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </Card>
      ) : null}
    </div>
  );
}
