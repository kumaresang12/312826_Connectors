/**
 * The pipeline canvas — Pipeline plane P6 (docs/connectors/connector-sink.md §1, §4).
 *
 * A React Flow view of one pipeline: `trigger → source → steps… → sinks`.
 *
 * ## Why the topology is fixed
 *
 * The server stores a pipeline as a linear chain that fans out at the end.
 * There is no way to express two sources, a branch mid-chain, or a sink that
 * feeds another sink. A free-form editor would let an operator draw all three
 * and then fail on save, so instead the graph is *derived* from the pipeline
 * and laid out here: nodes are not draggable and edges cannot be redrawn.
 * What you can do is click a node to configure it, and add or remove steps and
 * sinks. Every graph this canvas can produce is one the server accepts.
 *
 * The component is presentational. It owns no pipeline state: the parent
 * passes a `PipelineGraph`, receives selection and add/remove intents, and
 * decides what to persist. That keeps it usable unchanged for the read-only
 * view on the detail page, where `onSelect` just drives a details panel.
 */

import {
  Background,
  Handle,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  Clock,
  Database,
  MousePointerClick,
  Network,
  Plug,
  Plus,
  Radio,
  ShieldCheck,
  Tag,
  Trash2,
  Webhook,
  Workflow,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { cn } from "@/lib/utils";
import type {
  PipelineSink,
  PipelineSource,
  PipelineStep,
  PipelineTrigger,
  SinkType,
  StepOutcome,
  SinkDelivery,
} from "@/lib/api/schemas";

// ---------------------------------------------------------------------------
// The model the canvas renders
// ---------------------------------------------------------------------------

export interface PipelineGraph {
  trigger: PipelineTrigger;
  source: PipelineSource;
  steps: PipelineStep[];
  sinks: PipelineSink[];
}

/** Which node the inspector is editing. */
export type NodeRef =
  | { kind: "trigger" }
  | { kind: "source" }
  | { kind: "step"; index: number }
  | { kind: "sink"; index: number };

export function sameNode(a: NodeRef | null, b: NodeRef | null): boolean {
  if (!a || !b || a.kind !== b.kind) return false;
  if (a.kind === "step" && b.kind === "step") return a.index === b.index;
  if (a.kind === "sink" && b.kind === "sink") return a.index === b.index;
  return true;
}

/** Per-node outcome badges, from a pipeline run. */
export interface GraphStatus {
  /** Overall run status, shown on the source node. */
  run?: string;
  /** P5 step outcomes, index-aligned with `graph.steps`. */
  steps?: StepOutcome[];
  /** Per-sink delivery, index-aligned with `graph.sinks`. */
  sinks?: SinkDelivery[];
}

export interface PipelineCanvasProps {
  graph: PipelineGraph;
  /** Palette entries, used for sink display names and kinds. */
  sinkTypes?: SinkType[];
  /** Connection id → label, so the source node can show a real name. */
  connectionLabels?: Record<string, string>;
  selected?: NodeRef | null;
  onSelect?: (ref: NodeRef) => void;
  /** Omit (or pass read-only) to hide every add / remove affordance. */
  onAddStep?: () => void;
  onAddSink?: () => void;
  onRemoveStep?: (index: number) => void;
  onRemoveSink?: (index: number) => void;
  status?: GraphStatus;
  className?: string;
}

// ---------------------------------------------------------------------------
// Layout
//
// Hand-computed rather than run through a layout library: the shape is known
// (one row per lane, sinks stacked at the end), and a dependency that solves
// arbitrary graphs would be solving a problem this canvas cannot pose.
// ---------------------------------------------------------------------------

const COL_W = 250;
const ROW_H = 116;
const NODE_W = 210;

// Where a horizontal edge meets a node, measured from its top edge. Matches the
// centre of the icon square: `py-2.5` (10px) + `mt-0.5` (2px) + half of `h-8`.
const SPINE_Y = 28;

type NodeKind = "trigger" | "source" | "step" | "sink" | "add";

interface NodeData extends Record<string, unknown> {
  kind: NodeKind;
  icon: IconKey;
  title: string;
  subtitle?: string;
  detail?: string;
  status?: string;
  tone?: "default" | "governed";
  active: boolean;
  onClick?: () => void;
  onRemove?: () => void;
}

// Icons travel as string keys so node data stays plain — React Flow compares
// data by identity on every render and a fresh component reference each time
// would defeat that.
type IconKey =
  | "manual"
  | "schedule"
  | "event"
  | "source"
  | "dlp"
  | "classify"
  | "step"
  | "memory"
  | "stream"
  | "push"
  | "bridge"
  | "add";

const ICONS: Record<IconKey, LucideIcon> = {
  manual: MousePointerClick,
  schedule: Clock,
  event: Zap,
  source: Plug,
  dlp: ShieldCheck,
  classify: Tag,
  step: Workflow,
  memory: Database,
  stream: Radio,
  push: Webhook,
  bridge: Network,
  add: Plus,
};

const STATUS_TONE: Record<string, string> = {
  succeeded: "bg-success/15 text-success",
  delivered: "bg-success/15 text-success",
  running: "bg-brand-soft text-brand",
  pending: "bg-muted text-muted-foreground",
  skipped: "bg-muted text-muted-foreground",
  awaiting_approval: "bg-warning/15 text-warning",
  partial: "bg-warning/15 text-warning",
  failed: "bg-destructive/15 text-destructive",
  refused: "bg-destructive/15 text-destructive",
};

function PipelineNode({ data }: NodeProps<Node<NodeData>>) {
  const Icon = ICONS[data.icon];
  const isAdd = data.kind === "add";
  return (
    // Mouse clicks arrive through React Flow's `onNodeClick`, not an `onClick`
    // here: the wrapper React Flow renders around this node sets
    // `pointer-events: none` unless the node is selectable, draggable, or the
    // canvas has an onNodeClick handler, and this canvas deliberately disables
    // the first two. Keyboard activation still has to be handled locally,
    // because that path never reaches React Flow.
    <div
      className={cn(
        "group relative w-[210px] rounded-xl border bg-card px-3 py-2.5 text-left shadow-sm transition",
        isAdd
          ? "border-dashed border-brand/40 bg-transparent hover:border-brand hover:bg-brand-soft/20"
          : "border-border/70 hover:border-brand/50",
        data.active && !isAdd && "border-brand shadow-[var(--shadow-glow)]",
        data.onClick && "cursor-pointer",
      )}
      role={data.onClick ? "button" : undefined}
      tabIndex={data.onClick ? 0 : undefined}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          data.onClick?.();
        }
      }}
    >
      {/* Handles are the anchor points for edges. They are never interactive:
          connections are derived from the pipeline, not drawn by hand.

          Left/right carry the spine. Top/bottom exist only so the dashed
          "add a step / add a sink" stubs can drop straight down from the node
          they attach to instead of cutting across the canvas diagonally; they
          are invisible because nothing ever connects to them by hand.

          The left/right pair is pinned to `SPINE_Y` rather than React Flow's
          default 50%: node height varies with how much a node has to say (a
          step showing `profile: permissive` is taller than a sink showing just
          its kind), so centring the handles would put two neighbours' anchors
          at different heights and bend a straight run into an S. A fixed offset
          from the top keeps every spine edge dead level — and lands on the icon
          row, so the line reads as entering the node rather than its padding. */}
      <Handle
        type="target"
        position={Position.Left}
        isConnectable={false}
        style={{ top: SPINE_Y }}
        className="!h-1.5 !w-1.5 !border-0 !bg-border"
      />
      <Handle
        type="source"
        position={Position.Right}
        isConnectable={false}
        style={{ top: SPINE_Y }}
        className="!h-1.5 !w-1.5 !border-0 !bg-border"
      />
      <Handle
        id="down"
        type="source"
        position={Position.Bottom}
        isConnectable={false}
        className="!h-1.5 !w-1.5 !border-0 !bg-transparent !opacity-0"
      />
      <Handle
        id="up"
        type="target"
        position={Position.Top}
        isConnectable={false}
        className="!h-1.5 !w-1.5 !border-0 !bg-transparent !opacity-0"
      />

      <div className="flex items-start gap-2.5">
        <div
          className={cn(
            "mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border",
            isAdd
              ? "border-brand/40 text-brand"
              : "border-border/60 bg-brand-soft/30 text-brand",
          )}
        >
          <Icon className="h-4 w-4" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium leading-tight">
            {data.title}
          </div>
          {data.subtitle && (
            <div className="truncate text-[11px] text-muted-foreground">
              {data.subtitle}
            </div>
          )}
          {data.detail && (
            <div className="mt-1 truncate font-mono text-[10px] text-muted-foreground">
              {data.detail}
            </div>
          )}
          {data.status && (
            <span
              className={cn(
                "mt-1.5 inline-block rounded px-1.5 py-0.5 text-[10px] font-medium",
                STATUS_TONE[data.status] ?? "bg-muted text-muted-foreground",
              )}
            >
              {data.status.replace(/_/g, " ")}
            </span>
          )}
        </div>
        {data.tone === "governed" && (
          <span
            className="mt-0.5 shrink-0 text-success/70"
            title="Governed — the transform runs before the write"
          >
            <ShieldCheck className="h-3.5 w-3.5" />
          </span>
        )}
      </div>

      {data.onRemove && (
        <button
          type="button"
          title="Remove"
          onClick={(e) => {
            e.stopPropagation();
            data.onRemove?.();
          }}
          className="absolute -right-2 -top-2 hidden h-5 w-5 items-center justify-center rounded-full border border-border bg-card text-muted-foreground shadow-sm hover:text-destructive group-hover:flex"
        >
          <Trash2 className="h-3 w-3" />
        </button>
      )}
    </div>
  );
}

