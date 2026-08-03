/**
 * Route: /pipelines — the pipeline list (Build surface), Pipeline plane P6.
 *
 * The push-plane mirror of /connections: a Connection answers a request when
 * an agent asks, a Pipeline moves data when something fires
 * (docs/connectors/pipelines.md §1). Layout follows /connectors and /sinks —
 * hero, filter rail, card grid — so the three Build pages read as one surface.
 *
 * Data: GET /v1/pipelines (tenant-scoped by the X-Tenant-Id header, so this
 * page shows only the active tenant's pipelines).
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  Clock,
  Database,
  MousePointerClick,
  Network,
  Plus,
  Radio,
  Search,
  ShieldCheck,
  Webhook,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PipelineTemplateGallery } from "@/components/pipeline-template-gallery";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  usePipelineTemplates,
  usePipelines,
  useSinkTypes,
} from "@/lib/api/hooks";
import type { Pipeline, SinkType } from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/pipelines")({
  head: () => ({
    meta: [
      { title: "Pipelines · plumbr" },
      {
        name: "description",
        content:
          "Trigger-driven flows that move governed records from a connection to one or more sinks.",
      },
    ],
  }),
  component: PipelinesList,
});

const TRIGGER_ICON: Record<string, LucideIcon> = {
  manual: MousePointerClick,
  schedule: Clock,
  event: Zap,
};

const SINK_KIND_ICON: Record<string, LucideIcon> = {
  memory: Database,
  stream: Radio,
  push: Webhook,
  bridge: Network,
};

const FILTERS = [
  { id: "all", label: "All" },
  { id: "manual", label: "Manual" },
  { id: "schedule", label: "Scheduled" },
  { id: "event", label: "Event-driven" },
  { id: "paused", label: "Paused" },
] as const;

type FilterId = (typeof FILTERS)[number]["id"];

function matchesFilter(pipeline: Pipeline, filter: FilterId): boolean {
  if (filter === "all") return true;
  if (filter === "paused") return pipeline.state !== "active";
  return pipeline.trigger.type === filter;
}

function PipelinesList() {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<FilterId>("all");

  const pipelines = usePipelines();
  // The palette gives each sink its display name and kind; without it the
  // cards would show raw ids like `webhook-memory`.
  const sinkTypes = useSinkTypes();
  const templates = usePipelineTemplates();

  const rows = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (pipelines.data ?? []).filter((p) => {
      if (needle) {
        return (
          p.name.toLowerCase().includes(needle) ||
          p.display_name.toLowerCase().includes(needle) ||
          p.sinks.some((s) => s.sink_type.toLowerCase().includes(needle))
        );
      }
      return matchesFilter(p, filter);
    });
  }, [pipelines.data, query, filter]);

  const counts = useMemo(() => {
    const all = pipelines.data ?? [];
    const out = new Map<FilterId, number>();
    for (const f of FILTERS) {
      out.set(f.id, all.filter((p) => matchesFilter(p, f.id)).length);
    }
    return out;
  }, [pipelines.data]);

  const total = pipelines.data?.length ?? 0;

  return (
    <div className="mx-auto max-w-7xl space-y-10 p-6 lg:p-8">
      {/* Hero */}
      <section className="space-y-5">
        <div className="max-w-2xl space-y-3">
          <h1 className="font-display text-4xl font-semibold leading-tight md:text-5xl">
            Move data when something happens
          </h1>
          <p className="text-lg text-muted-foreground">
            A pipeline runs a connection on a trigger — manually, on a schedule,
            or on an inbound event — governs the records, and fans them out to
            every sink you wire up.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            asChild
            className="bg-brand-gradient text-brand-foreground shadow-[var(--shadow-glow)] hover:opacity-90"
          >
            <Link to="/pipelines/new">
              Build a pipeline
              <ArrowRight className="ml-1 h-4 w-4" />
            </Link>
          </Button>
          <Button asChild variant="outline">
            <Link to="/sinks">
              <BookOpen className="mr-1.5 h-4 w-4" /> Browse sinks
            </Link>
          </Button>
        </div>
        <p className="text-sm text-muted-foreground">
          A shield marks a pipeline that runs governed steps (DLP, classify)
          before any sink sees a record.
        </p>
      </section>

      {pipelines.isError && (
        <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
          <div>
            <div className="font-medium text-destructive">
              Couldn’t load pipelines
            </div>
            <div className="text-muted-foreground">
              {pipelines.error.message}
            </div>
          </div>
        </div>
      )}

      {/*
        Templates sit above the rail rather than inside the grid: they are a
        different kind of thing (a shape to start from, not a pipeline that
        exists), and a filter that hid them would be surprising. Emphasised
        while the tenant has none, since that is the moment a starting point is
        worth the most.
      */}
      <PipelineTemplateGallery
        templates={templates.data ?? []}
        sinkTypes={sinkTypes.data ?? []}
        loading={templates.isPending}
        prominent={!pipelines.isPending && total === 0}
      />

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[220px_1fr]">
        <aside className="space-y-4">
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search…"
              className="pl-9"
            />
          </div>
          <nav className="space-y-0.5">
            {FILTERS.map((f) => (
              <RailItem
                key={f.id}
                label={f.label}
                count={counts.get(f.id) ?? 0}
                active={filter === f.id && !query}
                onClick={() => {
                  setFilter(f.id);
                  setQuery("");
                }}
              />
            ))}
          </nav>
        </aside>

        <div>
          {pipelines.isPending ? (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton key={i} className="h-[148px] rounded-xl" />
              ))}
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
              <NewPipelineTile />
              {rows.map((p) => (
                <PipelineTile
                  key={p.id}
                  pipeline={p}
                  sinkTypes={sinkTypes.data ?? []}
                />
              ))}
            </div>
          )}

          {!pipelines.isPending && rows.length === 0 && (
            <div className="mt-3 rounded-lg border border-dashed border-border/60 py-12 text-center text-sm text-muted-foreground">
              {total === 0
                ? "No pipelines yet. Build one to move records from a connection into a sink."
                : "No pipelines match that search."}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function RailItem({
  label,
  count,
  active,
  onClick,
}: {
  label: string;
  count: number;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "flex w-full items-center justify-between rounded-md px-3 py-1.5 text-left text-sm transition-colors",
        active
          ? "bg-brand-soft/50 font-medium text-brand"
          : "text-muted-foreground hover:bg-muted/50 hover:text-foreground",
      )}
    >
      <span className="truncate">{label}</span>
      <span className="ml-2 shrink-0 text-xs tabular-nums opacity-70">
        {count}
      </span>
    </button>
  );
}

