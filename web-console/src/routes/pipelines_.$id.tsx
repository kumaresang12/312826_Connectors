/**
 * Route: /pipelines/$id — pipeline detail, runs, and the Test tab (P6).
 *
 * Three tabs, one job each:
 *
 *   Overview — the same canvas as the builder, read-only, plus what the
 *              pipeline is configured to do.
 *   Runs     — history. Each run shows what the governed steps did (P5
 *              `steps_applied`) and where the records landed (`sink_delivery`).
 *   Test     — fire a manual run and watch the async hand-off happen.
 *
 * ## Why the Test tab shows the transcript
 *
 * `:run` returns while the source run is still executing: the fan-out is driven
 * by the source run's completion, not by the request (pipelines.md §4.1). An
 * operator who does not know that reads a `pending` sink as a broken pipeline.
 * So the panel shows the actual two-step exchange — one POST, then a GET poll
 * until terminal — rather than hiding it behind a spinner. Making the poll
 * visible is the whole point of the REST path
 * (connector-sink.md §5.1).
 */

import {
  createFileRoute,
  Link,
  useNavigate,
  useParams,
} from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  Clock,
  ExternalLink,
  Loader2,
  Pause,
  Pencil,
  Play,
  Radio,
  ShieldCheck,
  Trash2,
  XCircle,
} from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import {
  PipelineCanvas,
  connectionLabelMap,
} from "@/components/pipeline-canvas";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { API_BASE_URL } from "@/lib/api/client";
import {
  isPipelineRunTerminal,
  useConnectorInstances,
  useDeletePipeline,
  usePipeline,
  usePipelineRun,
  usePipelineRuns,
  useRunPipeline,
  useSinkTypes,
  useUpdatePipeline,
} from "@/lib/api/hooks";
import type {
  Pipeline,
  PipelineRun,
  SinkDelivery,
  StepOutcome,
} from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/pipelines_/$id")({
  head: () => ({
    meta: [{ title: "Pipeline · plumbr" }],
  }),
  component: PipelineDetail,
});

// ---------------------------------------------------------------------------
// Status presentation
// ---------------------------------------------------------------------------

const STATUS_STYLE: Record<string, string> = {
  succeeded: "bg-success/15 text-success border-success/30",
  running: "bg-brand-soft text-brand border-brand/30",
  pending: "bg-muted text-muted-foreground border-border",
  partial: "bg-warning/15 text-warning border-warning/30",
  awaiting_approval: "bg-warning/15 text-warning border-warning/30",
  failed: "bg-destructive/15 text-destructive border-destructive/30",
  skipped: "bg-muted text-muted-foreground border-border",
};

function StatusPill({ status }: { status: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-md border px-1.5 py-0.5 text-[11px] font-medium",
        STATUS_STYLE[status] ?? "bg-muted text-muted-foreground border-border",
      )}
    >
      {status.replace(/_/g, " ")}
    </span>
  );
}

function StatusIcon({ status }: { status: string }) {
  if (status === "succeeded") {
    return <CheckCircle2 className="h-4 w-4 text-success" />;
  }
  if (status === "failed") {
    return <XCircle className="h-4 w-4 text-destructive" />;
  }
  if (status === "running" || status === "pending") {
    return <Loader2 className="h-4 w-4 animate-spin text-brand" />;
  }
  return <Clock className="h-4 w-4 text-muted-foreground" />;
}

function when(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleString();
}

/** A sink's label for a run row: the delivery names it, the palette prettifies it. */
function deliveryLabel(delivery: SinkDelivery): string {
  return delivery.sink_type || delivery.sink || "sink";
}

/**
 * The counts a step reports beyond in/out — `refused`, `redacted`, `classified`.
 *
 * Read off the raw outcome because each step type records its own tallies and
 * the schema only pins down the two every step has. A refusal count especially
 * has to surface: a pipeline that silently drops records is otherwise
 * indistinguishable from a source that returned fewer.
 */
