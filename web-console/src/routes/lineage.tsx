/**
 * Route: /lineage — page 4.2 of the console (Batch C5.8).
 *
 * Wiring plan reference: docs/web-console/UI.md row 4.2
 * ("Dataset lineage — NEW-HOOK, `lineage.tsx` (new), P3") and the
 * C5.8 status block.
 *
 * Endpoints wired (see services/control-plane-api/src/
 * control_plane_api/routers/lineage.py):
 *
 *   - GET /v1/lineage?dataset=<ns:name>
 *     → useLineage → LineageQuery { node, upstream[], downstream[] }
 *   - GET /v1/lineage/run/{run_id}
 *     → useLineageRun → LineageRun { run_id, inputs[], outputs[],
 *                                    events[] }
 *
 * Lineage is an in-process Phase-D collector — always available, no
 * "not_configured" gate. A dataset or run with no recorded events is
 * a legitimate 404 that we render as a muted empty-state card via
 * `isLineageEmpty(err)` (mirrors the alerts/traces 503 gate pattern
 * but for the collector-empty case instead of a config gap).
 *
 * UX shape (parity with traces.tsx):
 *   - PageHeader with a Refresh action.
 *   - Two tabs: Dataset (`?dataset=ns:name`) and Run (`/run/{id}`).
 *   - Each tab: drafted-then-applied input, empty-state card when
 *     the collector has no events for the target.
 *   - Dataset tab renders node + upstream + downstream lists in
 *     three columns; row click promotes that neighbour to the
 *     current node.
 *   - Run tab renders inputs + outputs summary plus an events table
 *     (event_type, timestamp, job, in/out counts).
 *
 * The POST /v1/lineage/events collector is server-to-server and has
 * no UI here; it's called by the runtime worker as it dispatches.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  Activity,
  ArrowDownRight,
  ArrowUpRight,
  Boxes,
  Filter,
  Network,
  RefreshCw,
  Search,
  Waypoints,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  isLineageEmpty,
  useLineage,
  useLineageRun,
} from "@/lib/api/hooks";
import type { DatasetRef } from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/lineage")({
  head: () => ({
    meta: [
      { title: "Lineage \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Inspect one-hop dataset lineage and per-run input/output sets recorded by the control plane's OpenLineage collector.",
      },
    ],
  }),
  component: LineagePage,
});


// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

type TabKey = "dataset" | "run";

/** Render a DatasetRef as `namespace:name` (matches server compact form). */
function refKey(r: DatasetRef): string {
  return `${r.namespace}:${r.name}`;
}

/** Try to parse an ISO timestamp; return null on failure. */
function safeDate(iso: string): string | null {
  if (!iso) return null;
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return null;
    return d.toISOString().replace("T", " ").replace(/\.\d+Z$/, "Z");
  } catch {
    return null;
  }
}



// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function LineagePage() {
  const [tab, setTab] = useState<TabKey>("dataset");
  return (
    <div className="flex flex-col gap-6 p-6">
      <PageHeader
        icon={Network}
        title="Lineage"
        description="One-hop upstream / downstream neighbours per dataset, plus the aggregated input/output set for any run. Backed by the control plane's OpenLineage collector."
      />
      <Tabs value={tab} onValueChange={(v) => setTab(v as TabKey)}>
        <TabsList>
          <TabsTrigger value="dataset" className="gap-1.5">
            <Boxes className="h-3.5 w-3.5" />
            Dataset
          </TabsTrigger>
          <TabsTrigger value="run" className="gap-1.5">
            <Activity className="h-3.5 w-3.5" />
            Run
          </TabsTrigger>
        </TabsList>
        <TabsContent value="dataset" className="mt-4">
          <DatasetTab />
        </TabsContent>
        <TabsContent value="run" className="mt-4">
          <RunTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}


// ---------------------------------------------------------------------------
// Dataset tab — ns:name → node + upstream + downstream
// ---------------------------------------------------------------------------

