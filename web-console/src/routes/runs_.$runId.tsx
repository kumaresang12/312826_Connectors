/**
 * Route: /runs/$runId — page 3.2 of the console (run detail with SSE).
 *
 * Wiring plan reference: docs/web-console/web-console-api-plan.md §11.L2, row 3.2.
 *
 * Data comes from:
 *   - GET /v1/runs/{id}              via useRun(runId) — initial paint.
 *                                    Also the only source of `input` +
 *                                    `records`; the SSE stream does not
 *                                    carry them.
 *   - GET /v1/runs/{id}/events (SSE) via useRunEvents(runId) — live
 *                                    status transitions. The hook
 *                                    splices each snapshot into the
 *                                    useRun cache so this component
 *                                    re-renders automatically.
 *   - GET /v1/connectors             via useConnectorInstances() — a
 *                                    label cache to render the parent
 *                                    connection's `display_name`.
 *
 * What we render:
 *   - Header with run id, capability, and parent-instance link.
 *   - Four stats cards: Status, Duration (live), Attempts, Records.
 *   - Timeline: status transitions the SSE stream reported this
 *     session, with local wall-clock arrival times.
 *   - Panels: Input (JSON) and Records (JSON, one card per row).
 *   - Error trail (when status === "failed").
 *
 * What we deliberately do NOT render:
 *   - Per-step "tool logs" and per-step input/output — the server
 *     doesn't emit them; runs are one-shot capability invocations,
 *     not multi-step workflows. The old mock timeline was fantasy.
 *   - Rerun / Replay buttons — no server endpoint for this yet
 *     (would need POST /v1/runs/{id}/rerun); shown disabled with a
 *     tooltip is worse than not shown, so we omit for now.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import { ArrowLeft, RadioTower, Circle, AlertTriangle } from "lucide-react";
import { useMemo, type ReactNode } from "react";

import { PageHeader } from "@/components/page-header";
import { RunSinksCard } from "@/components/run-sinks";
import { StatusBadge } from "@/components/status-badge";
import { Card, CardContent } from "@/components/ui/card";
import { API_BASE_URL } from "@/lib/api/client";
import {
  MAX_CONSECUTIVE_FAILURES,
  useConnectorInstances,
  useRun,
  useRunEvents,
} from "@/lib/api/hooks";
import { formatAbsolute, formatDuration } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/runs_/$runId")({
  head: ({ params }) => ({
    meta: [{ title: `Run ${params.runId} · plumbr` }],
  }),
  component: RunDetailPage,
});

// ---------------------------------------------------------------------------
// Page.
// ---------------------------------------------------------------------------

function RunDetailPage() {
  const { runId } = Route.useParams();

  const runQuery = useRun(runId);
  const run = runQuery.data;

  // Only subscribe to the SSE stream while the run is non-terminal.
  // Terminal runs would open a stream that immediately closes; wasteful
  // and makes the "connecting" pill flicker on every navigation.
  const isTerminal = run
    ? run.status === "succeeded" ||
      run.status === "failed" ||
      run.status === "cancelled"
    : false;

  const events = useRunEvents(runId, {
    enabled: Boolean(run && !isTerminal),
  });

  // If the SSE stream gives up after too many consecutive failures
  // (see MAX_CONSECUTIVE_FAILURES in @/lib/sse/reconnect), fall back
  // to polling `useRun` so the page still trickles updates. Refresh
  // every 5 s while non-terminal, then stop.
  const isPolling = events.state === "polling";
  useRun(runId, {
    refetchInterval: isPolling && !isTerminal ? 5_000 : false,
  });

  const instancesQuery = useConnectorInstances();
  const parentInstance = useMemo(() => {
    if (!run) return undefined;
    return instancesQuery.data?.find((i) => i.id === run.instance_id);
  }, [run, instancesQuery.data]);

  // ------------------------------ Loading / error ------------------------
  if (runQuery.isLoading) {
    return (
      <div className="mx-auto max-w-7xl p-6 lg:p-8">
        <div className="py-16 text-center text-sm text-muted-foreground">
          Loading run…
        </div>
      </div>
    );
  }
  if (runQuery.isError || !run) {
    return (
      <div className="mx-auto max-w-7xl space-y-4 p-6 lg:p-8">
        <Link
          to="/runs"
          className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-4 w-4" /> Back to runs
        </Link>
        <Card className="border-destructive/40">
          <CardContent className="space-y-1 p-6 text-sm">
            <div className="text-destructive">Failed to load run.</div>
            <div className="text-muted-foreground">
              {runQuery.error?.message ?? "Unknown error."}
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  // ------------------------------ Derived --------------------------------
  const records = run.records ?? [];
  const streamBanner = renderStreamBanner(events, isTerminal);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <Link
        to="/runs"
        className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="h-4 w-4" /> Back to runs
      </Link>

      <PageHeader
        eyebrow={<span className="font-mono">{run.id}</span>}
        title={run.capability}
        description={
          parentInstance ? (
            <>
              on{" "}
              <Link
                to="/connections"
                className="text-brand hover:underline"
                title={parentInstance.name}
              >
                {parentInstance.display_name}
              </Link>{" "}
              <span className="font-mono text-muted-foreground">
                ({parentInstance.name})
              </span>
            </>
          ) : (
            <span className="font-mono text-xs text-muted-foreground">
              instance {run.instance_id}
            </span>
          )
        }
      />

      {streamBanner}

      {/* Stats -------------------------------------------------------- */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard label="Status" value={<StatusBadge status={run.status} />} />
        <StatCard
          label="Duration"
          value={
            <span className="font-mono tabular-nums">
              {formatDuration(run.started_at, run.finished_at ?? null)}
            </span>
          }
        />
        <StatCard
          label="Attempts"
          value={<span className="tabular-nums">{run.attempts}</span>}
        />
        <StatCard
          label="Records"
          value={<span className="tabular-nums">{records.length}</span>}
        />
      </div>

      {/* Error trail -------------------------------------------------- */}
      {run.status === "failed" && (run.error_type || run.error_message) && (
        <Card className="border-destructive/40 bg-destructive/5">
          <CardContent className="space-y-2 p-5">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-destructive">
              <AlertTriangle className="h-3.5 w-3.5" /> Error
            </div>
            {run.error_type && (
              <div className="font-mono text-sm">{run.error_type}</div>
            )}
            {run.error_message && (
              <pre className="whitespace-pre-wrap font-mono text-xs text-muted-foreground">
                {run.error_message}
              </pre>
            )}
          </CardContent>
        </Card>
      )}

      {/* Timing + timeline ------------------------------------------- */}
      <Card className="border-border/60">
        <CardContent className="space-y-3 p-5">
          <div className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            Timeline
          </div>

          {/* Absolute-time header row */}
          <div className="grid grid-cols-2 gap-4 text-[11px]">
            <div>
              <div className="font-semibold text-muted-foreground">Started</div>
              <div className="font-mono font-medium text-foreground">
                {formatAbsolute(run.started_at)}
              </div>
            </div>
            <div>
              <div className="font-semibold text-muted-foreground">
                Finished
              </div>
              <div className="font-mono font-medium text-foreground">
                {run.finished_at ? formatAbsolute(run.finished_at) : "—"}
              </div>
            </div>
          </div>

          {/* Live transition log — only entries seen this session. */}
          {events.transitions.length > 0 && (
            <div className="pt-2">
              <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
                Live transitions (this session)
              </div>
              <ol className="space-y-1">
                {events.transitions.map((t, i) => (
                  <li
                    key={`${t.at}-${i}`}
                    className="flex items-center gap-2 text-sm"
                  >
                    <span className="font-mono text-[11px] text-muted-foreground">
                      {formatAbsolute(t.at)}
                    </span>
                    <StatusBadge status={t.status} />
                  </li>
                ))}
              </ol>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Input --------------------------------------------------------- */}
      <Card className="border-border/60">
        <CardContent className="space-y-2 p-5">
          <div className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            Input
          </div>
          <pre className="max-h-72 overflow-auto rounded-lg border border-border/60 bg-muted/30 p-3 font-mono text-[11px] font-medium leading-relaxed text-foreground">
            {JSON.stringify(run.input ?? {}, null, 2)}
          </pre>
        </CardContent>
      </Card>

      {/* Sinks --------------------------------------------------------- */}
      <RunSinksCard
        tenantId={run.tenant_id}
        connector={parentInstance?.package_name}
        connection={parentInstance?.name}
        externalRunId={run.external_run_id}
        attempts={run.attempts}
        status={run.status}
        recordCount={records.length}
        apiBase={API_BASE_URL || "http://localhost:8080"}
        runId={run.id}
      />

      {/* Records ------------------------------------------------------- */}
      <Card className="border-border/60">
        <CardContent className="space-y-3 p-5">
          <div className="flex items-center justify-between">
            <div className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
              Records
            </div>
            <div className="font-mono text-[11px] font-medium text-muted-foreground">
              {records.length} total
            </div>
          </div>

          {records.length === 0 ? (
            <div className="rounded-md border border-dashed border-border/60 p-6 text-center text-sm text-muted-foreground">
              {run.status === "running" || run.status === "pending"
                ? "No records yet — run is still in flight."
                : "This run emitted no records."}
            </div>
          ) : (
            <div className="space-y-2">
              {records.map((rec, i) => (
                <details
                  key={i}
                  className="rounded-md border border-border/60 bg-muted/30"
                >
                  <summary className="cursor-pointer px-3 py-2 text-sm">
                    <span className="font-mono text-[11px] font-medium text-muted-foreground">
                      #{i + 1}
                    </span>{" "}
                    <span className="font-mono text-[11px] font-medium">
                      {summariseRecord(rec)}
                    </span>
                  </summary>
                  <pre className="max-h-72 overflow-auto border-t border-border/60 p-3 font-mono text-[11px] font-medium leading-relaxed text-foreground">
                    {JSON.stringify(rec, null, 2)}
                  </pre>
                </details>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Helpers.
// ---------------------------------------------------------------------------

function StatCard(props: { label: string; value: ReactNode }) {
  return (
    <Card className="border-border/60">
      <CardContent className="p-4">
        <div className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
          {props.label}
        </div>
        <div className="mt-1 font-display text-2xl">{props.value}</div>
      </CardContent>
    </Card>
  );
}

/**
 * Compact summary of a single emitted record — the first stringy value
 * we can find, capped so long payloads don't blow out the row. Falls
 * back to the JSON preview.
 */
function summariseRecord(rec: Record<string, unknown>): string {
  for (const key of ["id", "name", "title", "summary"]) {
    const v = rec[key];
    if (typeof v === "string" && v.length > 0) {
      return `${key}=${v.length > 80 ? `${v.slice(0, 77)}…` : v}`;
    }
  }
  const preview = JSON.stringify(rec);
  return preview.length > 90 ? `${preview.slice(0, 87)}…` : preview;
}

/**
 * Render a small banner describing the SSE stream's state. Kept below
 * the header so it doesn't compete with the run identity.
 */
function renderStreamBanner(
  events: ReturnType<typeof useRunEvents>,
  isTerminal: boolean,
) {
  if (isTerminal) {
    // No stream to describe. Silent by design — the terminal status
    // badge already tells the story.
    return null;
  }

  const named = events.lastNamedEvent;
  if (named?.name === "gone") {
    return (
      <Banner tone="warn" icon={<AlertTriangle className="h-3.5 w-3.5" />}>
        This run was deleted while we were watching. Status may be stale.
      </Banner>
    );
  }
  if (named?.name === "timeout") {
    return (
      <Banner tone="muted" icon={<Circle className="h-3.5 w-3.5" />}>
        Live stream timed out. Refresh to reconnect.
      </Banner>
    );
  }

  if (events.state === "polling") {
    // Gave up on SSE after too many consecutive failures. The route's
    // fallback poll on `useRun` is now driving the page; be honest
    // about it so users don't wonder why the "Live" pill is missing.
    return (
      <Banner tone="warn" icon={<AlertTriangle className="h-3.5 w-3.5" />}>
        Live stream unavailable after {MAX_CONSECUTIVE_FAILURES} attempts —
        falling back to polling every 5 s.
      </Banner>
    );
  }

  const dotClass = cn(
    "h-2 w-2 rounded-full",
    events.state === "open" && "bg-success animate-pulse",
    events.state === "connecting" && "bg-muted-foreground animate-pulse",
    events.state === "error" && "bg-destructive",
    (events.state === "idle" || events.state === "closed") &&
      "bg-muted-foreground/40",
  );
  const label =
    events.state === "open"
      ? "Live"
      : events.state === "connecting"
        ? "Connecting…"
        : events.state === "error"
          ? `Live stream error — retrying (${events.consecutiveFailures}/${MAX_CONSECUTIVE_FAILURES})`
          : "Idle";

  return (
    <Banner tone="muted" icon={<RadioTower className="h-3.5 w-3.5" />}>
      <span className={dotClass} aria-hidden />
      <span>{label}</span>
    </Banner>
  );
}

function Banner(props: {
  tone: "muted" | "warn";
  icon: ReactNode;
  children: ReactNode;
}) {
  return (
    <div
      className={cn(
        "flex items-center gap-2 rounded-md border px-3 py-2 text-xs",
        props.tone === "warn"
          ? "border-warning/40 bg-warning/10 text-warning"
          : "border-border/60 bg-muted/30 text-muted-foreground",
      )}
    >
      {props.icon}
      {props.children}
    </div>
  );
}