function stepNote(outcome: StepOutcome): string {
  const raw = outcome as Record<string, unknown>;
  const parts = ["refused", "redacted", "classified"]
    .filter((key) => typeof raw[key] === "number" && (raw[key] as number) > 0)
    .map((key) => `${raw[key] as number} ${key}`);
  return parts.length > 0 ? ` · ${parts.join(" · ")}` : "";
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function PipelineDetail() {
  const { id } = useParams({ from: "/pipelines_/$id" });
  const navigate = useNavigate();

  const pipeline = usePipeline(id);
  const sinkTypes = useSinkTypes();
  const instances = useConnectorInstances();
  const update = useUpdatePipeline(id);
  const remove = useDeletePipeline();

  const [confirmDelete, setConfirmDelete] = useState(false);

  if (pipeline.isPending) {
    return (
      <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
        <Skeleton className="h-10 w-64" />
        <Skeleton className="h-[440px] rounded-xl" />
      </div>
    );
  }

  if (pipeline.isError || !pipeline.data) {
    return (
      <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
        <Button asChild variant="ghost" size="sm" className="-ml-2">
          <Link to="/pipelines">
            <ArrowLeft className="mr-1.5 h-4 w-4" /> Pipelines
          </Link>
        </Button>
        <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
          <div>
            <div className="font-medium text-destructive">
              Couldn’t load this pipeline
            </div>
            <div className="text-muted-foreground">
              {pipeline.error?.message}
            </div>
          </div>
        </div>
      </div>
    );
  }

  const p = pipeline.data;
  const paused = p.state !== "active";

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <div className="space-y-3">
        <Button asChild variant="ghost" size="sm" className="-ml-2">
          <Link to="/pipelines">
            <ArrowLeft className="mr-1.5 h-4 w-4" /> Pipelines
          </Link>
        </Button>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1">
            <h1 className="font-display text-3xl font-semibold leading-tight">
              {p.display_name || p.name}
            </h1>
            <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
              <span className="font-mono">{p.name}</span>
              <Badge variant="outline" className="text-[10px] capitalize">
                {p.trigger.type}
                {p.trigger.type === "schedule" && p.trigger.schedule
                  ? ` · ${p.trigger.schedule}`
                  : ""}
              </Badge>
              <Badge
                variant={paused ? "secondary" : "outline"}
                className="text-[10px] capitalize"
              >
                {p.state}
              </Badge>
              {p.next_run_at && <span>next run {when(p.next_run_at)}</span>}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={update.isPending}
              onClick={() =>
                update.mutate(
                  { state: paused ? "active" : "paused" },
                  {
                    onSuccess: () =>
                      toast.success(
                        paused ? "Pipeline resumed" : "Pipeline paused",
                      ),
                    onError: (err) => toast.error(err.detail || err.message),
                  },
                )
              }
            >
              {paused ? (
                <>
                  <Play className="mr-1.5 h-4 w-4" /> Resume
                </>
              ) : (
                <>
                  <Pause className="mr-1.5 h-4 w-4" /> Pause
                </>
              )}
            </Button>
            <Button asChild variant="outline" size="sm">
              <Link to="/pipelines/$id/edit" params={{ id }}>
                <Pencil className="mr-1.5 h-4 w-4" /> Edit
              </Link>
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className="text-muted-foreground hover:text-destructive"
              onClick={() => setConfirmDelete(true)}
            >
              <Trash2 className="h-4 w-4" />
            </Button>
          </div>
        </div>
      </div>

      <Tabs defaultValue="overview" className="space-y-6">
        <TabsList>
          <TabsTrigger value="overview">Overview</TabsTrigger>
          <TabsTrigger value="runs">Runs</TabsTrigger>
          <TabsTrigger value="test">Test</TabsTrigger>
        </TabsList>

        <TabsContent value="overview" className="space-y-6">
          <PipelineCanvas
            graph={p}
            sinkTypes={sinkTypes.data}
            connectionLabels={connectionLabelMap(instances.data)}
            className="h-[440px]"
          />
          <Configuration pipeline={p} />
        </TabsContent>

        <TabsContent value="runs">
          <RunsTab pipelineId={id} />
        </TabsContent>

        <TabsContent value="test">
          <TestTab pipeline={p} />
        </TabsContent>
      </Tabs>

      <AlertDialog open={confirmDelete} onOpenChange={setConfirmDelete}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this pipeline?</AlertDialogTitle>
            <AlertDialogDescription asChild>
              <div className="space-y-2 text-sm text-muted-foreground">
                <p>
                  <span className="font-mono text-foreground">{p.name}</span>{" "}
                  will stop firing and its run history goes with it. The source
                  connection and every sink are left alone.
                </p>
                <p>There is no undo.</p>
              </div>
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={remove.isPending}>
              Cancel
            </AlertDialogCancel>
            <Button
              variant="destructive"
              disabled={remove.isPending}
              onClick={() =>
                remove.mutate(id, {
                  onSuccess: () => {
                    toast.success("Pipeline deleted");
                    navigate({ to: "/pipelines" });
                  },
                  onError: (err) => toast.error(err.detail || err.message),
                })
              }
            >
              {remove.isPending ? "Deleting…" : "Delete pipeline"}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Overview
// ---------------------------------------------------------------------------

function Configuration({ pipeline }: { pipeline: Pipeline }) {
  const sinkTypes = useSinkTypes();
  const byId = new Map((sinkTypes.data ?? []).map((s) => [s.id, s]));

  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Source</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          <Row label="Connection">
            <Link
              to="/connections/$id"
              params={{ id: pipeline.source.connection_id }}
              className="font-mono text-xs text-brand underline underline-offset-2"
            >
              {pipeline.source.connection_id}
            </Link>
          </Row>
          <Row label="Capability">
            <span className="font-mono text-xs">
              {pipeline.source.capability ?? "connection default"}
            </span>
          </Row>
          {Object.keys(pipeline.source.input ?? {}).length > 0 && (
            <div className="space-y-1">
              <div className="text-xs text-muted-foreground">Input</div>
              <pre className="overflow-x-auto rounded-md bg-muted/50 p-2 font-mono text-[11px]">
                {JSON.stringify(pipeline.source.input, null, 2)}
              </pre>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-1.5 text-sm">
            Governed steps
            {pipeline.steps.length > 0 && (
              <ShieldCheck className="h-3.5 w-3.5 text-success/70" />
            )}
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          {pipeline.steps.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              None. Records reach every sink as the source returned them.
            </p>
          ) : (
            pipeline.steps.map((step, index) => (
              <div
                key={index}
                className="rounded-md border border-border/60 p-2"
              >
                <div className="font-mono text-xs font-medium">{step.type}</div>
                <pre className="mt-1 overflow-x-auto font-mono text-[10px] text-muted-foreground">
                  {JSON.stringify(step, null, 2)}
                </pre>
              </div>
            ))
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">
            Sinks ({pipeline.sinks.length})
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          {pipeline.sinks.map((sink, index) => {
            const meta = byId.get(sink.sink_type);
            return (
              <div
                key={index}
                className="rounded-md border border-border/60 p-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium">
                    {meta?.display_name ?? sink.sink_type}
                  </span>
                  {meta && (
                    <Badge variant="outline" className="text-[10px]">
                      {meta.kind}
                    </Badge>
                  )}
                </div>
                {Object.keys(sink.config ?? {}).length > 0 && (
                  <pre className="mt-1 overflow-x-auto font-mono text-[10px] text-muted-foreground">
                    {JSON.stringify(sink.config, null, 2)}
                  </pre>
                )}
              </div>
            );
          })}
        </CardContent>
      </Card>
    </div>
  );
}

function Row({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-baseline justify-between gap-3">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="min-w-0 truncate text-right">{children}</span>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Runs
// ---------------------------------------------------------------------------

function RunsTab({ pipelineId }: { pipelineId: string }) {
  const runs = usePipelineRuns(pipelineId, { limit: 50 });

  if (runs.isPending) {
    return <Skeleton className="h-48 rounded-xl" />;
  }
  if (runs.isError) {
    return (
      <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm text-destructive">
        {runs.error.message}
      </div>
    );
  }
  if ((runs.data?.length ?? 0) === 0) {
    return (
      <div className="rounded-lg border border-dashed border-border/60 py-12 text-center text-sm text-muted-foreground">
        No runs yet. Fire one from the Test tab.
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {(runs.data ?? []).map((run) => (
        <RunCard key={run.id} run={run} />
      ))}
    </div>
  );
}

function RunCard({ run }: { run: PipelineRun }) {
  return (
    <Card>
      <CardContent className="space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <StatusIcon status={run.status} />
            <span className="font-mono text-xs">{run.id}</span>
            <Badge variant="outline" className="text-[10px] capitalize">
              {run.trigger_type}
            </Badge>
          </div>
          <div className="text-xs text-muted-foreground">
            {when(run.started_at)}
            {run.finished_at ? ` → ${when(run.finished_at)}` : ""}
          </div>
        </div>

        {run.error_message && (
          <div className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-xs text-destructive">
            {run.error_type ? `${run.error_type}: ` : ""}
            {run.error_message}
          </div>
        )}

        <RunOutcome run={run} />
      </CardContent>
    </Card>
  );
}

/** The two things a pipeline run has to answer: what governance did, and where records went. */
function RunOutcome({ run }: { run: PipelineRun }) {
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <div className="space-y-1.5">
        <div className="text-xs font-medium text-muted-foreground">
          Governed steps
        </div>
        {run.steps_applied.length === 0 ? (
          <p className="text-xs text-muted-foreground">No steps declared.</p>
        ) : (
          run.steps_applied.map((outcome, index) => (
            <div
              key={index}
              className="flex items-center justify-between gap-2 rounded-md border border-border/60 px-2 py-1.5 text-xs"
            >
              <span className="flex items-center gap-1.5">
                <ShieldCheck className="h-3 w-3 text-success/70" />
                <span className="font-mono">{outcome.type}</span>
              </span>
              <span className="text-muted-foreground">
                {outcome.records_in ?? "?"} in · {outcome.records_out ?? "?"}{" "}
                out
                {stepNote(outcome)}
              </span>
            </div>
          ))
        )}
      </div>

      <div className="space-y-1.5">
        <div className="text-xs font-medium text-muted-foreground">
          Sink delivery
        </div>
        {run.sink_delivery.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            Nothing delivered yet.
          </p>
        ) : (
          run.sink_delivery.map((delivery, index) => (
            <div
              key={index}
              className="space-y-1 rounded-md border border-border/60 px-2 py-1.5 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono">{deliveryLabel(delivery)}</span>
                <StatusPill status={delivery.status} />
              </div>
              {delivery.error && (
                <div className="text-[11px] text-destructive">
                  {delivery.error}
                </div>
              )}
            </div>
          ))
        )}
      </div>

      {run.run_ids.length > 0 && (
        <div className="md:col-span-2">
          <div className="mb-1.5 text-xs font-medium text-muted-foreground">
            Source runs
          </div>
          <div className="flex flex-wrap gap-2">
            {run.run_ids.map((runId) => (
              <Link
                key={runId}
                to="/runs/$runId"
                params={{ runId }}
                className="inline-flex items-center gap-1 rounded-md border border-border/60 px-2 py-1 font-mono text-[11px] text-brand hover:border-brand/40"
              >
                {runId.slice(0, 8)}…
                <ExternalLink className="h-3 w-3" />
              </Link>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Test
// ---------------------------------------------------------------------------

function TestTab({ pipeline }: { pipeline: Pipeline }) {
  const [runId, setRunId] = useState<string | null>(null);
  const start = useRunPipeline(pipeline.id);
  // Polls on its own until terminal — the fan-out lands well after `:run`
  // returns, so the interesting part of the response arrives later.
  const run = usePipelineRun(pipeline.id, runId ?? undefined);

  const base = API_BASE_URL || "(same origin)";
  const polling = Boolean(runId) && !isPipelineRunTerminal(run.data);

  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_360px]">
      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">REST client</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-muted-foreground">
            Fires the same manual trigger as the API. The source capability runs
            asynchronously, so the sinks stay{" "}
            <span className="font-mono text-xs">pending</span> until it finishes
            — this panel keeps polling until the run reaches a terminal status.
          </p>

          <pre className="overflow-x-auto rounded-md bg-muted/50 p-3 font-mono text-[11px] leading-relaxed">
            {`POST ${base}/v1/pipelines/${pipeline.id}:run
  → { "id": "<pipeline_run_id>", "status": "running", "run_ids": [ … ] }

loop: GET ${base}/v1/pipelines/${pipeline.id}/runs/{id}
  until status ∈ { succeeded, partial, failed }`}
          </pre>

          <div className="flex items-center gap-3">
            <Button
              disabled={start.isPending || polling}
              onClick={() =>
                start.mutate(undefined, {
                  onSuccess: (created) => {
                    setRunId(created.id);
                    toast.success("Run dispatched");
                  },
                  onError: (err) => toast.error(err.detail || err.message),
                })
              }
              className="bg-brand-gradient text-brand-foreground shadow-[var(--shadow-glow)] hover:opacity-90"
            >
              {start.isPending ? (
                <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
              ) : (
                <Play className="mr-1.5 h-4 w-4" />
              )}
              Run now
            </Button>
            {polling && (
              <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <Loader2 className="h-3 w-3 animate-spin" /> polling…
              </span>
            )}
            {pipeline.state !== "active" && (
              <span className="text-xs text-warning">
                This pipeline is {pipeline.state} — a manual run still fires.
              </span>
            )}
          </div>

          {start.isError && (
            <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-xs text-destructive">
              {start.error.detail || start.error.message}
            </div>
          )}

          {run.data && (
            <>
              <Separator />
              <div className="space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-xs">{run.data.id}</span>
                  <StatusPill status={run.data.status} />
                </div>
                {run.data.status === "awaiting_approval" && (
                  <div className="rounded-md border border-warning/40 bg-warning/10 p-3 text-xs">
                    A sink needs human approval before it writes. Decide it on
                    the{" "}
                    <Link
                      to="/approvals"
                      className="text-brand underline underline-offset-2"
                    >
                      approvals
                    </Link>{" "}
                    page; this run resumes on its own once you do.
                  </div>
                )}
                <RunOutcome run={run.data} />
              </div>
            </>
          )}
        </CardContent>
      </Card>

      <Card className="h-fit">
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-1.5 text-sm">
            <Radio className="h-4 w-4" /> MCP client
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm text-muted-foreground">
          {/* Deliberately a pointer, not a panel. MCP is the pull plane: an
              agent calls a tool and waits for records. A pipeline is the push
              plane — there is no pipeline tool to call, and faking one here
              would misrepresent how the two planes relate. What an operator
              actually wants at this point is to check the *source* over MCP,
              which the Playground already does. */}
          <p>
            A pipeline has no MCP tool: MCP is the pull plane, where an agent
            asks for records and waits. This pipeline pushes.
          </p>
          <p>
            To exercise its source connection over MCP —{" "}
            <span className="font-mono text-xs">
              {pipeline.source.capability ?? "the default capability"}
            </span>{" "}
            — use the Playground.
          </p>
          <Button asChild variant="outline" size="sm">
            <Link to="/playground">
              Open Playground
              <ExternalLink className="ml-1.5 h-3.5 w-3.5" />
            </Link>
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
