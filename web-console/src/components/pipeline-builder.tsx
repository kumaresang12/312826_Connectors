/**
 * The pipeline builder — Pipeline plane P6 (docs/connectors/connector-sink.md §4).
 *
 * Canvas on the left, inspector for the selected node on the right. Shared by
 * `/pipelines/new` and `/pipelines/$id/edit`: the difference between creating
 * and editing is which mutation the parent route calls on save, plus the
 * identity fields (name, tenant) that only a new pipeline sets.
 *
 * The builder owns the working draft and hands the parent a finished
 * `PipelineDraft` on save. It never fetches or writes a pipeline itself — the
 * routes do that, so this component stays testable and the "unsaved changes"
 * question has exactly one owner.
 */

import { AlertTriangle, Save, X } from "lucide-react";
import { useMemo, useState } from "react";

import {
  PipelineCanvas,
  connectionLabelMap,
  type NodeRef,
  type PipelineGraph,
} from "@/components/pipeline-canvas";
import {
  JsonTextarea,
  SchemaForm,
  missingRequired,
} from "@/components/schema-form";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import {
  useConnectorInstances,
  useConnectorVersions,
  useSinkTypes,
} from "@/lib/api/hooks";
import type {
  PipelineSink,
  PipelineStep,
  PipelineTrigger,
  SinkType,
} from "@/lib/api/schemas";

// ---------------------------------------------------------------------------
// Draft model
// ---------------------------------------------------------------------------

export interface PipelineDraft extends PipelineGraph {
  /** Slug — immutable after create (the server has no rename). */
  name: string;
  display_name: string;
}

export const EMPTY_DRAFT: PipelineDraft = {
  name: "",
  display_name: "",
  trigger: { type: "manual" },
  source: { connection_id: "", capability: null, input: {} },
  steps: [],
  sinks: [],
};

/** DLP profiles the server's step registry accepts (pipeline_steps.PROFILES). */
const DLP_PROFILES = ["strict", "permissive", "shadow"] as const;

/** cf_core.residency.DataClass, strictest last. */
const DATA_CLASSES = [
  "public",
  "internal",
  "confidential",
  "restricted",
  "pii",
  "phi",
  "gxp",
] as const;

const STEP_TYPES = [
  { id: "dlp", label: "DLP — scan and redact, or refuse" },
  { id: "classify", label: "Classify — assign a sensitivity class" },
] as const;

// `PipelineStep` is a passthrough schema, so per-type options are not in its
// static type; these are the two starting shapes the step registry accepts.
const NEW_DLP_STEP = { type: "dlp", profile: "strict" } as PipelineStep;
const NEW_CLASSIFY_STEP = {
  type: "classify",
  default: "internal",
} as PipelineStep;

// ---------------------------------------------------------------------------
// Validation
//
// Mirrors what the server enforces so the operator sees a problem while the
// form is still in front of them. The server remains the authority: this is a
// courtesy, not a substitute.
// ---------------------------------------------------------------------------

const NAME_RE = /^[a-z][a-z0-9_-]{1,62}[a-z0-9]$/;

export function draftProblems(
  draft: PipelineDraft,
  sinkTypes: SinkType[],
  { requireName }: { requireName: boolean },
): string[] {
  const problems: string[] = [];

  if (requireName && !NAME_RE.test(draft.name)) {
    problems.push(
      "Name must be lowercase letters, digits, dashes or underscores (3–64 chars) and start with a letter.",
    );
  }
  if (!draft.source.connection_id) {
    problems.push("Pick a source connection.");
  }
  if (draft.trigger.type === "schedule" && !draft.trigger.schedule) {
    problems.push("A schedule trigger needs a cron or interval expression.");
  }
  if (draft.sinks.length === 0) {
    problems.push(
      "Add at least one sink — a pipeline with none discards its records.",
    );
  }

  const byId = new Map(sinkTypes.map((s) => [s.id, s]));
  draft.sinks.forEach((sink, index) => {
    const meta = byId.get(sink.sink_type);
    if (!meta) {
      problems.push(`Sink ${index + 1}: pick a sink type.`);
      return;
    }
    if (meta.status === "planned") {
      problems.push(
        `Sink ${index + 1} (${meta.display_name}) is on the roadmap and cannot run yet.`,
      );
    }
    const missing = missingRequired(meta.config_schema, sink.config);
    if (missing.length > 0) {
      problems.push(
        `Sink ${index + 1} (${meta.display_name}) needs: ${missing.join(", ")}.`,
      );
    }
  });

  return problems;
}

// ---------------------------------------------------------------------------
// The builder
// ---------------------------------------------------------------------------

