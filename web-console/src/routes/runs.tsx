/**
 * Route: /runs — page 3.1 of the console.
 *
 * Wiring plan reference: docs/web-console/web-console-api-plan.md §11.L2, row 3.1.
 * A "run" is one dispatch of one capability against one instance. The
 * underlying object is `RunOut` (services/control-plane-api/schemas.py
 * and web-console/src/lib/api/schemas.ts::RunSchema).
 *
 * Data comes from:
 *   - GET /v1/runs              via useRuns({ status? })
 *   - GET /v1/connectors        via useConnectorInstances() —
 *                               only as a label cache so we can render
 *                               each row's parent instance by its
 *                               `display_name` without an N+1 call.
 *
 * Server-side filters: `status` is wired to the toolbar chips. The
 * list endpoint also supports `tenant_id` and `instance_id`; those
 * will land with the tenant-switcher (§1.2) and with row-drilling
 * from a connection detail page (§2.5) respectively.
 *
 * Client-side: the search box does a substring filter over the run
 * id, capability, and parent-instance display_name. The server has
 * no free-text search; typical result pages are ~100 rows so this is
 * the right knob for now. Cursor pagination is deferred to a "Load
 * more" affordance once the demo dataset outgrows one page.
 *
 * What we do NOT render, because the RunOut list payload doesn't
 * carry it:
 *   - step count            (records land on the detail view — §3.2)
 *   - trigger source        (not modelled on the server today)
 *   - workflow / pipeline   (runs are per-capability, not per-workflow)
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import { Filter, Loader2, Search } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useConnectorInstances, useRuns } from "@/lib/api/hooks";
import type { ConnectorInstance, Run } from "@/lib/api/schemas";
import { formatAbsolute, formatDuration } from "@/lib/format";

export const Route = createFileRoute("/runs")({
  head: () => ({
    meta: [
      { title: "Runs · plumbr" },
      {
        name: "description",
        content:
          "Every capability run — inputs, outputs, logs, timings.",
      },
    ],
  }),
  component: RunsPage,
});

// ---------------------------------------------------------------------------
// Filters.
// ---------------------------------------------------------------------------

// Mirrors the server-side status vocabulary
// (control_plane_api.schemas.RunOut.status). `null` is "all statuses"
// and translates to omitting the query param entirely.
type StatusFilter =
  | null
  | "pending"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled";

const STATUS_CHIPS: ReadonlyArray<{ label: string; value: StatusFilter }> = [
  { label: "All", value: null },
  { label: "Running", value: "running" },
  { label: "Succeeded", value: "succeeded" },
  { label: "Failed", value: "failed" },
  { label: "Pending", value: "pending" },
  { label: "Cancelled", value: "cancelled" },
];

// ---------------------------------------------------------------------------
// Page.
// ---------------------------------------------------------------------------

function RunsPage() {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState<StatusFilter>(null);

  // ---------------------------------------------------------------
  // Pagination (Batch C1, A.3).
  //
  // The server exposes `{items, next_cursor}` on GET /v1/runs. We
  // fetch one page at a time and accumulate them client-side so
  // "Load more" is a single button, and so the status-facet chips
  // filter without hitting the server on every click.
  //
  // `cursor` is the value we ask the server for next; `accumulated`
  // is every run we've fetched so far across pages. The status
  // filter and search box are pure client-side derivations on top.
  // ---------------------------------------------------------------
  const [cursor, setCursor] = useState<string | undefined>(undefined);
  const [accumulated, setAccumulated] = useState<Run[]>([]);

  const PAGE_SIZE = 100;

  const runsQuery = useRuns({
    limit: PAGE_SIZE,
    ...(cursor ? { cursor } : {}),
  });

  // Append each fresh page as it arrives. We de-duplicate by `id`
  // so a refetch or React Strict Mode double-invocation does not
  // duplicate rows.
  useEffect(() => {
    const page = runsQuery.data?.items;
    if (!page) return;
    setAccumulated((prev) => {
      if (prev.length === 0) return page;
      const seen = new Set(prev.map((r) => r.id));
      const additions = page.filter((r) => !seen.has(r.id));
      return additions.length === 0 ? prev : [...prev, ...additions];
    });
  }, [runsQuery.data]);

  const instancesQuery = useConnectorInstances();

  // Index instances by id so the row renderer is O(1) when resolving
  // the parent-instance label.
  const instancesById = useMemo(() => {
    const map = new Map<string, ConnectorInstance>();
    for (const i of instancesQuery.data ?? []) {
      map.set(i.id, i);
    }
    return map;
  }, [instancesQuery.data]);

  // Client-side facet + substring filter on top of every page we've
  // fetched. Chips no longer trigger a request — they just narrow
  // the visible slice — which feels instant even on slow networks.
  const rows = useMemo<Run[]>(() => {
    const needle = q.trim().toLowerCase();
    return accumulated.filter((r) => {
      if (status && r.status !== status) return false;
      if (!needle) return true;
      const inst = instancesById.get(r.instance_id);
      return (
        r.id.toLowerCase().includes(needle) ||
        r.capability.toLowerCase().includes(needle) ||
        r.instance_id.toLowerCase().includes(needle) ||
        (inst?.display_name.toLowerCase().includes(needle) ?? false) ||
        (inst?.name.toLowerCase().includes(needle) ?? false)
      );
    });
  }, [accumulated, instancesById, q, status]);

  const nextCursor = runsQuery.data?.next_cursor ?? null;
  const canLoadMore = Boolean(nextCursor) && !runsQuery.isFetching;
  const loadMore = () => {
    if (!nextCursor) return;
    setCursor(nextCursor);
  };

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Observability"
        title="Runs"
        description="Every capability run, replayable. Click one to inspect inputs, outputs, records, and step timings."
      />

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative w-full max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Filter by id, capability, or connection"
            className="pl-9"
          />
        </div>

        <div className="flex items-center gap-1">
          <Filter className="h-3.5 w-3.5 text-muted-foreground" />
          {STATUS_CHIPS.map((chip) => {
            const active = chip.value === status;
            return (
              <Button
                key={chip.label}
                variant={active ? "default" : "outline"}
                size="sm"
                onClick={() => setStatus(chip.value)}
                className={active ? "bg-brand hover:bg-brand/90 text-brand-foreground" : ""}
              >
                {chip.label}
              </Button>
            );
          })}
        </div>
      </div>

      <Card className="overflow-hidden border-border/60">
        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-3 text-left font-medium">Run</th>
              <th className="px-4 py-3 text-left font-medium">Capability</th>
              <th className="px-4 py-3 text-left font-medium">Connection</th>
              <th className="px-4 py-3 text-left font-medium">Status</th>
              <th className="px-4 py-3 text-left font-medium">Started</th>
              <th className="px-4 py-3 text-left font-medium">Duration</th>
              <th className="px-4 py-3 text-left font-medium">Attempts</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const inst = instancesById.get(r.instance_id);
              return (
                <tr
                  key={r.id}
                  className="border-t border-border/60 hover:bg-muted/30 group"
                >
                  <td className="px-4 py-3">
                    <Link
                      to="/runs/$runId"
                      params={{ runId: r.id }}
                      className="font-mono text-xs text-brand group-hover:underline"
                    >
                      {r.id}
                    </Link>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs">
                    {r.capability}
                  </td>
                  <td className="px-4 py-3">
                    {inst ? (
                      <div>
                        <div className="font-medium">{inst.display_name}</div>
                        <div className="font-mono text-[11px] text-muted-foreground">
                          {inst.name}
                        </div>
                      </div>
                    ) : (
                      <span className="font-mono text-[11px] text-muted-foreground">
                        {r.instance_id}
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    <StatusBadge status={r.status} />
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-muted-foreground">
                    {formatAbsolute(r.started_at)}
                  </td>
                  <td className="px-4 py-3 font-mono tabular-nums">
                    {r.status === "running" || r.status === "pending"
                      ? "—"
                      : formatDuration(r.started_at, r.finished_at ?? null)}
                  </td>
                  <td className="px-4 py-3 tabular-nums">{r.attempts}</td>
                </tr>
              );
            })}
          </tbody>
        </table>

        {runsQuery.isLoading && accumulated.length === 0 ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading runs…
          </div>
        ) : runsQuery.isError && accumulated.length === 0 ? (
          <div className="space-y-1 py-12 text-center text-sm">
            <div className="text-destructive">Failed to load runs.</div>
            <div className="text-muted-foreground">
              {runsQuery.error?.message ?? "Unknown error."}
            </div>
          </div>
        ) : rows.length === 0 ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            {q.trim() || status
              ? "No runs match your filters."
              : "No runs yet. Runs appear here as connectors dispatch capabilities."}
          </div>
        ) : null}

        {/*
          Load-more affordance (Batch C1, A.3). Rendered inside the
          card so it lines up with the row list. Hidden once the
          server signals `next_cursor === null`. A distinct message
          is shown while a fetch is in flight so the user knows why
          the button is disabled.
        */}
        {(nextCursor || runsQuery.isFetching) && accumulated.length > 0 && (
          <div className="flex items-center justify-center gap-2 border-t border-border/60 bg-muted/20 px-4 py-3 text-xs">
            {runsQuery.isFetching && cursor !== undefined ? (
              <span className="inline-flex items-center gap-2 text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading more…
              </span>
            ) : (
              <Button
                variant="outline"
                size="sm"
                onClick={loadMore}
                disabled={!canLoadMore}
              >
                Load more
              </Button>
            )}
            <span className="text-muted-foreground">
              {accumulated.length} loaded
              {rows.length !== accumulated.length && (
                <> · {rows.length} shown</>
              )}
            </span>
          </div>
        )}
      </Card>
    </div>
  );
}