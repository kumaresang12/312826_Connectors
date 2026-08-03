/**
 * Route: /playground — the "Control Tower".
 *
 * A single operations console that mirrors, through the UI, the things
 * an operator would otherwise do against the backend API or via MCP:
 *
 *   - Trigger a connection ad-hoc (`:execute`), on a schedule
 *     (`PUT /v1/connectors/{id}/schedule`), or through the MCP client
 *     (`POST /v1/mcp/tools:call`).
 *   - Watch what's running live (`GET /v1/runs`, auto-refreshing).
 *   - Test the MCP client directly: list a server's tools and invoke
 *     one, seeing the raw JSON-RPC result — plus the recent invocation
 *     feed (`GET /v1/mcp/invocations`).
 *
 * Everything here reuses the same typed hooks the rest of the console
 * uses; the only new surface is the live `tools/call` proxy on the
 * control plane (`useCallMcpTool`).
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  Activity,
  ArrowRight,
  CalendarClock,
  CheckCircle2,
  Clock,
  Copy,
  Database,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Radio,
  Send,
  Server,
  TowerControl,
  Trash2,
  Wand2,
  Wrench,
  XCircle,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";

import { PageHeader } from "@/components/page-header";
import { StatusBadge } from "@/components/status-badge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  useCallMcpTool,
  useConnectorInstances,
  useConnectorSchedule,
  useConnectorVersions,
  useExecuteConnectorInstance,
  useMcpInvocations,
  useMcpServers,
  useMcpTools,
  useRuns,
  useSetConnectorSchedule,
  useTriggerIngestion,
} from "@/lib/api/hooks";
import {
  API_BASE_URL,
  getActiveTenant,
  getAuthToken,
  type ApiError,
} from "@/lib/api/client";
import type { ConnectorInstance } from "@/lib/api/schemas";

export const Route = createFileRoute("/playground")({
  head: () => ({
    meta: [
      { title: "Playground · plumbr" },
      {
        name: "description",
        content:
          "Control tower: trigger connections once / on a schedule / via MCP, watch live runs, and test the MCP client.",
      },
    ],
  }),
  component: PlaygroundPage,
});

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Parse a textarea into a JSON object, returning a friendly error. */
function parseJsonObject(text: string): {
  value?: Record<string, unknown>;
  error?: string;
} {
  const trimmed = text.trim();
  if (!trimmed) return { value: {} };
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch (e) {
    return { error: e instanceof Error ? e.message : "invalid JSON" };
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return { error: "expected a JSON object (e.g. {\"query\": \"…\"})" };
  }
  return { value: parsed as Record<string, unknown> };
}

function fmtTime(iso?: string | null): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

// ---------------------------------------------------------------------------
// JSON-Schema → sample skeleton.
//
// Capability input schemas aren't exposed on the package API, but the MCP
// tool list carries a real JSON Schema (`input_schema`) per tool. We walk
// its `properties` and emit a best-effort placeholder per field so the
// operator gets a ready-to-edit payload instead of a bare `{}`. Preference
// order per property: `default` → `example` → first `enum` value → a
// type-based stub.
// ---------------------------------------------------------------------------

function sampleForProp(prop: unknown): unknown {
  if (!prop || typeof prop !== "object") return "";
  const p = prop as Record<string, unknown>;
  if ("default" in p) return p.default;
  if ("example" in p) return p.example;
  if (Array.isArray(p.enum) && p.enum.length > 0) return p.enum[0];
  switch (p.type) {
    case "integer":
    case "number":
      return typeof p.minimum === "number" ? p.minimum : 0;
    case "boolean":
      return false;
    case "array":
      return [];
    case "object":
      return skeletonFromJsonSchema(p);
    case "string":
    default:
      if (p.format === "date-time") return new Date().toISOString();
      if (p.format === "date") return new Date().toISOString().slice(0, 10);
      return "";
  }
}

/** Build a `{ prop: placeholder }` object from a JSON Schema's properties. */
function skeletonFromJsonSchema(
  schema: Record<string, unknown> | undefined | null,
): Record<string, unknown> {
  if (!schema || typeof schema !== "object") return {};
  const props = schema.properties;
  if (!props || typeof props !== "object") return {};
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(props as Record<string, unknown>)) {
    out[key] = sampleForProp(value);
  }
  return out;
}

function prettyJson(value: unknown): string {
  return JSON.stringify(value, null, 2);
}

/** True when the schema declares at least one input property. */
function schemaHasProps(schema: Record<string, unknown> | undefined): boolean {
  const props = schema?.properties;
  return !!props && typeof props === "object" && Object.keys(props).length > 0;
}

function errText(err: ApiError | null | undefined): string {
  if (!err) return "";
  return err.detail || err.title || err.message || "request failed";
}