export interface PipelineBuilderProps {
  initial: PipelineDraft;
  /** False on the edit route: the server cannot rename a pipeline. */
  editableName?: boolean;
  saving?: boolean;
  saveLabel?: string;
  error?: string | null;
  onSave: (draft: PipelineDraft) => void;
  onCancel: () => void;
}

export function PipelineBuilder({
  initial,
  editableName = true,
  saving = false,
  saveLabel = "Save pipeline",
  error = null,
  onSave,
  onCancel,
}: PipelineBuilderProps) {
  const [draft, setDraft] = useState<PipelineDraft>(initial);
  const [selected, setSelected] = useState<NodeRef | null>({ kind: "source" });

  const instances = useConnectorInstances();
  const sinkTypes = useSinkTypes();

  const labels = useMemo(
    () => connectionLabelMap(instances.data),
    [instances.data],
  );
  const problems = useMemo(
    () =>
      draftProblems(draft, sinkTypes.data ?? [], { requireName: editableName }),
    [draft, sinkTypes.data, editableName],
  );

  const patch = (next: Partial<PipelineDraft>) =>
    setDraft((current) => ({ ...current, ...next }));

  const addStep = () => {
    setDraft((current) => ({
      ...current,
      steps: [...current.steps, NEW_DLP_STEP],
    }));
    setSelected({ kind: "step", index: draft.steps.length });
  };

  const addSink = () => {
    setDraft((current) => ({
      ...current,
      sinks: [...current.sinks, { sink_type: "", config: {} }],
    }));
    setSelected({ kind: "sink", index: draft.sinks.length });
  };

  const removeAt = (kind: "step" | "sink", index: number) => {
    setDraft((current) => {
      const key = kind === "step" ? "steps" : "sinks";
      const list = [...current[key]];
      list.splice(index, 1);
      return { ...current, [key]: list } as PipelineDraft;
    });
    // Selection is index-based, so dropping the selected node (or one before
    // it) would leave the inspector editing a different node than the operator
    // clicked. Falling back to the source is the one choice that is never wrong.
    if (selected?.kind === kind && selected.index >= index) {
      setSelected({ kind: "source" });
    }
  };

  return (
    <div className="grid grid-cols-1 gap-6 xl:grid-cols-[1fr_380px]">
      <div className="space-y-4">
        <PipelineCanvas
          graph={draft}
          sinkTypes={sinkTypes.data}
          connectionLabels={labels}
          selected={selected}
          onSelect={setSelected}
          onAddStep={addStep}
          onAddSink={addSink}
          onRemoveStep={(i) => removeAt("step", i)}
          onRemoveSink={(i) => removeAt("sink", i)}
          className="h-[460px]"
        />

        {editableName && (
          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="text-sm">Identity</CardTitle>
            </CardHeader>
            <CardContent className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="pl-name" className="text-xs">
                  Name <span className="text-destructive">*</span>
                </Label>
                <Input
                  id="pl-name"
                  value={draft.name}
                  onChange={(e) => patch({ name: e.target.value })}
                  placeholder="crm-to-graph"
                  className="font-mono text-sm"
                />
                <p className="text-[11px] text-muted-foreground">
                  Permanent — the server has no rename.
                </p>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="pl-display" className="text-xs">
                  Display name
                </Label>
                <Input
                  id="pl-display"
                  value={draft.display_name}
                  onChange={(e) => patch({ display_name: e.target.value })}
                  placeholder="CRM contacts → knowledge graph"
                />
              </div>
            </CardContent>
          </Card>
        )}

        {(problems.length > 0 || error) && (
          <div className="space-y-2 rounded-lg border border-warning/40 bg-warning/10 p-4 text-sm">
            {error && (
              <div className="flex items-start gap-2">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
                <span className="text-destructive">{error}</span>
              </div>
            )}
            {problems.map((p) => (
              <div key={p} className="flex items-start gap-2">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
                <span className="text-muted-foreground">{p}</span>
              </div>
            ))}
          </div>
        )}

        <div className="flex items-center gap-3">
          <Button
            onClick={() => onSave(draft)}
            disabled={saving || problems.length > 0}
            className="bg-brand-gradient text-brand-foreground shadow-[var(--shadow-glow)] hover:opacity-90"
          >
            <Save className="mr-1.5 h-4 w-4" />
            {saving ? "Saving…" : saveLabel}
          </Button>
          <Button variant="outline" onClick={onCancel} disabled={saving}>
            <X className="mr-1.5 h-4 w-4" /> Cancel
          </Button>
        </div>
      </div>

      {/* Inspector */}
      <Card className="h-fit xl:sticky xl:top-20">
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">
            {selected ? INSPECTOR_TITLE[selected.kind] : "Nothing selected"}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {!selected ? (
            <p className="text-sm text-muted-foreground">
              Click a node on the canvas to configure it.
            </p>
          ) : selected.kind === "trigger" ? (
            <TriggerInspector
              trigger={draft.trigger}
              onChange={(trigger) => patch({ trigger })}
            />
          ) : selected.kind === "source" ? (
            <SourceInspector draft={draft} onChange={patch} />
          ) : selected.kind === "step" ? (
            <StepInspector
              key={`step-${selected.index}`}
              step={draft.steps[selected.index]}
              onChange={(step) =>
                setDraft((current) => {
                  const steps = [...current.steps];
                  steps[selected.index] = step;
                  return { ...current, steps };
                })
              }
            />
          ) : (
            <SinkInspector
              key={`sink-${selected.index}`}
              sink={draft.sinks[selected.index]}
              sinkTypes={sinkTypes.data ?? []}
              onChange={(sink) =>
                setDraft((current) => {
                  const sinks = [...current.sinks];
                  sinks[selected.index] = sink;
                  return { ...current, sinks };
                })
              }
            />
          )}
        </CardContent>
      </Card>
    </div>
  );
}