function DatasetTab() {
  const [draft, setDraft] = useState("");
  const [applied, setApplied] = useState("");

  const q = useLineage(applied || undefined);
  const empty = isLineageEmpty(q.error);

  const apply = () => setApplied(draft.trim());
  const clear = () => {
    setDraft("");
    setApplied("");
  };

  // Promote a neighbour ref to the current query — click a row and
  // the panel re-centres on it. Handy for two-hop navigation without
  // typing.
  const promote = (r: DatasetRef) => {
    const k = refKey(r);
    setDraft(k);
    setApplied(k);
  };

  const hasFilter = applied.length > 0;
  const showingInitial = !hasFilter;
  const showingBadRef = hasFilter && !applied.includes(":");
  const otherError =
    q.isError && !empty && !showingBadRef ? q.error : null;

  return (
    <div className="flex flex-col gap-4">
      {/* Filter bar */}
      <Card>
        <CardContent className="flex flex-col gap-3 p-4 md:flex-row md:items-end">
          <div className="flex flex-1 flex-col gap-1.5">
            <Label htmlFor="lineage-dataset">Dataset</Label>
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
              <Input
                id="lineage-dataset"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                placeholder="warehouse:orders_fact"
                className="pl-8 font-mono text-sm"
                onKeyDown={(e) => {
                  if (e.key === "Enter") apply();
                }}
              />
            </div>
            <p className="text-xs text-muted-foreground">
              Compact form:{" "}
              <code className="rounded bg-muted px-1">namespace:name</code>.
              Names may contain{" "}
              <code className="rounded bg-muted px-1">/</code>.
            </p>
          </div>
          <div className="flex gap-2">
            <Button onClick={apply} disabled={!draft.trim()}>
              <Filter className="mr-2 h-4 w-4" />
              Query
            </Button>
            {hasFilter ? (
              <Button variant="ghost" onClick={clear}>
                <X className="mr-2 h-4 w-4" />
                Clear
              </Button>
            ) : null}
            {hasFilter ? (
              <Button
                variant="outline"
                onClick={() => q.refetch()}
                disabled={q.isFetching}
              >
                <RefreshCw
                  className={cn("mr-2 h-4 w-4", q.isFetching && "animate-spin")}
                />
                Refresh
              </Button>
            ) : null}
          </div>
        </CardContent>
      </Card>

      {/* Guidance / errors */}
      {showingInitial ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-2 p-10 text-center text-sm text-muted-foreground">
            <Network className="h-8 w-8 opacity-40" />
            <p>Enter a dataset reference to inspect its lineage.</p>
            <p className="text-xs">
              The collector is populated by the runtime worker as it
              executes; if no events have been posted yet, every dataset
              is empty.
            </p>
          </CardContent>
        </Card>
      ) : null}

      {showingBadRef ? (
        <Alert variant="destructive">
          <AlertTitle>Invalid dataset reference</AlertTitle>
          <AlertDescription>
            Expected{" "}
            <code className="rounded bg-muted px-1">namespace:name</code>{" "}
            (e.g. <code>warehouse:orders_fact</code>). The colon separator
            is required.
          </AlertDescription>
        </Alert>
      ) : null}

      {q.isLoading && hasFilter && !showingBadRef ? (
        <Card>
          <CardContent className="p-6 text-sm text-muted-foreground">
            Resolving lineage{"\u2026"}
          </CardContent>
        </Card>
      ) : null}

      {empty ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-2 p-10 text-center text-sm text-muted-foreground">
            <Boxes className="h-8 w-8 opacity-40" />
            <p>No lineage recorded for that dataset.</p>
            <p className="text-xs">
              The collector has no events that produce or consume{" "}
              <code className="rounded bg-muted px-1">{applied}</code>.
              Either the dataset name is off, or nothing has run yet.
            </p>
          </CardContent>
        </Card>
      ) : null}

      {otherError ? (
        <Alert variant="destructive">
          <AlertTitle>Lineage query failed</AlertTitle>
          <AlertDescription>
            {otherError.detail || otherError.title || "Unknown error"}
          </AlertDescription>
        </Alert>
      ) : null}

      {/* Node + neighbours */}
      {q.data ? (
        <div className="grid gap-4 md:grid-cols-3">
          <NeighbourColumn
            icon={ArrowUpRight}
            title="Upstream"
            emptyLabel="No upstream datasets."
            refs={q.data.upstream}
            onPromote={promote}
          />
          <Card className="border-primary/60">
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-sm font-medium">
                <Network className="h-4 w-4" />
                Node
              </CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-1">
              <div className="text-xs uppercase tracking-wide text-muted-foreground">
                {q.data.node.namespace}
              </div>
              <div className="break-all font-mono text-sm">
                {q.data.node.name}
              </div>
              <div className="mt-2 flex flex-wrap gap-1">
                <Badge variant="secondary">
                  {q.data.upstream.length} upstream
                </Badge>
                <Badge variant="secondary">
                  {q.data.downstream.length} downstream
                </Badge>
              </div>
            </CardContent>
          </Card>
          <NeighbourColumn
            icon={ArrowDownRight}
            title="Downstream"
            emptyLabel="No downstream datasets."
            refs={q.data.downstream}
            onPromote={promote}
          />
        </div>
      ) : null}
    </div>
  );
}