function Pre({ value }: { value: unknown }) {
  return (
    <pre className="max-h-96 overflow-auto rounded-md bg-muted/60 p-3 text-xs leading-relaxed">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

// ---------------------------------------------------------------------------
// Page shell
// ---------------------------------------------------------------------------

function PlaygroundPage() {
  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Control Tower"
        title="Playground"
        description="Drive every operation from one place — trigger a connection once, on a schedule, or through the MCP client; watch runs live; and test tools end-to-end. Everything here maps 1:1 to the backend API and MCP."
      />
      <Tabs defaultValue="trigger" className="space-y-6">
        <TabsList>
          <TabsTrigger value="trigger" className="gap-1.5">
            <Play className="h-3.5 w-3.5" /> Trigger
          </TabsTrigger>
          <TabsTrigger value="live" className="gap-1.5">
            <Radio className="h-3.5 w-3.5" /> Live runs
          </TabsTrigger>
          <TabsTrigger value="mcp" className="gap-1.5">
            <Wrench className="h-3.5 w-3.5" /> MCP client
          </TabsTrigger>
          <TabsTrigger value="api" className="gap-1.5">
            <Send className="h-3.5 w-3.5" /> API
          </TabsTrigger>
        </TabsList>

        <TabsContent value="trigger">
          <TriggerTab />
        </TabsContent>
        <TabsContent value="live">
          <LiveRunsTab />
        </TabsContent>
        <TabsContent value="mcp">
          <McpClientTab />
        </TabsContent>
        <TabsContent value="api">
          <ApiClientTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tab 1 — Trigger (once | schedule | via MCP)
// ---------------------------------------------------------------------------

type TriggerMode = "once" | "schedule" | "mcp" | "ingest";
type IngestRunMode = "backfill" | "delta" | "auto";

function TriggerTab() {
  const instances = useConnectorInstances();
  const servers = useMcpServers();

  const [instanceId, setInstanceId] = useState<string>("");
  const [capability, setCapability] = useState<string>("");
  const [inputText, setInputText] = useState<string>("{}");
  const [mode, setMode] = useState<TriggerMode>("once");

  // Schedule inputs.
  const [scheduleKind, setScheduleKind] = useState<"interval" | "cron">(
    "interval",
  );
  const [intervalSeconds, setIntervalSeconds] = useState<string>("3600");
  const [cron, setCron] = useState<string>("0 * * * *");

  // Ingestion inputs.
  const [corpus, setCorpus] = useState<string>("");
  const [ingestRunMode, setIngestRunMode] = useState<IngestRunMode>("auto");

  // MCP inputs.
  const [serverName, setServerName] = useState<string>("");
  // Tracks which (connection:capability) pair we last auto-filled, so a
  // schema arriving late (or a re-render) never clobbers manual edits.
  const [lastFilledCap, setLastFilledCap] = useState<string>("");

  const selected: ConnectorInstance | undefined = useMemo(
    () => instances.data?.find((i) => i.id === instanceId),
    [instances.data, instanceId],
  );

  // When the operator picks a connection, seed the capability with its
  // default so the common case is one click. Reset the input + auto-fill
  // marker so the new connection's capability schema repopulates it.
  useEffect(() => {
    if (selected) {
      setCapability(selected.default_capability ?? "");
      setInputText("{}");
      setLastFilledCap("");
    }
  }, [selected]);

  // Default the MCP server to the first reachable one.
  useEffect(() => {
    if (!serverName && servers.data && servers.data.length > 0) {
      const reachable = servers.data.find((s) => s.base_url) ?? servers.data[0];
      setServerName(reachable.name);
    }
  }, [servers.data, serverName]);

  const execute = useExecuteConnectorInstance(instanceId || "_");
  const setSchedule = useSetConnectorSchedule(instanceId || "_");
  const schedule = useConnectorSchedule(instanceId || undefined);
  const callTool = useCallMcpTool();
  const triggerIngestion = useTriggerIngestion();

  // Capabilities for the selected connection come from its package's
  // manifest (projected onto the versions endpoint). We match the
  // instance's pinned version, falling back to the latest known version.
  const versions = useConnectorVersions(selected?.package_name ?? "", {
    enabled: !!selected,
  });
  const matchedVersion = useMemo(() => {
    const list = versions.data ?? [];
    if (list.length === 0) return undefined;
    return list.find((v) => v.version === selected?.package_version) ?? list[0];
  }, [versions.data, selected?.package_version]);
  const capabilities = matchedVersion?.capabilities ?? [];
  const corpora = matchedVersion?.corpora ?? [];
  const selectedCapability = capabilities.find((c) => c.name === capability);

  // Default / reconcile the selected corpus to the connector's first corpus.
  // Declared after `corpora` so the dependency isn't referenced in its TDZ.
  useEffect(() => {
    if (corpora.length === 0) {
      if (corpus) setCorpus("");
    } else if (!corpora.some((c) => c.corpus === corpus)) {
      setCorpus(corpora[0].corpus);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [corpora]);
  // The capability's JSON Schema comes from the matching MCP tool
  // (`{package}__{capability}`) — the only place it's exposed today.
  const tools = useMcpTools(serverName || undefined);

  const parsed = parseJsonObject(inputText);
  const jsonError = parsed.error;
  const toolName = selected ? `${selected.package_name}__${capability}` : "";
  const matchedTool = tools.data?.find((t) => t.name === toolName);
  const inputSchema = matchedTool?.input_schema as
    | Record<string, unknown>
    | undefined;
  const hasSchema = schemaHasProps(inputSchema);

  function prefillInput() {
    if (!hasSchema) return;
    const skel = skeletonFromJsonSchema(inputSchema);
    // The connection routing key is injected automatically in MCP mode.
    delete skel.connection;
    setInputText(prettyJson(skel));
  }

  // Auto-populate the input the first time a (connection, capability)
  // pair resolves to a schema-bearing tool. Guarded by `lastFilledCap`
  // so manual edits survive re-renders / late schema loads.
  useEffect(() => {
    if (!selected || !capability || !hasSchema) return;
    const key = `${instanceId}:${capability}`;
    if (lastFilledCap === key) return;
    const skel = skeletonFromJsonSchema(inputSchema);
    delete skel.connection;
    setInputText(prettyJson(skel));
    setLastFilledCap(key);
  }, [selected, capability, instanceId, inputSchema, hasSchema, lastFilledCap]);

  const canRun = !!selected && !!capability && !jsonError;

  function runOnce() {
    if (!canRun) return;
    execute.mutate(
      { capability, input: parsed.value },
      {
        onSuccess: (res) =>
          toast.success("Run dispatched", {
            description: `${capability} · ${res.run_id}`,
          }),
        onError: (err) =>
          toast.error("Execute failed", { description: errText(err) }),
      },
    );
  }

  function saveSchedule() {
    if (!selected) return;
    const body =
      scheduleKind === "interval"
        ? { enabled: true, interval_seconds: Number(intervalSeconds) || 0 }
        : { enabled: true, cron: cron.trim() };
    setSchedule.mutate(body, {
      onSuccess: () =>
        toast.success("Schedule saved", {
          description:
            scheduleKind === "interval"
              ? `every ${intervalSeconds}s`
              : `cron: ${cron}`,
        }),
      onError: (err) =>
        toast.error("Could not save schedule", { description: errText(err) }),
    });
  }

  function runViaMcp() {
    if (!selected || !serverName || !capability || jsonError) return;
    callTool.mutate(
      {
        server: serverName,
        name: toolName,
        // The connection routing key travels inside the tool arguments;
        // northbound-mcp strips it before dispatch.
        arguments: { connection: selected.name, ...parsed.value },
      },
      {
        onSuccess: (res) =>
          res.ok
            ? toast.success("MCP tool call ok", { description: toolName })
            : toast.error("MCP tool returned an error", { description: toolName }),
        onError: (err) =>
          toast.error("MCP call failed", { description: errText(err) }),
      },
    );
  }

  function runIngest() {
    if (!selected || !corpus) return;
    triggerIngestion.mutate(
      {
        connector: selected.package_name,
        corpus,
        mode: ingestRunMode,
        connector_version: selected.package_version,
      },
      {
        onSuccess: (res) =>
          toast.success("Ingestion triggered", {
            description: `${corpus} · ${res.mode} · ${res.run_id}`,
          }),
        onError: (err) =>
          toast.error("Trigger failed", { description: errText(err) }),
      },
    );
  }

  const scheduleUnavailable =
    schedule.error?.status === 404 ||
    schedule.error?.code === "upstream_not_configured" ||
    schedule.error?.code === "upstream_unavailable";

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      {/* ---- Left: the launcher ---- */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Play className="h-4 w-4 text-brand" /> Launch
          </CardTitle>
          <CardDescription>
            Pick a connection and a capability, then choose how to run it.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="space-y-1.5">
            <Label>Connection</Label>
            <Select value={instanceId} onValueChange={setInstanceId}>
              <SelectTrigger>
                <SelectValue
                  placeholder={
                    instances.isLoading ? "Loading…" : "Select a connection"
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
            {selected && (
              <p className="text-xs text-muted-foreground">
                <span className="font-mono">{selected.name}</span> ·{" "}
                {selected.package_name}@{selected.package_version} ·{" "}
                <StatusBadge status={selected.state} />
              </p>
            )}
          </div>

          <div className={mode === "ingest" ? "hidden" : "space-y-1.5"}>
            <Label htmlFor="pg-cap">Capability</Label>
            {capabilities.length > 0 ? (
              <>
                <Select
                  value={capability}
                  onValueChange={setCapability}
                  disabled={!selected}
                >
                  <SelectTrigger id="pg-cap" className="font-mono text-sm">
                    <SelectValue
                      placeholder={
                        versions.isLoading
                          ? "Loading capabilities…"
                          : "Select a capability"
                      }
                    />
                  </SelectTrigger>
                  <SelectContent>
                    {capabilities.map((c) => (
                      <SelectItem key={c.name} value={c.name}>
                        <span className="font-mono">{c.name}</span>
                        {c.display_name ? (
                          <span className="text-muted-foreground">
                            {" "}
                            · {c.display_name}
                          </span>
                        ) : null}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                {selectedCapability?.description && (
                  <p className="text-xs text-muted-foreground">
                    {selectedCapability.description}
                  </p>
                )}
              </>
            ) : (
              // Fallback when the package manifest doesn't project
              // capabilities (older server or none published): free text.
              <Input
                id="pg-cap"
                value={capability}
                onChange={(e) => setCapability(e.target.value)}
                placeholder="e.g. list_incidents"
                className="font-mono text-sm"
                disabled={!selected}
              />
            )}
          </div>

          <div className={mode === "ingest" ? "hidden" : "space-y-1.5"}>
            <div className="flex items-center justify-between">
              <Label htmlFor="pg-input">Input (JSON)</Label>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                onClick={prefillInput}
                disabled={!hasSchema}
                title={
                  hasSchema
                    ? "Fill from the capability schema"
                    : "No schema published for this capability"
                }
              >
                <Wand2 className="h-3.5 w-3.5" />
                Prefill
              </Button>
            </div>
            <Textarea
              id="pg-input"
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              rows={6}
              spellCheck={false}
              className="font-mono text-xs"
            />
            {jsonError ? (
              <p className="text-xs text-destructive">JSON error: {jsonError}</p>
            ) : hasSchema ? (
              <p className="text-xs text-muted-foreground">
                Auto-filled from the{" "}
                <span className="font-mono">{capability}</span> schema — edit
                as needed.
              </p>
            ) : (
              <p className="text-xs text-muted-foreground">
                Passed to the connector as the run input. No schema published
                for this capability — edit freely.
              </p>
            )}
          </div>

          <div className="space-y-1.5">
            <Label>Mode</Label>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {(
                [
                  { id: "once", label: "Run once", icon: Play },
                  { id: "schedule", label: "Schedule", icon: CalendarClock },
                  { id: "mcp", label: "Via MCP", icon: Wrench },
                  { id: "ingest", label: "Ingest", icon: Database },
                ] as { id: TriggerMode; label: string; icon: typeof Play }[]
              ).map((m) => (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => setMode(m.id)}
                  className={
                    "flex items-center justify-center gap-1.5 rounded-md border px-2 py-2 text-xs font-medium transition-colors " +
                    (mode === m.id
                      ? "border-brand bg-brand/10 text-brand"
                      : "border-border text-muted-foreground hover:text-foreground")
                  }
                >
                  <m.icon className="h-3.5 w-3.5" />
                  {m.label}
                </button>
              ))}
            </div>
          </div>

          {/* Mode-specific controls */}
          {mode === "schedule" && (
            <div className="space-y-3 rounded-md border border-border p-3">
              <div className="flex gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant={scheduleKind === "interval" ? "default" : "outline"}
                  onClick={() => setScheduleKind("interval")}
                >
                  Interval
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant={scheduleKind === "cron" ? "default" : "outline"}
                  onClick={() => setScheduleKind("cron")}
                >
                  Cron
                </Button>
              </div>
              {scheduleKind === "interval" ? (
                <div className="space-y-1.5">
                  <Label htmlFor="pg-int">Every N seconds</Label>
                  <Input
                    id="pg-int"
                    type="number"
                    min={1}
                    value={intervalSeconds}
                    onChange={(e) => setIntervalSeconds(e.target.value)}
                    className="font-mono text-sm"
                  />
                </div>
              ) : (
                <div className="space-y-1.5">
                  <Label htmlFor="pg-cron">Cron expression</Label>
                  <Input
                    id="pg-cron"
                    value={cron}
                    onChange={(e) => setCron(e.target.value)}
                    className="font-mono text-sm"
                    placeholder="0 * * * *"
                  />
                </div>
              )}
              {schedule.data?.next_run_at && (
                <p className="text-xs text-muted-foreground">
                  Current next run: {fmtTime(schedule.data.next_run_at)}
                </p>
              )}
            </div>
          )}

          {mode === "mcp" && (
            <div className="space-y-3 rounded-md border border-border p-3">
              <div className="space-y-1.5">
                <Label>MCP server</Label>
                <Select value={serverName} onValueChange={setServerName}>
                  <SelectTrigger>
                    <SelectValue placeholder="Select a server" />
                  </SelectTrigger>
                  <SelectContent>
                    {(servers.data ?? []).map((s) => (
                      <SelectItem key={s.id} value={s.name}>
                        {s.display_name || s.name}
                        {s.base_url ? "" : " (snapshot only)"}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <p className="text-xs text-muted-foreground">
                Tool:{" "}
                <span className="font-mono text-foreground">
                  {toolName || "—"}
                </span>
              </p>
            </div>
          )}

          {mode === "ingest" && (
            <div className="space-y-3 rounded-md border border-border p-3">
              {corpora.length > 0 ? (
                <>
                  <div className="space-y-1.5">
                    <Label>Corpus</Label>
                    <Select
                      value={corpus}
                      onValueChange={setCorpus}
                      disabled={!selected}
                    >
                      <SelectTrigger className="font-mono text-sm">
                        <SelectValue placeholder="Select a corpus" />
                      </SelectTrigger>
                      <SelectContent>
                        {corpora.map((c) => (
                          <SelectItem key={c.corpus} value={c.corpus}>
                            {c.corpus}
                            <span className="text-muted-foreground">
                              {" "}
                              · {c.capability}
                            </span>
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-1.5">
                    <Label>Ingestion mode</Label>
                    <div className="grid grid-cols-3 gap-2">
                      {(
                        [
                          { id: "auto", label: "Auto" },
                          { id: "backfill", label: "Backfill" },
                          { id: "delta", label: "Delta" },
                        ] as { id: IngestRunMode; label: string }[]
                      ).map((m) => (
                        <button
                          key={m.id}
                          type="button"
                          onClick={() => setIngestRunMode(m.id)}
                          className={
                            "rounded-md border px-2 py-1.5 text-xs font-medium transition-colors " +
                            (ingestRunMode === m.id
                              ? "border-brand bg-brand/10 text-brand"
                              : "border-border text-muted-foreground hover:text-foreground")
                          }
                        >
                          {m.label}
                        </button>
                      ))}
                    </div>
                    <p className="text-xs text-muted-foreground">
                      {ingestRunMode === "auto"
                        ? "Full backfill on first run, then incremental deltas."
                        : ingestRunMode === "backfill"
                          ? "Re-ingest the whole corpus from the beginning."
                          : "Resume from the last succeeded run's cursor."}
                    </p>
                  </div>
                </>
              ) : (
                <p className="text-xs text-muted-foreground">
                  This connector declares no ingestion corpora — nothing to
                  backfill. Ingestion applies to sources like S3 or ServiceNow
                  knowledge, not action-only connectors (e.g. GitHub).
                </p>
              )}
            </div>
          )}

          <div className="pt-1">
            {mode === "once" && (
              <Button onClick={runOnce} disabled={!canRun || execute.isPending}>
                {execute.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Play className="h-4 w-4" />
                )}
                Run once
              </Button>
            )}
            {mode === "schedule" && (
              <Button
                onClick={saveSchedule}
                disabled={!selected || setSchedule.isPending}
              >
                {setSchedule.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <CalendarClock className="h-4 w-4" />
                )}
                Save schedule
              </Button>
            )}
            {mode === "mcp" && (
              <Button
                onClick={runViaMcp}
                disabled={
                  !selected || !serverName || !capability || !!jsonError || callTool.isPending
                }
              >
                {callTool.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Wrench className="h-4 w-4" />
                )}
                Call via MCP
              </Button>
            )}
            {mode === "ingest" && (
              <Button
                onClick={runIngest}
                disabled={!selected || !corpus || triggerIngestion.isPending}
              >
                {triggerIngestion.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Database className="h-4 w-4" />
                )}
                Trigger ingestion
              </Button>
            )}
          </div>
        </CardContent>
      </Card>

      {/* ---- Right: the result ---- */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Result</CardTitle>
          <CardDescription>
            The outcome of your last action shows up here.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {/* Run once result */}
          {mode === "once" && (
            <>
              {execute.error && (
                <Alert variant="destructive">
                  <XCircle className="h-4 w-4" />
                  <AlertTitle>Execute failed</AlertTitle>
                  <AlertDescription>{errText(execute.error)}</AlertDescription>
                </Alert>
              )}
              {execute.data && (
                <div className="space-y-2">
                  <div className="flex items-center gap-2">
                    <StatusBadge status={execute.data.status} />
                    <span className="text-sm text-muted-foreground">
                      {execute.data.capability ?? capability}
                    </span>
                  </div>
                  <Link
                    to="/runs/$runId"
                    params={{ runId: execute.data.run_id }}
                    className="inline-flex items-center gap-1 font-mono text-xs text-brand hover:underline"
                  >
                    {execute.data.run_id}
                    <ArrowRight className="h-3 w-3" />
                  </Link>
                </div>
              )}
              {!execute.data && !execute.error && (
                <EmptyResult label="No run dispatched yet." />
              )}
            </>
          )}

          {/* Schedule result */}
          {mode === "schedule" && (
            <>
              {scheduleUnavailable && (
                <Alert>
                  <CalendarClock className="h-4 w-4" />
                  <AlertTitle>Scheduler backend not mounted</AlertTitle>
                  <AlertDescription>
                    The schedule API isn't available in this deployment yet.
                    You can still run once or via MCP; the ingestion worker
                    also reconciles active connections on its own loop.
                  </AlertDescription>
                </Alert>
              )}
              {setSchedule.error && !scheduleUnavailable && (
                <Alert variant="destructive">
                  <XCircle className="h-4 w-4" />
                  <AlertTitle>Save failed</AlertTitle>
                  <AlertDescription>
                    {errText(setSchedule.error)}
                  </AlertDescription>
                </Alert>
              )}
              {setSchedule.data && (
                <div className="space-y-2 text-sm">
                  <div className="flex items-center gap-2">
                    <CheckCircle2 className="h-4 w-4 text-success" />
                    <span>Schedule {setSchedule.data.enabled ? "enabled" : "disabled"}</span>
                  </div>
                  <Pre value={setSchedule.data} />
                </div>
              )}
              {!setSchedule.data && !setSchedule.error && !scheduleUnavailable && (
                <EmptyResult label="No schedule saved yet." />
              )}
            </>
          )}

          {/* MCP result */}
          {mode === "mcp" && (
            <>
              {callTool.error && (
                <Alert variant="destructive">
                  <XCircle className="h-4 w-4" />
                  <AlertTitle>MCP call failed</AlertTitle>
                  <AlertDescription>{errText(callTool.error)}</AlertDescription>
                </Alert>
              )}
              {callTool.data && (
                <div className="space-y-2">
                  <div className="flex items-center gap-2">
                    {callTool.data.ok ? (
                      <Badge className="bg-success/15 text-success ring-1 ring-inset ring-success/20">
                        ok
                      </Badge>
                    ) : (
                      <Badge className="bg-destructive/15 text-destructive ring-1 ring-inset ring-destructive/25">
                        error
                      </Badge>
                    )}
                    <span className="font-mono text-xs text-muted-foreground">
                      {toolName}
                    </span>
                  </div>
                  <Pre value={callTool.data.error ?? callTool.data.result ?? {}} />
                </div>
              )}
              {!callTool.data && !callTool.error && (
                <EmptyResult label="No tool called yet." />
              )}
            </>
          )}

          {/* Ingestion result */}
          {mode === "ingest" && (
            <>
              {triggerIngestion.error && (
                <Alert variant="destructive">
                  <XCircle className="h-4 w-4" />
                  <AlertTitle>Trigger failed</AlertTitle>
                  <AlertDescription>
                    {errText(triggerIngestion.error)}
                  </AlertDescription>
                </Alert>
              )}
              {triggerIngestion.data && (
                <div className="space-y-2">
                  <div className="flex items-center gap-2">
                    <Badge className="bg-brand/15 text-brand ring-1 ring-inset ring-brand/25">
                      queued
                    </Badge>
                    <span className="text-sm text-muted-foreground">
                      {triggerIngestion.data.corpus} ·{" "}
                      {triggerIngestion.data.mode}
                    </span>
                  </div>
                  <Link
                    to="/runs/$runId"
                    params={{ runId: triggerIngestion.data.run_id }}
                    className="inline-flex items-center gap-1 font-mono text-xs text-brand hover:underline"
                  >
                    {triggerIngestion.data.run_id}
                    <ArrowRight className="h-3 w-3" />
                  </Link>
                  <p className="text-xs text-muted-foreground">
                    Started on the Temporal ingestion lane — watch it complete
                    in the{" "}
                    <span className="font-medium">Live runs → Ingestion</span>{" "}
                    view. Workflow:{" "}
                    <span className="font-mono">
                      {triggerIngestion.data.workflow_id}
                    </span>
                  </p>
                </div>
              )}
              {!triggerIngestion.data && !triggerIngestion.error && (
                <EmptyResult label="No ingestion triggered yet." />
              )}
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function EmptyResult({ label }: { label: string }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 rounded-md border border-dashed border-border py-10 text-center">
      <Activity className="h-6 w-6 text-muted-foreground" />
      <p className="text-sm text-muted-foreground">{label}</p>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tab 2 — Live runs
// ---------------------------------------------------------------------------

const RUN_STATUSES = ["all", "running", "pending", "succeeded", "failed", "cancelled"] as const;
type RunView = "all" | "ingestion";

const isIngestRun = (cap: string) => cap.startsWith("ingest:");
const corpusOf = (cap: string) =>
  isIngestRun(cap) ? cap.slice("ingest:".length) : cap;

function LiveRunsTab() {
  const [view, setView] = useState<RunView>("all");
  const [status, setStatus] = useState<(typeof RUN_STATUSES)[number]>("all");
  // Ingestion runs are auto-scheduled every ~15 min per corpus, so pull a
  // deeper page in that view to reliably capture the latest per corpus.
  const runs = useRuns(
    {
      limit: view === "ingestion" ? 60 : 25,
      status: status === "all" ? undefined : status,
    },
    { refetchInterval: 4000 },
  );

  const allItems = runs.data?.items ?? [];
  const items =
    view === "ingestion" ? allItems.filter((r) => isIngestRun(r.capability)) : allItems;
  const liveCount = items.filter(
    (r) => r.status === "running" || r.status === "pending",
  ).length;

  // Per-corpus roll-up (latest run wins — the list is newest-first).
  const corpora = useMemo(() => {
    if (view !== "ingestion") return [];
    const latest = new Map<string, (typeof items)[number]>();
    for (const r of items) {
      const c = corpusOf(r.capability);
      if (!latest.has(c)) latest.set(c, r);
    }
    return [...latest.entries()].map(([corpus, run]) => ({ corpus, run }));
  }, [items, view]);

  return (
    <Card>
      <CardHeader className="flex flex-row items-start justify-between gap-4">
        <div>
          <CardTitle className="flex items-center gap-2 text-base">
            <Radio
              className={
                "h-4 w-4 " + (liveCount > 0 ? "text-brand animate-pulse" : "text-muted-foreground")
              }
            />
            {view === "ingestion" ? "Ingestion runs" : "Live runs"}
          </CardTitle>
          <CardDescription>
            {view === "ingestion"
              ? "Enterprise Memory ingestion — auto-scheduled per corpus by the Temporal worker."
              : "Auto-refreshing every 4s"}{" "}
            · {liveCount} in flight
          </CardDescription>
        </div>
        <div className="flex items-center gap-2">
          <Select value={view} onValueChange={(v) => setView(v as RunView)}>
            <SelectTrigger className="w-36">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All runs</SelectItem>
              <SelectItem value="ingestion">Ingestion</SelectItem>
            </SelectContent>
          </Select>
          <Select
            value={status}
            onValueChange={(v) => setStatus(v as (typeof RUN_STATUSES)[number])}
          >
            <SelectTrigger className="w-36">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {RUN_STATUSES.map((s) => (
                <SelectItem key={s} value={s} className="capitalize">
                  {s}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            variant="outline"
            size="icon"
            onClick={() => runs.refetch()}
            title="Refresh"
          >
            <RefreshCw className={"h-4 w-4 " + (runs.isFetching ? "animate-spin" : "")} />
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {runs.error && (
          <Alert variant="destructive">
            <XCircle className="h-4 w-4" />
            <AlertTitle>Couldn't load runs</AlertTitle>
            <AlertDescription>{errText(runs.error)}</AlertDescription>
          </Alert>
        )}

        {/* Per-corpus roll-up cards (ingestion view only). */}
        {view === "ingestion" && corpora.length > 0 && (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {corpora.map(({ corpus, run }) => (
              <div
                key={corpus}
                className="rounded-lg border border-border bg-muted/30 p-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-1.5 font-mono text-sm font-medium">
                    <Database className="h-3.5 w-3.5 text-brand" />
                    {corpus}
                  </span>
                  <StatusBadge status={run.status} />
                </div>
                <p className="mt-1.5 text-xs text-muted-foreground">
                  {run.instance_id}
                </p>
                <p className="text-xs text-muted-foreground">
                  Last run {fmtTime(run.finished_at ?? run.started_at)}
                </p>
              </div>
            ))}
          </div>
        )}

        {items.length === 0 ? (
          <EmptyResult
            label={
              view === "ingestion"
                ? "No ingestion runs yet — the worker schedules them per corpus."
                : "No runs match this filter."
            }
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs uppercase tracking-wide text-muted-foreground">
                  <th className="py-2 pr-4 font-medium">Run</th>
                  <th className="py-2 pr-4 font-medium">
                    {view === "ingestion" ? "Corpus" : "Capability"}
                  </th>
                  {view === "ingestion" && (
                    <th className="py-2 pr-4 font-medium">Connection</th>
                  )}
                  <th className="py-2 pr-4 font-medium">Status</th>
                  <th className="py-2 pr-4 font-medium">Started</th>
                  <th className="py-2 pr-4 font-medium">Finished</th>
                </tr>
              </thead>
              <tbody>
                {items.map((r) => (
                  <tr key={r.id} className="group border-b border-border/60">
                    <td className="py-2 pr-4">
                      <Link
                        to="/runs/$runId"
                        params={{ runId: r.id }}
                        className="font-mono text-xs text-brand group-hover:underline"
                      >
                        {r.id.slice(0, 8)}
                      </Link>
                    </td>
                    <td className="py-2 pr-4 font-mono text-xs">
                      {view === "ingestion" ? corpusOf(r.capability) : r.capability}
                    </td>
                    {view === "ingestion" && (
                      <td className="py-2 pr-4 font-mono text-xs text-muted-foreground">
                        {r.instance_id}
                      </td>
                    )}
                    <td className="py-2 pr-4">
                      <StatusBadge status={r.status} />
                    </td>
                    <td className="py-2 pr-4 text-xs text-muted-foreground">
                      {fmtTime(r.started_at)}
                    </td>
                    <td className="py-2 pr-4 text-xs text-muted-foreground">
                      {fmtTime(r.finished_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Tab 3 — MCP client
// ---------------------------------------------------------------------------

function McpClientTab() {
  const servers = useMcpServers();
  const instances = useConnectorInstances();
  const [serverName, setServerName] = useState<string>("");
  const [toolName, setToolName] = useState<string>("");
  const [argsText, setArgsText] = useState<string>("{}");

  useEffect(() => {
    if (!serverName && servers.data && servers.data.length > 0) {
      setServerName((servers.data.find((s) => s.base_url) ?? servers.data[0]).name);
    }
  }, [servers.data, serverName]);

  const tools = useMcpTools(serverName || undefined);
  const invocations = useMcpInvocations({ limit: 15 });
  const callTool = useCallMcpTool();

  const [lastFilledTool, setLastFilledTool] = useState<string>("");
  const selectedTool = tools.data?.find((t) => t.name === toolName);
  const toolSchema = selectedTool?.input_schema as
    | Record<string, unknown>
    | undefined;
  const hasSchema = schemaHasProps(toolSchema);

  // `connection` is a routing key the dispatcher needs to pick the target
  // instance, but the tool's JSON Schema never declares it. Derive the
  // connector from the tool name (`github__list_issues` → `github`) and
  // inject a real connection handle from the tenant's connections so the
  // call works out of the box (and is editable when several are exposed).
  const toolConnector = toolName.includes("__") ? toolName.split("__")[0] : "";
  const matchingConns = useMemo(
    () => (instances.data ?? []).filter((i) => i.package_name === toolConnector),
    [instances.data, toolConnector],
  );
  const canPrefill = hasSchema || matchingConns.length > 0;

  function buildArgs(): Record<string, unknown> {
    const skel = hasSchema ? skeletonFromJsonSchema(toolSchema) : {};
    delete skel.connection;
    if (matchingConns.length > 0) {
      return { connection: matchingConns[0].name, ...skel };
    }
    return skel;
  }

  const parsed = parseJsonObject(argsText);
  const jsonError = parsed.error;

  // Reset the tool + args when the operator switches servers.
  useEffect(() => {
    setToolName("");
    setArgsText("{}");
    setLastFilledTool("");
  }, [serverName]);

  // Auto-populate arguments from the selected tool's JSON Schema (plus the
  // injected `connection`) the first time it resolves; manual edits then
  // stick (guarded by name).
  useEffect(() => {
    if (!selectedTool || !canPrefill) return;
    if (lastFilledTool === selectedTool.name) return;
    setArgsText(prettyJson(buildArgs()));
    setLastFilledTool(selectedTool.name);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedTool, toolSchema, canPrefill, lastFilledTool, matchingConns]);

  function prefillArgs() {
    if (!canPrefill) return;
    setArgsText(prettyJson(buildArgs()));
  }

  function call() {
    if (!serverName || !toolName || jsonError) return;
    callTool.mutate(
      { server: serverName, name: toolName, arguments: parsed.value },
      {
        onError: (err) =>
          toast.error("MCP call failed", { description: errText(err) }),
      },
    );
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Server className="h-4 w-4 text-brand" /> Invoke a tool
          </CardTitle>
          <CardDescription>
            Live JSON-RPC <code className="font-mono">tools/call</code> through
            the control plane.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="space-y-1.5">
            <Label>Server</Label>
            <Select value={serverName} onValueChange={setServerName}>
              <SelectTrigger>
                <SelectValue
                  placeholder={servers.isLoading ? "Loading…" : "Select a server"}
                />
              </SelectTrigger>
              <SelectContent>
                {(servers.data ?? []).map((s) => (
                  <SelectItem key={s.id} value={s.name}>
                    {s.display_name || s.name}
                    {s.base_url ? "" : " (snapshot only)"}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-1.5">
            <Label>Tool</Label>
            <Select
              value={toolName}
              onValueChange={setToolName}
              disabled={!serverName || (tools.data?.length ?? 0) === 0}
            >
              <SelectTrigger>
                <SelectValue
                  placeholder={
                    tools.isLoading
                      ? "Loading tools…"
                      : (tools.data?.length ?? 0) === 0
                        ? "No tools published"
                        : "Select a tool"
                  }
                />
              </SelectTrigger>
              <SelectContent>
                {(tools.data ?? []).map((t) => (
                  <SelectItem key={t.name} value={t.name}>
                    {t.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <Label htmlFor="mcp-args">Arguments (JSON)</Label>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                onClick={prefillArgs}
                disabled={!canPrefill}
                title={
                  canPrefill
                    ? "Fill from the tool's input schema + connection handle"
                    : "This tool publishes no input schema"
                }
              >
                <Wand2 className="h-3.5 w-3.5" />
                Prefill
              </Button>
            </div>
            <Textarea
              id="mcp-args"
              value={argsText}
              onChange={(e) => setArgsText(e.target.value)}
              rows={6}
              spellCheck={false}
              className="font-mono text-xs"
            />
            {jsonError ? (
              <p className="text-xs text-destructive">JSON error: {jsonError}</p>
            ) : canPrefill ? (
              <p className="text-xs text-muted-foreground">
                Auto-filled from <span className="font-mono">{toolName}</span>
                {matchingConns.length > 1
                  ? ` — ${matchingConns.length} connections exposed; edit "connection" to pick one.`
                  : matchingConns.length === 1
                    ? ` with the "connection" routing key prefilled.`
                    : `. Add "connection" if the tool needs it.`}
              </p>
            ) : (
              <p className="text-xs text-muted-foreground">
                Include the routing key, e.g.{" "}
                <span className="font-mono">{'{ "connection": "…" }'}</span>.
              </p>
            )}
          </div>

          <Button
            onClick={call}
            disabled={!serverName || !toolName || !!jsonError || callTool.isPending}
          >
            {callTool.isPending ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Play className="h-4 w-4" />
            )}
            Call tool
          </Button>

          {callTool.error && (
            <Alert variant="destructive">
              <XCircle className="h-4 w-4" />
              <AlertTitle>Call failed</AlertTitle>
              <AlertDescription>{errText(callTool.error)}</AlertDescription>
            </Alert>
          )}
          {callTool.data && (
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                {callTool.data.ok ? (
                  <Badge className="bg-success/15 text-success ring-1 ring-inset ring-success/20">
                    ok
                  </Badge>
                ) : (
                  <Badge className="bg-destructive/15 text-destructive ring-1 ring-inset ring-destructive/25">
                    error
                  </Badge>
                )}
                <span className="font-mono text-xs text-muted-foreground">
                  {toolName}
                </span>
              </div>
              <Pre value={callTool.data.error ?? callTool.data.result ?? {}} />
            </div>
          )}
        </CardContent>
      </Card>

      {/* Recent invocations */}
      <Card>
        <CardHeader className="flex flex-row items-start justify-between gap-4">
          <div>
            <CardTitle className="text-base">Recent invocations</CardTitle>
            <CardDescription>
              From the audit log ({"mcp.tool.invoked"}).
            </CardDescription>
          </div>
          <Button
            variant="outline"
            size="icon"
            onClick={() => invocations.refetch()}
            title="Refresh"
          >
            <RefreshCw
              className={"h-4 w-4 " + (invocations.isFetching ? "animate-spin" : "")}
            />
          </Button>
        </CardHeader>
        <CardContent>
          {(invocations.data?.length ?? 0) === 0 ? (
            <EmptyResult label="No MCP invocations recorded yet." />
          ) : (
            <ul className="space-y-2">
              {(invocations.data ?? []).map((inv) => (
                <li
                  key={inv.id}
                  className="rounded-md border border-border/60 p-2.5 text-sm"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-xs">
                      {inv.tool ?? inv.action}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {fmtTime(inv.at)}
                    </span>
                  </div>
                  <div className="mt-1 flex items-center gap-2 text-xs text-muted-foreground">
                    {inv.server && <Badge variant="outline">{inv.server}</Badge>}
                    <span className="truncate">{inv.actor}</span>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tab 4 — API client (a lightweight, Bruno-style request scratchpad)
//
// A raw HTTP console scoped to the plumbr control-plane API. Unlike the
// typed hooks (which parse/validate and throw on non-2xx), this sends a
// bare `fetch` so the operator sees the *actual* status, headers, timing
// and body — success or error — exactly as the server returned them. The
// active tenant + bearer token are injected automatically (same as the
// rest of the console); user-supplied headers win on conflict. Recent
// requests are remembered in localStorage so they survive a reload.
// ---------------------------------------------------------------------------

const HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"] as const;
type HttpMethod = (typeof HTTP_METHODS)[number];

/** One editable key/value row (headers or query params). */
type KV = { id: string; key: string; value: string; enabled: boolean };

function newRow(key = "", value = ""): KV {
  return { id: crypto.randomUUID(), key, value, enabled: true };
}

type RawResponse = {
  status: number;
  statusText: string;
  ok: boolean;
  durationMs: number;
  sizeBytes: number;
  headers: [string, string][];
  bodyText: string;
  json: unknown;
  contentType: string;
};

/** A minimal replayable snapshot of a sent request + its outcome. */
type ApiHistoryEntry = {
  id: string;
  at: string;
  method: HttpMethod;
  path: string;
  query: KV[];
  headers: KV[];
  body: string;
  status: number;
  ok: boolean;
  durationMs: number;
};

const HISTORY_KEY = "plumbr.playground.api-history.v1";
const HISTORY_LIMIT = 25;

function loadHistory(): ApiHistoryEntry[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(HISTORY_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as ApiHistoryEntry[]) : [];
  } catch {
    return [];
  }
}

function saveHistory(entries: ApiHistoryEntry[]): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(HISTORY_KEY, JSON.stringify(entries));
  } catch {
    /* quota / disabled storage — history is best-effort */
  }
}

function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function isValidJson(text: string): boolean {
  const t = text.trim();
  if (!t) return true;
  try {
    JSON.parse(t);
    return true;
  } catch {
    return false;
  }
}

function methodBadgeClass(m: HttpMethod): string {
  switch (m) {
    case "GET":
      return "bg-success/15 text-success ring-1 ring-inset ring-success/20";
    case "POST":
      return "bg-brand/15 text-brand ring-1 ring-inset ring-brand/25";
    case "DELETE":
      return "bg-destructive/15 text-destructive ring-1 ring-inset ring-destructive/25";
    default:
      return "bg-muted text-muted-foreground ring-1 ring-inset ring-border";
  }
}

function statusBadgeClass(status: number): string {
  if (status >= 200 && status < 300)
    return "bg-success/15 text-success ring-1 ring-inset ring-success/20";
  if (status >= 300 && status < 400)
    return "bg-brand/15 text-brand ring-1 ring-inset ring-brand/25";
  return "bg-destructive/15 text-destructive ring-1 ring-inset ring-destructive/25";
}

/**
 * Send a raw request against the control-plane API. Mirrors `apiFetch`'s
 * URL + auth assembly but never throws on non-2xx and never parses through
 * a schema — the caller wants the unfiltered wire response.
 */
async function sendRawRequest(req: {
  method: HttpMethod;
  path: string;
  query: KV[];
  headers: KV[];
  body: string;
}): Promise<RawResponse> {
  const origin =
    typeof window !== "undefined" ? window.location.origin : "http://localhost";
  const base = API_BASE_URL || origin;
  const rawPath = req.path.trim();
  const url = new URL(
    rawPath.startsWith("http")
      ? rawPath
      : `${base}${rawPath.startsWith("/") ? "" : "/"}${rawPath}`,
    origin,
  );
  for (const row of req.query) {
    if (!row.enabled || !row.key) continue;
    url.searchParams.append(row.key, row.value);
  }

  const headers: Record<string, string> = { Accept: "application/json" };
  const tenant = getActiveTenant();
  if (tenant) headers["X-Tenant-Id"] = tenant;
  const token = getAuthToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;
  const hasBody = req.method !== "GET" && req.body.trim() !== "";
  if (hasBody) headers["Content-Type"] = "application/json";
  // User-supplied headers override the defaults above.
  for (const row of req.headers) {
    if (!row.enabled || !row.key) continue;
    headers[row.key] = row.value;
  }

  const started =
    typeof performance !== "undefined" ? performance.now() : Date.now();
  const response = await fetch(url.toString(), {
    method: req.method,
    headers,
    body: hasBody ? req.body : undefined,
  });
  const bodyText = await response.text();
  const ended =
    typeof performance !== "undefined" ? performance.now() : Date.now();
  const contentType = response.headers.get("content-type") ?? "";
  let json: unknown;
  if (contentType.includes("json") && bodyText) {
    try {
      json = JSON.parse(bodyText);
    } catch {
      json = undefined;
    }
  }
  return {
    status: response.status,
    statusText: response.statusText,
    ok: response.ok,
    durationMs: Math.max(0, Math.round(ended - started)),
    sizeBytes: new Blob([bodyText]).size,
    headers: [...response.headers.entries()],
    bodyText,
    json,
    contentType,
  };
}

/** Curated starting points for exercising the connection APIs. */
type Preset = {
  label: string;
  method: HttpMethod;
  path: string;
  body?: string;
  query?: { key: string; value: string }[];
};

const API_PRESETS: Preset[] = [
  { label: "List connections", method: "GET", path: "/v1/connectors" },
  { label: "Get connection", method: "GET", path: "/v1/connectors/{id}" },
  { label: "Connection health", method: "GET", path: "/v1/connectors/{id}/health" },
  {
    label: "Validate connection",
    method: "POST",
    path: "/v1/connectors/{id}:validate",
    body: "{}",
  },
  {
    label: "Discover",
    method: "POST",
    path: "/v1/connectors/{id}:discover",
    body: "{}",
  },
  {
    label: "Execute capability",
    method: "POST",
    path: "/v1/connectors/{id}:execute",
    body: prettyJson({ capability: "", input: {} }),
  },
  { label: "Package versions", method: "GET", path: "/v1/packages/{name}/versions" },
  {
    label: "List runs",
    method: "GET",
    path: "/v1/runs",
    query: [{ key: "limit", value: "25" }],
  },
];

function KVEditor({
  rows,
  onChange,
  keyPlaceholder = "key",
  valuePlaceholder = "value",
}: {
  rows: KV[];
  onChange: (rows: KV[]) => void;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
}) {
  function update(id: string, patch: Partial<KV>) {
    onChange(rows.map((r) => (r.id === id ? { ...r, ...patch } : r)));
  }
  return (
    <div className="space-y-2">
      {rows.length === 0 && (
        <p className="text-xs text-muted-foreground">None yet — add a row.</p>
      )}
      {rows.map((r) => (
        <div key={r.id} className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={r.enabled}
            onChange={(e) => update(r.id, { enabled: e.target.checked })}
            className="h-3.5 w-3.5 shrink-0 accent-brand"
            title={r.enabled ? "Enabled — click to disable" : "Disabled"}
          />
          <Input
            value={r.key}
            onChange={(e) => update(r.id, { key: e.target.value })}
            placeholder={keyPlaceholder}
            className="h-8 font-mono text-xs"
            spellCheck={false}
          />
          <Input
            value={r.value}
            onChange={(e) => update(r.id, { value: e.target.value })}
            placeholder={valuePlaceholder}
            className="h-8 font-mono text-xs"
            spellCheck={false}
          />
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="h-8 w-8 shrink-0"
            onClick={() => onChange(rows.filter((row) => row.id !== r.id))}
            title="Remove row"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </Button>
        </div>
      ))}
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="h-7 gap-1.5 text-xs"
        onClick={() => onChange([...rows, newRow()])}
      >
        <Plus className="h-3.5 w-3.5" /> Add row
      </Button>
    </div>
  );
}

function ApiClientTab() {
  const instances = useConnectorInstances();

  const [method, setMethod] = useState<HttpMethod>("GET");
  const [path, setPath] = useState<string>("/v1/connectors");
  const [query, setQuery] = useState<KV[]>([]);
  const [headers, setHeaders] = useState<KV[]>([]);
  const [body, setBody] = useState<string>("");
  const [reqTab, setReqTab] = useState<string>("params");

  const [resp, setResp] = useState<RawResponse | null>(null);
  const [sending, setSending] = useState(false);
  const [sendErr, setSendErr] = useState<string | null>(null);
  const [history, setHistory] = useState<ApiHistoryEntry[]>([]);

  useEffect(() => {
    setHistory(loadHistory());
  }, []);

  const bodyAllowed = method !== "GET";
  const bodyValid = isValidJson(body);
  const canSend = path.trim().length > 0 && !sending && (!bodyAllowed || bodyValid);

  function applyPreset(p: Preset) {
    const inst = instances.data?.[0];
    let nextPath = p.path;
    if (inst) {
      nextPath = nextPath
        .replace("{id}", inst.id)
        .replace("{name}", inst.package_name);
    }
    setMethod(p.method);
    setPath(nextPath);
    setBody(p.body ?? "");
    setQuery((p.query ?? []).map((q) => newRow(q.key, q.value)));
    setReqTab(p.body ? "body" : p.query ? "params" : "params");
  }

  function loadHistoryEntry(h: ApiHistoryEntry) {
    setMethod(h.method);
    setPath(h.path);
    setQuery(h.query.map((q) => ({ ...q, id: crypto.randomUUID() })));
    setHeaders(h.headers.map((hd) => ({ ...hd, id: crypto.randomUUID() })));
    setBody(h.body);
    setReqTab(h.body ? "body" : "params");
  }

  async function send() {
    if (!canSend) return;
    setSending(true);
    setSendErr(null);
    try {
      const result = await sendRawRequest({ method, path, query, headers, body });
      setResp(result);
      const entry: ApiHistoryEntry = {
        id: crypto.randomUUID(),
        at: new Date().toISOString(),
        method,
        path,
        query,
        headers,
        body,
        status: result.status,
        ok: result.ok,
        durationMs: result.durationMs,
      };
      setHistory((prev) => {
        const next = [entry, ...prev].slice(0, HISTORY_LIMIT);
        saveHistory(next);
        return next;
      });
    } catch (e) {
      setResp(null);
      setSendErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(false);
    }
  }

  function clearHistory() {
    setHistory([]);
    saveHistory([]);
  }

  function copyBody() {
    if (!resp) return;
    navigator.clipboard
      ?.writeText(resp.bodyText)
      .then(() => toast.success("Response body copied"))
      .catch(() => toast.error("Copy failed"));
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
      {/* ---- Left: request builder ---- */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Send className="h-4 w-4 text-brand" /> Request
          </CardTitle>
          <CardDescription>
            Send a raw request to the control-plane API. The active tenant and
            bearer token are attached automatically; you see the real status,
            headers and body back.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap gap-1.5">
            {API_PRESETS.map((p) => (
              <button
                key={p.label}
                type="button"
                onClick={() => applyPreset(p)}
                className="rounded-md border border-border px-2 py-1 text-xs font-medium text-muted-foreground transition-colors hover:border-brand hover:text-brand"
                title={`${p.method} ${p.path}`}
              >
                {p.label}
              </button>
            ))}
          </div>

          <div className="flex gap-2">
            <Select
              value={method}
              onValueChange={(v) => setMethod(v as HttpMethod)}
            >
              <SelectTrigger className="w-28 font-mono text-xs font-semibold">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {HTTP_METHODS.map((m) => (
                  <SelectItem key={m} value={m} className="font-mono">
                    {m}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Input
              value={path}
              onChange={(e) => setPath(e.target.value)}
              placeholder="/v1/connectors"
              className="font-mono text-sm"
              spellCheck={false}
              onKeyDown={(e) => {
                if (e.key === "Enter") send();
              }}
            />
            <Button onClick={send} disabled={!canSend}>
              {sending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Send className="h-4 w-4" />
              )}
              Send
            </Button>
          </div>

          <Tabs value={reqTab} onValueChange={setReqTab} className="space-y-3">
            <TabsList>
              <TabsTrigger value="params" className="text-xs">
                Params
                {query.filter((q) => q.enabled && q.key).length > 0
                  ? ` (${query.filter((q) => q.enabled && q.key).length})`
                  : ""}
              </TabsTrigger>
              <TabsTrigger value="headers" className="text-xs">
                Headers
                {headers.filter((h) => h.enabled && h.key).length > 0
                  ? ` (${headers.filter((h) => h.enabled && h.key).length})`
                  : ""}
              </TabsTrigger>
              <TabsTrigger value="body" className="text-xs">
                Body
              </TabsTrigger>
            </TabsList>

            <TabsContent value="params">
              <KVEditor
                rows={query}
                onChange={setQuery}
                keyPlaceholder="param"
                valuePlaceholder="value"
              />
            </TabsContent>

            <TabsContent value="headers">
              <p className="mb-2 text-xs text-muted-foreground">
                <span className="font-mono">Authorization</span> and{" "}
                <span className="font-mono">X-Tenant-Id</span> are added for
                you — add rows here only to override or extend them.
              </p>
              <KVEditor
                rows={headers}
                onChange={setHeaders}
                keyPlaceholder="header"
                valuePlaceholder="value"
              />
            </TabsContent>

            <TabsContent value="body">
              {bodyAllowed ? (
                <div className="space-y-1.5">
                  <Textarea
                    value={body}
                    onChange={(e) => setBody(e.target.value)}
                    rows={8}
                    spellCheck={false}
                    placeholder='{ "capability": "list_incidents", "input": {} }'
                    className="font-mono text-xs"
                  />
                  {body.trim() && !bodyValid ? (
                    <p className="text-xs text-destructive">
                      Invalid JSON — fix it before sending.
                    </p>
                  ) : (
                    <p className="text-xs text-muted-foreground">
                      Sent as a JSON body with{" "}
                      <span className="font-mono">Content-Type: application/json</span>.
                    </p>
                  )}
                </div>
              ) : (
                <p className="text-xs text-muted-foreground">
                  {method} requests are sent without a body. Switch to POST /
                  PUT / PATCH / DELETE to add one.
                </p>
              )}
            </TabsContent>
          </Tabs>
        </CardContent>
      </Card>

      {/* ---- Right: response + history ---- */}
      <div className="space-y-6">
        <Card>
          <CardHeader className="flex flex-row items-start justify-between gap-4">
            <div>
              <CardTitle className="text-base">Response</CardTitle>
              <CardDescription>
                {resp
                  ? `${method} ${path}`
                  : "The wire response shows up here."}
              </CardDescription>
            </div>
            {resp && (
              <Button
                variant="outline"
                size="icon"
                onClick={copyBody}
                title="Copy response body"
              >
                <Copy className="h-4 w-4" />
              </Button>
            )}
          </CardHeader>
          <CardContent className="space-y-4">
            {sendErr && (
              <Alert variant="destructive">
                <XCircle className="h-4 w-4" />
                <AlertTitle>Request failed</AlertTitle>
                <AlertDescription>{sendErr}</AlertDescription>
              </Alert>
            )}

            {resp && (
              <>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <Badge className={statusBadgeClass(resp.status)}>
                    {resp.status} {resp.statusText}
                  </Badge>
                  <span className="flex items-center gap-1 text-muted-foreground">
                    <Clock className="h-3.5 w-3.5" />
                    {resp.durationMs} ms
                  </span>
                  <span className="text-muted-foreground">
                    {fmtBytes(resp.sizeBytes)}
                  </span>
                  {resp.contentType && (
                    <span className="font-mono text-muted-foreground">
                      {resp.contentType.split(";")[0]}
                    </span>
                  )}
                </div>

                <Tabs defaultValue="body" className="space-y-3">
                  <TabsList>
                    <TabsTrigger value="body" className="text-xs">
                      Body
                    </TabsTrigger>
                    <TabsTrigger value="headers" className="text-xs">
                      Headers ({resp.headers.length})
                    </TabsTrigger>
                  </TabsList>
                  <TabsContent value="body">
                    {resp.bodyText ? (
                      resp.json !== undefined ? (
                        <Pre value={resp.json} />
                      ) : (
                        <pre className="max-h-96 overflow-auto rounded-md bg-muted/60 p-3 text-xs leading-relaxed">
                          {resp.bodyText}
                        </pre>
                      )
                    ) : (
                      <p className="text-xs text-muted-foreground">
                        Empty body ({resp.status}).
                      </p>
                    )}
                  </TabsContent>
                  <TabsContent value="headers">
                    <div className="overflow-x-auto">
                      <table className="w-full text-xs">
                        <tbody>
                          {resp.headers.map(([k, v]) => (
                            <tr key={k} className="border-b border-border/60">
                              <td className="py-1.5 pr-4 font-mono font-medium text-muted-foreground">
                                {k}
                              </td>
                              <td className="py-1.5 font-mono break-all">{v}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </TabsContent>
                </Tabs>
              </>
            )}

            {!resp && !sendErr && (
              <EmptyResult label="No request sent yet." />
            )}
          </CardContent>
        </Card>

        {/* History */}
        <Card>
          <CardHeader className="flex flex-row items-start justify-between gap-4">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <Clock className="h-4 w-4 text-muted-foreground" /> Recent
              </CardTitle>
              <CardDescription>
                Your last {HISTORY_LIMIT} requests (saved in this browser).
              </CardDescription>
            </div>
            {history.length > 0 && (
              <Button
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                onClick={clearHistory}
              >
                <Trash2 className="h-3.5 w-3.5" /> Clear
              </Button>
            )}
          </CardHeader>
          <CardContent>
            {history.length === 0 ? (
              <EmptyResult label="No history yet." />
            ) : (
              <ul className="space-y-1.5">
                {history.map((h) => (
                  <li key={h.id}>
                    <button
                      type="button"
                      onClick={() => loadHistoryEntry(h)}
                      className="flex w-full items-center gap-2 rounded-md border border-border/60 px-2.5 py-1.5 text-left text-xs transition-colors hover:border-brand/50 hover:bg-muted/40"
                      title="Load this request"
                    >
                      <Badge className={methodBadgeClass(h.method)}>
                        {h.method}
                      </Badge>
                      <span className="flex-1 truncate font-mono">{h.path}</span>
                      <Badge className={statusBadgeClass(h.status)}>
                        {h.status}
                      </Badge>
                      <span className="text-muted-foreground">
                        {h.durationMs}ms
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