const INSPECTOR_TITLE: Record<NodeRef["kind"], string> = {
  trigger: "Trigger",
  source: "Source",
  step: "Governed step",
  sink: "Sink",
};

// ---------------------------------------------------------------------------
// Inspectors
// ---------------------------------------------------------------------------

function TriggerInspector({
  trigger,
  onChange,
}: {
  trigger: PipelineTrigger;
  onChange: (next: PipelineTrigger) => void;
}) {
  const event = (trigger.event ?? {}) as Record<string, unknown>;
  const setEvent = (key: string, value: string) => {
    const next = { ...event };
    if (value) next[key] = value;
    else delete next[key];
    onChange({ ...trigger, event: next });
  };

  return (
    <div className="space-y-4">
      <div className="space-y-1.5">
        <Label className="text-xs">Fires on</Label>
        <Select
          value={trigger.type}
          onValueChange={(type) =>
            // Clearing the other trigger's fields keeps the saved pipeline
            // honest: a manual pipeline carrying a leftover cron reads as
            // scheduled to anyone looking at the row.
            onChange({
              type: type as PipelineTrigger["type"],
              schedule: type === "schedule" ? (trigger.schedule ?? "") : null,
              event: type === "event" ? (trigger.event ?? {}) : null,
            })
          }
        >
          <SelectTrigger>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="manual">Manual — Run now</SelectItem>
            <SelectItem value="schedule">
              Schedule — cron or interval
            </SelectItem>
            <SelectItem value="event">
              Event — an inbound vendor event
            </SelectItem>
          </SelectContent>
        </Select>
      </div>

      {trigger.type === "schedule" && (
        <div className="space-y-1.5">
          <Label htmlFor="tr-schedule" className="text-xs">
            Expression <span className="text-destructive">*</span>
          </Label>
          <Input
            id="tr-schedule"
            value={trigger.schedule ?? ""}
            onChange={(e) => onChange({ ...trigger, schedule: e.target.value })}
            placeholder="15m"
            className="font-mono text-sm"
          />
          <p className="text-[11px] text-muted-foreground">
            An interval (<span className="font-mono">30s</span>,{" "}
            <span className="font-mono">15m</span>,{" "}
            <span className="font-mono">6h</span>) or a 5-field cron expression.
          </p>
        </div>
      )}

      {trigger.type === "event" && (
        <div className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="tr-connector" className="text-xs">
              Connector
            </Label>
            <Input
              id="tr-connector"
              value={typeof event.connector === "string" ? event.connector : ""}
              onChange={(e) => setEvent("connector", e.target.value)}
              placeholder="servicenow"
              className="font-mono text-sm"
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="tr-capability" className="text-xs">
              Capability
            </Label>
            <Input
              id="tr-capability"
              value={
                typeof event.capability === "string" ? event.capability : ""
              }
              onChange={(e) => setEvent("capability", e.target.value)}
              placeholder="incident.updated"
              className="font-mono text-sm"
            />
          </div>
          <p className="text-[11px] text-muted-foreground">
            Leave a field blank to match any value. Each matching event fires
            one run.
          </p>
        </div>
      )}
    </div>
  );
}

