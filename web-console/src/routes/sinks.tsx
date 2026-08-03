/**
 * Route: /sinks — the sink catalogue (Build surface).
 *
 * Design reference: docs/connectors/sink.md (the four-kind taxonomy this page
 * renders) and docs/connectors/connector-sink.md (the visual builder this
 * catalogue is the palette for).
 *
 * Data comes from `GET /v1/sinks/types` (the registry added in P0), so this
 * page and the pipeline builder's sink palette cannot disagree about what
 * exists — which they did while this list was a hand-maintained constant.
 * Icons stay client-side: the server has no business shipping lucide names.
 *
 * A "sink" is any destination a connector's governed output flows into. The
 * four kinds differ in *where* they plug in and whether the governed pipeline
 * (chunk → DLP → classify → cite → ACL) runs before the write:
 *   A. memory  — implement EnterpriseMemoryPort            (governed)
 *   B. stream  — consume cf.events.{tenant}.{connector}    (raw)
 *   C. push    — a northbound-webhooks subscription        (raw)
 *   D. bridge  — ingestion-webhook-sink                    (governed)
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  Boxes,
  Cpu,
  Database,
  HardDrive,
  Layers3,
  type LucideIcon,
  MessageSquare,
  Network,
  Plus,
  Radio,
  Search,
  Share2,
  ShieldCheck,
  Ticket,
  Warehouse,
  Webhook,
  Workflow,
  Zap,
} from "lucide-react";
import { useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { useSinkTypes } from "@/lib/api/hooks";
import type { SinkType } from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/sinks")({
  head: () => ({
    meta: [
      { title: "Sinks · plumbr" },
      {
        name: "description",
        content:
          "Every destination a connector's governed output can flow into — memory, stream, push, and bridge sinks.",
      },
    ],
  }),
  component: SinksCatalog,
});

// ---------------------------------------------------------------------------
// Taxonomy (docs/connectors/sink.md §2)
// ---------------------------------------------------------------------------

type SinkKind = SinkType["kind"];

interface KindMeta {
  id: SinkKind;
  label: string;
  blurb: string;
  governed: boolean;
  icon: LucideIcon;
}

const KINDS: KindMeta[] = [
  {
    id: "memory",
    label: "Memory / retrieval",
    blurb:
      "Governed chunks land in a queryable store for RAG. The pipeline (chunk · DLP · classify · cite · ACL) runs before the write.",
    governed: true,
    icon: Database,
  },
  {
    id: "bridge",
    label: "Webhook → memory bridge",
    blurb:
      "An event triggers governed ingestion into a memory sink. Same pipeline as the scheduled lane, driven by a signed webhook.",
    governed: true,
    icon: Workflow,
  },
  {
    id: "push",
    label: "Outbound push",
    blurb:
      "A signed EventEnvelope is delivered over HTTPS to an external endpoint. Raw records — the consumer owns governance.",
    governed: false,
    icon: Webhook,
  },
  {
    id: "stream",
    label: "Stream / analytics",
    blurb:
      "Consume the tenant event topic cf.events.{tenant}.{connector}. Raw records for warehouses, lakes, and other buses.",
    governed: false,
    icon: Radio,
  },
];

const KIND_BY_ID: Record<SinkKind, KindMeta> = Object.fromEntries(
  KINDS.map((k) => [k.id, k]),
) as Record<SinkKind, KindMeta>;

// ---------------------------------------------------------------------------
// Icons
//
// Keyed by sink id, with a per-kind fallback so a sink added server-side still
// renders a sensible tile before anyone touches this file.
// ---------------------------------------------------------------------------

const ICON_BY_ID: Record<string, LucideIcon> = {
  cognee: Network,
  inmemory: Cpu,
  "event-topic": Radio,
  "outbound-webhook": Webhook,
  "webhook-memory": Workflow,
  "connection.write": Ticket,
  pgvector: Database,
  qdrant: Boxes,
  weaviate: Boxes,
  pinecone: Boxes,
  opensearch: Search,
  neo4j: Share2,
  redis: Zap,
  snowflake: Warehouse,
  bigquery: Warehouse,
  "s3-parquet": HardDrive,
  iceberg: Layers3,
  slack: MessageSquare,
  "servicenow-out": Ticket,
};

const ICON_BY_KIND: Record<SinkKind, LucideIcon> = {
  memory: Database,
  stream: Radio,
  push: Webhook,
  bridge: Workflow,
};

function iconFor(sink: SinkType): LucideIcon {
  return ICON_BY_ID[sink.id] ?? ICON_BY_KIND[sink.kind] ?? Boxes;
}

// ---------------------------------------------------------------------------
// Presentation
// ---------------------------------------------------------------------------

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

function CustomTile() {
  return (
    <Link to="/connections/new" className="group">
      <Card className="flex h-full min-h-[132px] items-center justify-center border-dashed border-brand/40 bg-transparent transition hover:border-brand hover:bg-brand-soft/20">
        <CardContent className="flex flex-col items-center justify-center gap-2 p-4 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-brand/40 text-brand transition group-hover:bg-brand-soft/40">
            <Plus className="h-5 w-5" />
          </div>
          <div className="text-sm font-medium">Custom sink…</div>
        </CardContent>
      </Card>
    </Link>
  );
}

function SinkTile({ sink }: { sink: SinkType }) {
  const Icon = iconFor(sink);
  const kind = KIND_BY_ID[sink.kind];
  const planned = sink.status === "planned";
  return (
    <Card
      title={sink.description}
      className={cn(
        "relative flex h-full min-h-[132px] items-center justify-center border-border/60 transition hover:border-brand/40 hover:shadow-[var(--shadow-glow)]",
        planned && "opacity-70",
      )}
    >
      <span
        className={cn(
          "absolute right-2.5 top-2.5 h-2 w-2 rounded-full",
          sink.status === "available" ? "bg-success" : "bg-muted-foreground/40",
        )}
        title={sink.status === "available" ? "Available" : "Planned"}
      />
      {sink.governed && (
        <span
          className="absolute left-2.5 top-2.5 text-success/70"
          title="Governed — full pipeline runs before the write"
        >
          <ShieldCheck className="h-3.5 w-3.5" />
        </span>
      )}
      <CardContent className="flex flex-col items-center justify-center gap-3 p-4 text-center">
        <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-border/60 bg-brand-soft/30 text-brand">
          <Icon className="h-6 w-6" />
        </div>
        <div className="space-y-0.5">
          <div className="line-clamp-2 text-sm font-medium leading-tight">
            {sink.display_name}
          </div>
          <div className="text-[11px] text-muted-foreground">{kind.label}</div>
        </div>
      </CardContent>
    </Card>
  );
}

function SinksCatalog() {
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<SinkKind | "all">("all");

  const sinks = useSinkTypes();
  // Memoised so the `?? []` fallback is not a fresh array on every render, which
  // would defeat the two useMemos below while the query is still loading.
  const all = useMemo(() => sinks.data ?? [], [sinks.data]);

  // A non-empty query searches the whole catalogue; with no query we filter
  // by the selected kind in the left rail.
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return all.filter((s) => {
      if (q) {
        return (
          s.display_name.toLowerCase().includes(q) ||
          s.id.toLowerCase().includes(q) ||
          s.description.toLowerCase().includes(q) ||
          s.kind.toLowerCase().includes(q) ||
          KIND_BY_ID[s.kind].label.toLowerCase().includes(q)
        );
      }
      return kind === "all" || s.kind === kind;
    });
  }, [all, query, kind]);

  const countByKind = useMemo(() => {
    const m = new Map<SinkKind, number>();
    for (const s of all) m.set(s.kind, (m.get(s.kind) ?? 0) + 1);
    return m;
  }, [all]);

  return (
    <div className="mx-auto max-w-7xl space-y-10 p-6 lg:p-8">
      {/* Hero */}
      <section className="space-y-5">
        <div className="max-w-2xl space-y-3">
          <h1 className="font-display text-4xl font-semibold leading-tight md:text-5xl">
            Send governed output anywhere
          </h1>
          <p className="text-lg text-muted-foreground">
            Memory stores, streams, webhooks, and warehouses.{" "}
            <span className="text-success">Governed</span> sinks run the full
            pipeline (chunk · DLP · classify · cite · ACL) before the write;{" "}
            <span className="text-muted-foreground">raw</span> sinks hand
            records to a consumer that owns governance.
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
            <Link to="/docs">
              <BookOpen className="mr-1.5 h-4 w-4" /> API explorer
            </Link>
          </Button>
        </div>
        <p className="text-sm text-muted-foreground">
          A green dot marks sinks available today; the rest are on the roadmap.
          A shield marks governed destinations.
        </p>
      </section>

      {sinks.isError && (
        <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
          <div>
            <div className="font-medium text-destructive">
              Couldn’t load the sink catalogue
            </div>
            <div className="text-muted-foreground">{sinks.error.message}</div>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[220px_1fr]">
        {/* Left rail: search + kinds */}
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
            <RailItem
              label="All"
              count={all.length}
              active={kind === "all" && !query}
              onClick={() => {
                setKind("all");
                setQuery("");
              }}
            />
            {KINDS.map((k) => (
              <RailItem
                key={k.id}
                label={k.label}
                count={countByKind.get(k.id) ?? 0}
                active={kind === k.id && !query}
                onClick={() => {
                  setKind(k.id);
                  setQuery("");
                }}
              />
            ))}
          </nav>
        </aside>

        {/* Grid of sink tiles */}
        <div>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
            <CustomTile />
            {sinks.isPending
              ? Array.from({ length: 8 }).map((_, i) => (
                  <Skeleton key={i} className="h-[132px] rounded-xl" />
                ))
              : filtered.map((sink) => <SinkTile key={sink.id} sink={sink} />)}
          </div>

          {!sinks.isPending && filtered.length === 0 && (
            <div className="mt-3 rounded-lg border border-dashed border-border/60 py-12 text-center text-sm text-muted-foreground">
              No sinks match that search.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