const NODE_TYPES = { pipeline: PipelineNode };

// ---------------------------------------------------------------------------
// Graph → React Flow nodes + edges
// ---------------------------------------------------------------------------

function triggerLabel(trigger: PipelineTrigger): {
  icon: IconKey;
  subtitle: string;
  detail?: string;
} {
  if (trigger.type === "schedule") {
    return {
      icon: "schedule",
      subtitle: "Schedule",
      detail: trigger.schedule || "not set",
    };
  }
  if (trigger.type === "event") {
    const ev = (trigger.event ?? {}) as Record<string, unknown>;
    const connector = typeof ev.connector === "string" ? ev.connector : "any";
    const capability =
      typeof ev.capability === "string" ? ev.capability : "any";
    return {
      icon: "event",
      subtitle: "Event",
      detail: `${connector} · ${capability}`,
    };
  }
  return { icon: "manual", subtitle: "Manual", detail: "Run now / :run" };
}

function stepLabel(step: PipelineStep): {
  icon: IconKey;
  title: string;
  detail?: string;
} {
  // The step schema is passthrough (the server's registry can add options
  // without a client change), so per-type options are read off the raw record.
  const config = step as Record<string, unknown>;
  if (step.type === "dlp") {
    const profile =
      typeof config.profile === "string" ? config.profile : "strict";
    return { icon: "dlp", title: "DLP", detail: `profile: ${profile}` };
  }
  if (step.type === "classify") {
    const fallback =
      typeof config.default === "string" ? config.default : "internal";
    return {
      icon: "classify",
      title: "Classify",
      detail: `default: ${fallback}`,
    };
  }
  return { icon: "step", title: step.type };
}