function NeighbourColumn({
  icon: Icon,
  title,
  emptyLabel,
  refs,
  onPromote,
}: {
  icon: typeof Network;
  title: string;
  emptyLabel: string;
  refs: DatasetRef[];
  onPromote: (r: DatasetRef) => void;
}) {
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
          <Icon className="h-4 w-4" />
          {title}
          <Badge variant="outline" className="ml-auto">
            {refs.length}
          </Badge>
        </CardTitle>
      </CardHeader>
      <CardContent className="p-2">
        {refs.length === 0 ? (
          <p className="p-3 text-xs text-muted-foreground">{emptyLabel}</p>
        ) : (
          <ul className="flex flex-col">
            {refs.map((r) => (
              <li key={refKey(r)}>
                <button
                  type="button"
                  onClick={() => onPromote(r)}
                  className="flex w-full flex-col items-start gap-0.5 rounded-md px-2 py-1.5 text-left transition-colors hover:bg-muted"
                >
                  <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
                    {r.namespace}
                  </span>
                  <span className="break-all font-mono text-xs">{r.name}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}



// ---------------------------------------------------------------------------
// Run tab — run_id → aggregated inputs/outputs + event log
// ---------------------------------------------------------------------------

function RunTab() {
  const [draft, setDraft] = useState("");
  const [applied, setApplied] = useState("");

  const q = useLineageRun(applied || undefined);
  const empty = isLineageEmpty(q.error);

  const apply = () => setApplied(draft.trim());
  const clear = () => {
    setDraft("");
    setApplied("");
  };

  const hasFilter = applied.length > 0;
  const showingInitial = !hasFilter;
  const otherError = q.isError && !empty ? q.error : null;

  const events = useMemo(() => q.data?.events ?? [], [q.data]);

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardContent className="flex flex-col gap-3 p-4 md:flex-row md:items-end">
          <div className="flex flex-1 flex-col gap-1.5">
            <Label htmlFor="lineage-run">Run id</Label>
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
              <Input
                id="lineage-run"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                placeholder="run_01H..."
                className="pl-8 font-mono text-sm"
                onKeyDown={(e) => {
                  if (e.key === "Enter") apply();
                }}
              />
            </div>
            <p className="text-xs text-muted-foreground">
              Copy a run id from{" "}
              <Link to="/runs" className="underline hover:text-foreground">
                Runs
              </Link>
              . The runtime worker tags every emitted event with it.
            </p>
          </div>
          <div className="flex gap-2">
            <Button onClick={apply} disabled={!draft.trim()}>
              <Filter className="mr-2 h-4 w-4" />
              Query
            </Button>
            {hasFilter ? (
              <Button variant="ghost" onClick={clear}>
                <X className="mr-2 h-4 w-4" />
                Clear
              </Button>
            ) : null}
            {hasFilter ? (
              <Button
                variant="outline"
                onClick={() => q.refetch()}
                disabled={q.isFetching}
              >
                <RefreshCw
                  className={cn("mr-2 h-4 w-4", q.isFetching && "animate-spin")}
                />
                Refresh
              </Button>
            ) : null}
          </div>
        </CardContent>
      </Card>

      {showingInitial ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-2 p-10 text-center text-sm text-muted-foreground">
            <Activity className="h-8 w-8 opacity-40" />
            <p>Enter a run id to see the datasets it touched.</p>
            <p className="text-xs">
              Cross-references{" "}
              <Link to="/traces" className="underline hover:text-foreground">
                Traces
              </Link>
              {" "}for span-level detail on the same run.
            </p>
          </CardContent>
        </Card>
      ) : null}

      {q.isLoading && hasFilter ? (
        <Card>
          <CardContent className="p-6 text-sm text-muted-foreground">
            Loading lineage for run{"\u2026"}
          </CardContent>
        </Card>
      ) : null}

      {empty ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-2 p-10 text-center text-sm text-muted-foreground">
            <Activity className="h-8 w-8 opacity-40" />
            <p>No lineage events recorded for that run.</p>
            <p className="text-xs">
              Either the run id is off, or the runtime worker did not
              emit OpenLineage events for it.
            </p>
          </CardContent>
        </Card>
      ) : null}

      {otherError ? (
        <Alert variant="destructive">
          <AlertTitle>Run lineage failed</AlertTitle>
          <AlertDescription>
            {otherError.detail || otherError.title || "Unknown error"}
          </AlertDescription>
        </Alert>
      ) : null}

      {q.data ? (
        <>
          <div className="grid gap-4 md:grid-cols-2">
            <RunDatasetList
              icon={ArrowUpRight}
              title="Inputs"
              refs={q.data.inputs}
            />
            <RunDatasetList
              icon={ArrowDownRight}
              title="Outputs"
              refs={q.data.outputs}
            />
          </div>

          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-sm font-medium">
                <Waypoints className="h-4 w-4" />
                Events
                <Badge variant="outline" className="ml-auto">
                  {events.length}
                </Badge>
              </CardTitle>
            </CardHeader>
            {events.length === 0 ? (
              <CardContent className="p-6 text-sm text-muted-foreground">
                No events recorded.
              </CardContent>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-[120px]">Type</TableHead>
                    <TableHead className="w-[220px]">When</TableHead>
                    <TableHead>Job</TableHead>
                    <TableHead className="w-[90px] text-right">In</TableHead>
                    <TableHead className="w-[90px] text-right">Out</TableHead>
                    <TableHead>Producer</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {events.map((ev) => (
                    <TableRow key={ev.id}>
                      <TableCell>
                        <Badge
                          variant={
                            ev.event_type === "ABORT"
                              ? "destructive"
                              : ev.event_type === "START"
                              ? "outline"
                              : "secondary"
                          }
                          className="uppercase"
                        >
                          {ev.event_type}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {safeDate(ev.event_time) ?? ev.event_time}
                      </TableCell>
                      <TableCell className="font-mono text-xs">
                        <span className="text-muted-foreground">
                          {ev.job.namespace}:
                        </span>
                        {ev.job.name}
                      </TableCell>
                      <TableCell className="text-right tabular-nums">
                        {ev.inputs.length}
                      </TableCell>
                      <TableCell className="text-right tabular-nums">
                        {ev.outputs.length}
                      </TableCell>
                      <TableCell className="text-xs">{ev.producer}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </Card>
        </>
      ) : null}
    </div>
  );
}


function RunDatasetList({
  icon: Icon,
  title,
  refs,
}: {
  icon: typeof Network;
  title: string;
  refs: DatasetRef[];
}) {
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
          <Icon className="h-4 w-4" />
          {title}
          <Badge variant="outline" className="ml-auto">
            {refs.length}
          </Badge>
        </CardTitle>
      </CardHeader>
      <CardContent className="p-2">
        {refs.length === 0 ? (
          <p className="p-3 text-xs text-muted-foreground">
            None recorded.
          </p>
        ) : (
          <ul className="flex flex-col">
            {refs.map((r) => (
              <li
                key={refKey(r)}
                className="flex flex-col gap-0.5 rounded-md px-2 py-1.5"
              >
                <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
                  {r.namespace}
                </span>
                <span className="break-all font-mono text-xs">{r.name}</span>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