function NewPipelineTile() {
  return (
    <Link to="/pipelines/new" className="group">
      <Card className="flex h-full min-h-[148px] items-center justify-center border-dashed border-brand/40 bg-transparent transition hover:border-brand hover:bg-brand-soft/20">
        <CardContent className="flex flex-col items-center justify-center gap-2 p-4 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-brand/40 text-brand transition group-hover:bg-brand-soft/40">
            <Plus className="h-5 w-5" />
          </div>
          <div className="text-sm font-medium">New pipeline</div>
        </CardContent>
      </Card>
    </Link>
  );
}

/** "in 4 minutes" / "3 hours ago", or null when there is nothing to say. */
function relativeTime(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return null;
  const deltaMs = then - Date.now();
  const minutes = Math.round(Math.abs(deltaMs) / 60_000);
  const label =
    minutes < 1
      ? "less than a minute"
      : minutes < 60
        ? `${minutes} minute${minutes === 1 ? "" : "s"}`
        : minutes < 60 * 24
          ? `${Math.round(minutes / 60)} hour${Math.round(minutes / 60) === 1 ? "" : "s"}`
          : `${Math.round(minutes / (60 * 24))} day${Math.round(minutes / (60 * 24)) === 1 ? "" : "s"}`;
  return deltaMs >= 0 ? `in ${label}` : `${label} ago`;
}

function PipelineTile({
  pipeline,
  sinkTypes,
}: {
  pipeline: Pipeline;
  sinkTypes: SinkType[];
}) {
  const TriggerIcon = TRIGGER_ICON[pipeline.trigger.type] ?? MousePointerClick;
  const byId = new Map(sinkTypes.map((s) => [s.id, s]));
  const paused = pipeline.state !== "active";
  const governed = pipeline.steps.length > 0;
  const next = relativeTime(pipeline.next_run_at);

  return (
    <Link to="/pipelines/$id" params={{ id: pipeline.id }} className="group">
      <Card
        className={cn(
          "relative h-full min-h-[148px] border-border/60 transition hover:border-brand/40 hover:shadow-[var(--shadow-glow)]",
          paused && "opacity-70",
        )}
      >
        <CardContent className="flex h-full flex-col gap-3 p-4">
          <div className="flex items-start gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-border/60 bg-brand-soft/30 text-brand">
              <TriggerIcon className="h-4 w-4" />
            </div>
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium leading-tight">
                {pipeline.display_name || pipeline.name}
              </div>
              <div className="truncate font-mono text-[11px] text-muted-foreground">
                {pipeline.name}
              </div>
            </div>
            {governed && (
              <span
                className="shrink-0 text-success/70"
                title={`${pipeline.steps.length} governed step(s) run before any sink`}
              >
                <ShieldCheck className="h-4 w-4" />
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="outline" className="text-[10px] capitalize">
              {pipeline.trigger.type}
              {pipeline.trigger.type === "schedule" && pipeline.trigger.schedule
                ? ` · ${pipeline.trigger.schedule}`
                : ""}
            </Badge>
            {paused && (
              <Badge variant="secondary" className="text-[10px] capitalize">
                {pipeline.state}
              </Badge>
            )}
          </div>

          <div className="mt-auto flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-muted-foreground">
              {pipeline.sinks.slice(0, 4).map((sink, index) => {
                const meta = byId.get(sink.sink_type);
                const Icon = SINK_KIND_ICON[meta?.kind ?? ""] ?? Webhook;
                return (
                  <span
                    key={`${sink.sink_type}-${index}`}
                    title={meta?.display_name ?? sink.sink_type}
                    className="flex h-6 w-6 items-center justify-center rounded-md border border-border/60"
                  >
                    <Icon className="h-3 w-3" />
                  </span>
                );
              })}
              {pipeline.sinks.length > 4 && (
                <span className="text-[11px]">
                  +{pipeline.sinks.length - 4}
                </span>
              )}
            </div>
            {next && (
              <span className="shrink-0 text-[11px] text-muted-foreground">
                runs {next}
              </span>
            )}
          </div>
        </CardContent>
      </Card>
    </Link>
  );
}