function SourceInspector({
  draft,
  onChange,
}: {
  draft: PipelineDraft;
  onChange: (next: Partial<PipelineDraft>) => void;
}) {
  const instances = useConnectorInstances();
  const selected = (instances.data ?? []).find(
    (i) => i.id === draft.source.connection_id,
  );
  const versions = useConnectorVersions(selected?.package_name ?? "", {
    enabled: Boolean(selected),
  });
  const version = useMemo(() => {
    const list = versions.data ?? [];
    return list.find((v) => v.version === selected?.package_version) ?? list[0];
  }, [versions.data, selected?.package_version]);
  const capabilities = version?.capabilities ?? [];

  return (
    <div className="space-y-4">
      <div className="space-y-1.5">
        <Label className="text-xs">
          Connection <span className="text-destructive">*</span>
        </Label>
        <Select
          value={draft.source.connection_id}
          onValueChange={(connection_id) =>
            // Capability names are per-connector, so keeping the old one after
            // switching connections would send a capability the new connector
            // does not have.
            onChange({
              source: { ...draft.source, connection_id, capability: null },
            })
          }
        >
          <SelectTrigger>
            <SelectValue
              placeholder={
                instances.isPending ? "Loading…" : "Select a connection"
              }
            />
          </SelectTrigger>
          <SelectContent>
            {(instances.data ?? []).map((i) => (
              <SelectItem key={i.id} value={i.id}>
                {i.display_name || i.name} · {i.package_name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {(instances.data?.length ?? 0) === 0 && !instances.isPending && (
          <p className="text-[11px] text-muted-foreground">
            No connections yet — create one first.
          </p>
        )}
      </div>

      <div className="space-y-1.5">
        <Label className="text-xs">Capability</Label>
        <Select
          value={draft.source.capability ?? ""}
          onValueChange={(capability) =>
            onChange({ source: { ...draft.source, capability } })
          }
          disabled={!selected || capabilities.length === 0}
        >
          <SelectTrigger className="font-mono text-sm">
            <SelectValue
              placeholder={
                !selected
                  ? "Pick a connection first"
                  : versions.isPending
                    ? "Loading capabilities…"
                    : capabilities.length === 0
                      ? "Uses the connection default"
                      : "Select a capability"
              }
            />
          </SelectTrigger>
          <SelectContent>
            {capabilities.map((c) => (
              <SelectItem key={c.name} value={c.name}>
                <span className="font-mono">{c.name}</span>
                {c.classification ? (
                  <span className="text-muted-foreground">
                    {" "}
                    · {c.classification}
                  </span>
                ) : null}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {selected?.default_capability && !draft.source.capability && (
          <p className="text-[11px] text-muted-foreground">
            Defaults to{" "}
            <span className="font-mono">{selected.default_capability}</span>.
          </p>
        )}
      </div>

      <Separator />

      <div className="space-y-1.5">
        <Label className="text-xs">Input</Label>
        <JsonTextarea
          key={draft.source.connection_id}
          initial={
            Object.keys(draft.source.input ?? {}).length === 0
              ? ""
              : JSON.stringify(draft.source.input, null, 2)
          }
          onValid={(parsed) =>
            onChange({
              source: {
                ...draft.source,
                input: (parsed ?? {}) as Record<string, unknown>,
              },
            })
          }
          placeholder={'{\n  "prefix": "ingest/"\n}'}
        />
        <p className="text-[11px] text-muted-foreground">
          Arguments passed to the capability on every run.
        </p>
      </div>
    </div>
  );
}

function StepInspector({
  step,
  onChange,
}: {
  step: PipelineStep | undefined;
  onChange: (next: PipelineStep) => void;
}) {
  if (!step) {
    return <p className="text-sm text-muted-foreground">This step is gone.</p>;
  }
  const config = step as Record<string, unknown>;
  const set = (key: string, value: unknown) => {
    const next = { ...config };
    if (value === undefined || value === "") delete next[key];
    else next[key] = value;
    onChange(next as PipelineStep);
  };

  return (
    <div className="space-y-4">
      <div className="space-y-1.5">
        <Label className="text-xs">Step</Label>
        <Select
          value={step.type}
          // Options are per-type, so a switch starts from a clean default
          // rather than carrying a `profile` into a classify step.
          onValueChange={(type) =>
            onChange(type === "dlp" ? NEW_DLP_STEP : NEW_CLASSIFY_STEP)
          }
        >
          <SelectTrigger>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {STEP_TYPES.map((s) => (
              <SelectItem key={s.id} value={s.id}>
                {s.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {step.type === "dlp" && (
        <>
          <div className="space-y-1.5">
            <Label className="text-xs">Profile</Label>
            <Select
              value={
                typeof config.profile === "string" ? config.profile : "strict"
              }
              onValueChange={(v) => set("profile", v)}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {DLP_PROFILES.map((p) => (
                  <SelectItem key={p} value={p}>
                    {p}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p className="text-[11px] text-muted-foreground">
              A record the profile refuses is dropped before any sink sees it,
              and the drop is recorded on the run.
            </p>
          </div>
          <div className="space-y-1.5">
            <Label className="text-xs">Fields</Label>
            <JsonTextarea
              initial={
                Array.isArray(config.fields)
                  ? JSON.stringify(config.fields)
                  : ""
              }
              onValid={(parsed) => set("fields", parsed)}
              placeholder='["description", "notes"]'
              rows={2}
            />
            <p className="text-[11px] text-muted-foreground">
              Leave blank to scan every text field — the safer default, since an
              unlisted field is exactly where an unexpected SSN turns up.
            </p>
          </div>
        </>
      )}

      {step.type === "classify" && (
        <>
          <div className="space-y-1.5">
            <Label className="text-xs">Default class</Label>
            <Select
              value={
                typeof config.default === "string" ? config.default : "internal"
              }
              onValueChange={(v) => set("default", v)}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {DATA_CLASSES.map((c) => (
                  <SelectItem key={c} value={c}>
                    {c}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="cl-label" className="text-xs">
              Label field
            </Label>
            <Input
              id="cl-label"
              value={
                typeof config.label_field === "string" ? config.label_field : ""
              }
              onChange={(e) => set("label_field", e.target.value)}
              placeholder="sensitivity"
              className="font-mono text-sm"
            />
            <p className="text-[11px] text-muted-foreground">
              Record field holding a label the source already assigned.
            </p>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="cl-acl" className="text-xs">
              ACL field
            </Label>
            <Input
              id="cl-acl"
              value={
                typeof config.acl_field === "string" ? config.acl_field : ""
              }
              onChange={(e) => set("acl_field", e.target.value)}
              placeholder="kb_id"
              className="font-mono text-sm"
            />
          </div>
          <div className="space-y-1.5">
            <Label className="text-xs">ACL map</Label>
            <JsonTextarea
              initial={
                config.acl_map ? JSON.stringify(config.acl_map, null, 2) : ""
              }
              onValid={(parsed) => set("acl_map", parsed)}
              placeholder={'{\n  "KB0010": "confidential"\n}'}
              rows={3}
            />
            <p className="text-[11px] text-muted-foreground">
              Maps an ACL scope to a class. The strictest signal wins.
            </p>
          </div>
        </>
      )}
    </div>
  );
}

function SinkInspector({
  sink,
  sinkTypes,
  onChange,
}: {
  sink: PipelineSink | undefined;
  sinkTypes: SinkType[];
  onChange: (next: PipelineSink) => void;
}) {
  if (!sink) {
    return <p className="text-sm text-muted-foreground">This sink is gone.</p>;
  }
  const meta = sinkTypes.find((s) => s.id === sink.sink_type);
  const available = sinkTypes.filter((s) => s.status === "available");
  const planned = sinkTypes.filter((s) => s.status === "planned");

  return (
    <div className="space-y-4">
      <div className="space-y-1.5">
        <Label className="text-xs">
          Sink type <span className="text-destructive">*</span>
        </Label>
        <Select
          value={sink.sink_type}
          // Config is schema-specific; carrying it across a type change would
          // send fields the new sink has never heard of.
          onValueChange={(sink_type) => onChange({ sink_type, config: {} })}
        >
          <SelectTrigger>
            <SelectValue placeholder="Select a sink" />
          </SelectTrigger>
          <SelectContent>
            {available.map((s) => (
              <SelectItem key={s.id} value={s.id}>
                {s.display_name}
                <span className="text-muted-foreground"> · {s.kind}</span>
              </SelectItem>
            ))}
            {planned.map((s) => (
              <SelectItem key={s.id} value={s.id} disabled>
                {s.display_name} · planned
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {meta && (
        <>
          <p className="text-[11px] text-muted-foreground">
            {meta.description}
          </p>
          {meta.governed ? (
            <p className="text-[11px] text-success">
              Governed — the full transform runs before the write.
            </p>
          ) : (
            <p className="text-[11px] text-muted-foreground">
              Raw records. Any DLP or classify step you add still runs first.
            </p>
          )}
          <Separator />
          <SchemaForm
            schema={meta.config_schema}
            value={sink.config}
            onChange={(config) => onChange({ ...sink, config })}
            secretFields={meta.secret_fields}
          />
        </>
      )}
    </div>
  );
}