function sinkIcon(kind: string | undefined): IconKey {
  if (
    kind === "memory" ||
    kind === "stream" ||
    kind === "push" ||
    kind === "bridge"
  ) {
    return kind;
  }
  return "push";
}

/** A short, human line describing where a sink actually writes. */
function sinkDetail(sink: PipelineSink): string | undefined {
  const config = sink.config ?? {};
  for (const key of ["corpus", "url", "connection_id", "table", "channel"]) {
    const value = config[key];
    if (typeof value === "string" && value) return `${key}: ${value}`;
  }
  return undefined;
}

function buildGraph(props: PipelineCanvasProps): {
  nodes: Node<NodeData>[];
  edges: Edge[];
} {
  const {
    graph,
    sinkTypes = [],
    connectionLabels = {},
    selected = null,
    onSelect,
    onAddStep,
    onAddSink,
    onRemoveStep,
    onRemoveSink,
    status,
  } = props;

  const byId = new Map(sinkTypes.map((s) => [s.id, s]));
  const nodes: Node<NodeData>[] = [];
  const edges: Edge[] = [];

  const push = (id: string, col: number, row: number, data: NodeData) => {
    nodes.push({
      id,
      type: "pipeline",
      position: { x: col * COL_W, y: row * ROW_H },
      data,
      draggable: false,
      selectable: false,
      width: NODE_W,
    });
  };

  const link = (
    source: string,
    target: string,
    opts: { animated?: boolean; ghost?: boolean; down?: boolean } = {},
  ) => {
    edges.push({
      id: `${source}->${target}`,
      source,
      target,
      // `down` routes through the top/bottom handles, which is what keeps a
      // stub under its own node a straight vertical rather than a diagonal
      // reaching across from the previous node's right edge.
      sourceHandle: opts.down ? "down" : undefined,
      targetHandle: opts.down ? "up" : undefined,
      type: "smoothstep",
      animated: opts.animated ?? false,
      focusable: false,
      reconnectable: false,
      style: {
        strokeWidth: 1.5,
        ...(opts.ghost
          ? { strokeDasharray: "5 5", opacity: 0.45 }
          : { opacity: 0.85 }),
      },
    });
  };

  // --- Trigger + source -----------------------------------------------------
  const t = triggerLabel(graph.trigger);
  push("trigger", 0, 0, {
    kind: "trigger",
    icon: t.icon,
    title: "Trigger",
    subtitle: t.subtitle,
    detail: t.detail,
    active: sameNode(selected, { kind: "trigger" }),
    onClick: onSelect ? () => onSelect({ kind: "trigger" }) : undefined,
  });

  const connectionId = graph.source.connection_id;
  push("source", 1, 0, {
    kind: "source",
    icon: "source",
    title: connectionId
      ? (connectionLabels[connectionId] ?? connectionId)
      : "Pick a connection",
    subtitle: "Source",
    detail: graph.source.capability
      ? `capability: ${graph.source.capability}`
      : "default capability",
    status: status?.run,
    active: sameNode(selected, { kind: "source" }),
    onClick: onSelect ? () => onSelect({ kind: "source" }) : undefined,
  });
  link("trigger", "source", { animated: status?.run === "running" });

  // --- Steps ----------------------------------------------------------------
  //
  // The spine — trigger, source, steps, then the first sink — stays on row 0,
  // so the pipeline reads as one straight line left to right. The two "add"
  // affordances hang one row below the node they would insert after, joined by
  // a short vertical stub. Giving them their own column instead (the first
  // attempt) pushed the sinks right and left the solid spine cutting diagonally
  // past the placeholder.
  let col = 2;
  let previous = "source";
  let previousCol = 1;
  graph.steps.forEach((step, index) => {
    const label = stepLabel(step);
    const outcome = status?.steps?.[index];
    const id = `step-${index}`;
    push(id, col, 0, {
      kind: "step",
      icon: label.icon,
      title: label.title,
      subtitle: `Step ${index + 1}`,
      detail: outcome
        ? `${outcome.records_in ?? "?"} in · ${outcome.records_out ?? "?"} out`
        : label.detail,
      tone: "governed",
      active: sameNode(selected, { kind: "step", index }),
      onClick: onSelect ? () => onSelect({ kind: "step", index }) : undefined,
      onRemove: onRemoveStep ? () => onRemoveStep(index) : undefined,
    });
    link(previous, id);
    previous = id;
    previousCol = col;
    col += 1;
  });

  if (onAddStep) {
    push("add-step", previousCol, 1, {
      kind: "add",
      icon: "add",
      title: "Add a governed step",
      subtitle: "DLP · classify",
      active: false,
      onClick: onAddStep,
    });
    link(previous, "add-step", { ghost: true, down: true });
  }

  // --- Sinks (the fan-out) --------------------------------------------------
  const sinkCol = col;
  graph.sinks.forEach((sink, index) => {
    const meta = byId.get(sink.sink_type);
    const delivery = status?.sinks?.[index];
    const id = `sink-${index}`;
    push(id, sinkCol, index, {
      kind: "sink",
      icon: sinkIcon(meta?.kind),
      title: meta?.display_name ?? sink.sink_type,
      subtitle: meta ? `${meta.kind} sink` : "sink",
      detail: sinkDetail(sink),
      status: delivery?.status,
      tone: meta?.governed ? "governed" : "default",
      active: sameNode(selected, { kind: "sink", index }),
      onClick: onSelect ? () => onSelect({ kind: "sink", index }) : undefined,
      onRemove: onRemoveSink ? () => onRemoveSink(index) : undefined,
    });
    link(previous, id, { animated: delivery?.status === "pending" });
  });

  if (onAddSink) {
    const last = graph.sinks.length - 1;
    push("add-sink", sinkCol, graph.sinks.length, {
      kind: "add",
      icon: "add",
      title: "Add a sink",
      subtitle: "Fan out to another destination",
      active: false,
      onClick: onAddSink,
    });
    // With no sinks yet the placeholder sits on the spine, so the stub is the
    // horizontal continuation of the chain. Once there is one, it stacks
    // underneath and drops from the sink above it.
    if (last >= 0) {
      link(`sink-${last}`, "add-sink", { ghost: true, down: true });
    } else {
      link(previous, "add-sink", { ghost: true });
    }
  }

  return { nodes, edges };
}

// ---------------------------------------------------------------------------
// The canvas
// ---------------------------------------------------------------------------

/**
 * React Flow measures the DOM to lay out and fit the view, so it only renders
 * once mounted in the browser. Rendering it during SSR produces markup the
 * client immediately replaces — a hydration mismatch on every page load — so
 * the server gets a same-sized placeholder instead.
 */
function useMounted(): boolean {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  return mounted;
}

export function PipelineCanvas(props: PipelineCanvasProps) {
  const mounted = useMounted();
  const { nodes, edges } = useMemo(() => buildGraph(props), [props]);

  return (
    <div
      className={cn(
        "h-[420px] w-full overflow-hidden rounded-xl border border-border/60 bg-muted/20",
        props.className,
      )}
    >
      {mounted ? (
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          fitView
          fitViewOptions={{ padding: 0.25, maxZoom: 1 }}
          minZoom={0.4}
          maxZoom={1.4}
          // Every interaction that could produce a graph the server cannot
          // store is off: no dragging nodes, no drawing or deleting edges.
          nodesDraggable={false}
          nodesConnectable={false}
          edgesFocusable={false}
          elementsSelectable={false}
          // Required, not merely convenient: with dragging and selection both
          // off, this handler is the only thing that makes React Flow give its
          // nodes pointer events at all. Without it every node — including
          // "Add a step" and "Add a sink" — is inert.
          onNodeClick={(_, node) => node.data.onClick?.()}
          proOptions={{ hideAttribution: true }}
        >
          <Background gap={18} size={1} className="opacity-60" />
        </ReactFlow>
      ) : (
        <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
          Loading canvas…
        </div>
      )}
    </div>
  );
}

/** Build the `connection id → label` map both canvas callers need. */
export function connectionLabelMap(
  instances: { id: string; display_name: string; name: string }[] | undefined,
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const i of instances ?? []) out[i.id] = i.display_name || i.name;
  return out;
}
