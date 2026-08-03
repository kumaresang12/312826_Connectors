/**
 * Route: /mcp-servers — page 9.1 of the console (Batch C5).
 *
 * Wiring plan reference: docs/web-console/UI.md row 9.1 ("MCP servers —
 * NEW-HOOK, `mcp-servers.tsx` (edit), P2") and docs/web-console/UI.md Batch C5
 * plan block ("C5.4 — 9.1 mcp-servers.tsx").
 *
 * TanStack file routing maps `mcp-servers.tsx` → `/mcp-servers`.
 * The row explicitly says "edit" because the file already existed
 * as a Lovable-template stub (`ComingSoon`); we swap the stub for a
 * fully wired page here.
 *
 * Endpoints wired (all under `/v1/mcp/servers`, in-memory registry —
 * see services/control-plane-api/src/control_plane_api/routers/
 * mcp_admin.py):
 *
 *   - GET    /v1/mcp/servers        → useMcpServers
 *   - POST   /v1/mcp/servers        → useRegisterMcpServer
 *                                     (invalidates qk.mcpServers)
 *   - DELETE /v1/mcp/servers/{id}   → useDeregisterMcpServer
 *                                     (invalidates qk.mcpServers)
 *
 * Tools (row 9.2, `GET /v1/mcp/tools?server=`) and the invocation
 * feed (row 9.3, `GET /v1/mcp/invocations`) live behind their own
 * slices and land as sibling tabs / a separate route. We render the
 * `tools` array snapshot recorded at registration on each row so an
 * operator can see the tool surface even before 9.2 ships.
 *
 * UI shape (mirrors admin.tenants + admin.settings):
 *   - PageHeader with a Refresh + "Register server" pair.
 *   - Card containing a search field and a table of one row per
 *     server (name / display_name / base_url / tool count / created).
 *   - Register dialog uses the shared Radix `Dialog` primitive with
 *     client-side validation against `McpServerCreateSchema` (server
 *     regex reproduced verbatim).
 *   - Delete uses Radix `AlertDialog` (destructive-confirm) matching
 *     the pattern established by admin.settings.tsx and
 *     admin.quotas.tsx.
 *
 * C5.5 update — row 9.2 tools tab.
 * ---------------------------------
 * docs/web-console/UI.md row 9.2 explicitly says "tab on 9.1", so we now wrap
 * the servers table + a new tools browser in a Radix `Tabs`
 * primitive (parity with connectors.tsx / settings.tsx). Endpoint:
 *
 *   - GET /v1/mcp/tools?server=<id-or-name>   → useMcpTools
 *
 * The tools tab shows a `Select` seeded from `useMcpServers()`;
 * picking a server fires `useMcpTools(name)`. The server-side
 * behaviour — live JSON-RPC `tools/list` with snapshot fallback —
 * is invisible here; the table renders whatever the endpoint
 * returned. A drawer opens on row click to show the tool's raw
 * `input_schema` as pretty JSON (parity with the audit-log drawer
 * on `audit.tsx`).
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  ExternalLink,
  Plug2,
  Plus,
  RefreshCw,
  Search,
  Server,
  Trash2,
  Wrench,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "@/components/ui/sheet";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  useDeregisterMcpServer,
  useMcpServers,
  useMcpTools,
  useRegisterMcpServer,
} from "@/lib/api/hooks";
import type { McpServer, McpTool } from "@/lib/api/schemas";
import { McpServerCreateSchema } from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/mcp-servers")({
  head: () => ({
    meta: [
      { title: "MCP servers · plumbr" },
      {
        name: "description",
        content:
          "Register external Model Context Protocol servers and expose their tools alongside connectors.",
      },
    ],
  }),
  component: McpServersPage,
});


function McpServersPage() {
  const serversQ = useMcpServers();
  const [q, setQ] = useState("");
  const [createOpen, setCreateOpen] = useState(false);

  const rows = useMemo(() => {
    const all = serversQ.data ?? [];
    const needle = q.trim().toLowerCase();
    if (!needle) return all;
    return all.filter(
      (s) =>
        s.name.toLowerCase().includes(needle) ||
        s.display_name.toLowerCase().includes(needle) ||
        (s.base_url ?? "").toLowerCase().includes(needle),
    );
  }, [serversQ.data, q]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="MCP"
        title="MCP servers"
        description={
          <>
            <Server className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-brand" />
            External Model Context Protocol servers the platform
            brokers for. Each registration exposes that server&rsquo;s
            tools to authorized agents through{" "}
            <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
              northbound-mcp
            </code>
            .
          </>
        }
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => serversQ.refetch()}
              disabled={serversQ.isFetching}
            >
              <RefreshCw
                className={
                  serversQ.isFetching
                    ? "mr-2 h-4 w-4 animate-spin"
                    : "mr-2 h-4 w-4"
                }
              />
              Refresh
            </Button>
            <Dialog open={createOpen} onOpenChange={setCreateOpen}>
              <DialogTrigger asChild>
                <Button size="sm">
                  <Plus className="mr-2 h-4 w-4" />
                  Register server
                </Button>
              </DialogTrigger>
              <RegisterServerDialog onSuccess={() => setCreateOpen(false)} />
            </Dialog>
          </div>
        }
      />

      <Tabs defaultValue="servers" className="space-y-4">
        <TabsList>
          <TabsTrigger value="servers">Servers</TabsTrigger>
          <TabsTrigger value="tools">Tools</TabsTrigger>
        </TabsList>

        <TabsContent value="servers" className="space-y-4">
          <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <div className="relative min-w-0 flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              placeholder="Search by name, display name, or URL"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              className="pl-9"
            />
          </div>
          <div className="text-xs text-muted-foreground">
            {serversQ.data?.length ?? 0} registered
          </div>
        </div>

        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">Name</th>
              <th className="px-4 py-2 text-left font-medium">Display name</th>
              <th className="px-4 py-2 text-left font-medium">Base URL</th>
              <th className="px-4 py-2 text-left font-medium">Tools</th>
              <th className="px-4 py-2 text-left font-medium">Registered</th>
              <th className="w-10 px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((s) => (
              <ServerRow key={s.id} s={s} />
            ))}
          </tbody>
        </table>

        {serversQ.isLoading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading servers&hellip;
          </div>
        ) : serversQ.isError ? (
          <div className="space-y-1 py-12 text-center text-sm">
            <div className="text-destructive">Failed to load MCP servers.</div>
            <div className="text-muted-foreground">
              {serversQ.error?.message ?? "Unknown error."}
            </div>
          </div>
        ) : rows.length === 0 ? (
          <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <Plug2 className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {q.trim()
                ? "No matches."
                : "No MCP servers registered yet. Click Register server to add one."}
            </div>
          </div>
        ) : null}
          </Card>
        </TabsContent>

        <TabsContent value="tools">
          <ToolsTab servers={serversQ.data ?? []} />
        </TabsContent>
      </Tabs>
    </div>
  );
}


// ---------------------------------------------------------------------------
// Row — one MCP server. Tool count comes from the snapshot recorded at
// registration time; a live tools/list drilldown lands with row 9.2.
// ---------------------------------------------------------------------------

function ServerRow({ s }: { s: McpServer }) {
  const [confirmOpen, setConfirmOpen] = useState(false);
  // Live tool count for servers that expose a base URL — the snapshot
  // count (`s.tools`) is 0 for servers registered without an explicit
  // tools list (e.g. the platform's northbound-mcp), which made the
  // column read "—" even though the server publishes tools. Shares the
  // Tools-tab query cache (same key), so this adds no extra round-trip
  // once that tab has been opened.
  const liveToolsQ = useMcpTools(s.base_url ? s.name : undefined);
  const toolCount = liveToolsQ.data?.length ?? s.tools.length;
  return (
    <tr className="hover:bg-muted/30">
      <td className="px-4 py-3">
        <code className="rounded bg-muted px-2 py-0.5 font-mono text-xs">
          {s.name}
        </code>
      </td>
      <td className="px-4 py-3 font-medium">
        {s.display_name || (
          <span className="text-muted-foreground">{s.name}</span>
        )}
        {s.description ? (
          <div className="mt-0.5 text-xs text-muted-foreground">
            {s.description}
          </div>
        ) : null}
      </td>
      <td className="px-4 py-3 text-muted-foreground">
        {s.base_url ? (
          <a
            href={s.base_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 font-mono text-xs hover:underline"
          >
            {s.base_url}
            <ExternalLink className="h-3 w-3" />
          </a>
        ) : (
          <span className="text-xs italic">snapshot-only</span>
        )}
      </td>
      <td className="px-4 py-3">
        {liveToolsQ.isFetching && s.base_url ? (
          <RefreshCw className="h-3 w-3 animate-spin text-muted-foreground" />
        ) : toolCount > 0 ? (
          <Badge variant="outline" className="gap-1">
            <Wrench className="h-3 w-3" />
            {toolCount}
          </Badge>
        ) : (
          <span className="text-xs text-muted-foreground">&mdash;</span>
        )}
      </td>
      <td className="px-4 py-3 text-muted-foreground">
        {formatRelative(s.created_at)}
      </td>
      <td className="px-4 py-3">
        <AlertDialog open={confirmOpen} onOpenChange={setConfirmOpen}>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8 text-muted-foreground hover:text-destructive"
            onClick={() => setConfirmOpen(true)}
            aria-label={`Deregister ${s.name}`}
          >
            <Trash2 className="h-4 w-4" />
          </Button>
          <DeregisterDialog
            server={s}
            onClose={() => setConfirmOpen(false)}
          />
        </AlertDialog>
      </td>
    </tr>
  );
}


// ---------------------------------------------------------------------------
// Register dialog — validates client-side against McpServerCreateSchema
// (same regex the server enforces) so the user gets an immediate error
// rather than a round-trip 422. Server-side 409 (duplicate name) surfaces
// through `registerM.error.message`.
// ---------------------------------------------------------------------------

function RegisterServerDialog({ onSuccess }: { onSuccess: () => void }) {
  const registerM = useRegisterMcpServer();
  const [name, setName] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [description, setDescription] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [toolsText, setToolsText] = useState("");
  const [clientError, setClientError] = useState<string | null>(null);

  const reset = () => {
    setName("");
    setDisplayName("");
    setDescription("");
    setBaseUrl("");
    setToolsText("");
    setClientError(null);
  };

  const submit = () => {
    setClientError(null);
    const trimmedTools = toolsText
      .split(/[\s,]+/)
      .map((t) => t.trim())
      .filter(Boolean);
    const parsed = McpServerCreateSchema.safeParse({
      name: name.trim(),
      display_name: displayName.trim(),
      description: description.trim(),
      base_url: baseUrl.trim() || null,
      tools: trimmedTools,
    });
    if (!parsed.success) {
      const first = parsed.error.issues[0];
      setClientError(
        first
          ? `${first.path.join(".") || "input"}: ${first.message}`
          : "Invalid input.",
      );
      return;
    }
    registerM.mutate(parsed.data, {
      onSuccess: () => {
        reset();
        onSuccess();
      },
    });
  };

  return (
    <DialogContent className="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          <Server className="h-4 w-4 text-brand" />
          Register MCP server
        </DialogTitle>
        <DialogDescription>
          Add an external Model Context Protocol server so its tools
          become callable through{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
            northbound-mcp
          </code>
          . The <strong>name</strong> is the short key agents will
          address the server by &mdash; permanent, so pick a slug you
          can live with.
        </DialogDescription>
      </DialogHeader>

      <div className="space-y-4">
        <div className="space-y-1.5">
          <Label htmlFor="mcp-name">Name</Label>
          <Input
            id="mcp-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="acme-servicenow"
            className="font-mono"
            autoFocus
          />
          <p className="text-xs text-muted-foreground">
            Lowercase, digits, dashes, underscores. 2&ndash;64 chars.
            Must start with a letter and end with an alphanumeric.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="mcp-display">Display name</Label>
          <Input
            id="mcp-display"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            placeholder="Acme ServiceNow MCP"
          />
          <p className="text-xs text-muted-foreground">
            Human-facing label. Defaults to the name if left blank.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="mcp-desc">Description</Label>
          <Textarea
            id="mcp-desc"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Incident + change tools published by the vendor MCP surface."
            rows={2}
          />
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="mcp-url">Base URL</Label>
          <Input
            id="mcp-url"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="https://mcp.example.com"
            className="font-mono"
          />
          <p className="text-xs text-muted-foreground">
            Optional. When set, tool discovery uses a live{" "}
            <code className="rounded bg-muted px-1 font-mono text-[10px]">
              tools/list
            </code>{" "}
            JSON-RPC call; otherwise we fall back to the snapshot below.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="mcp-tools">Tools (snapshot)</Label>
          <Textarea
            id="mcp-tools"
            value={toolsText}
            onChange={(e) => setToolsText(e.target.value)}
            placeholder="create_incident,close_incident, change_request.create"
            rows={2}
            className="font-mono text-xs"
          />
          <p className="text-xs text-muted-foreground">
            Optional. Comma- or whitespace-separated tool names. Used
            when the server has no base URL or is momentarily
            unreachable.
          </p>
        </div>

        {clientError && (
          <Alert variant="destructive">
            <AlertTitle>Check the input</AlertTitle>
            <AlertDescription>{clientError}</AlertDescription>
          </Alert>
        )}

        {registerM.isError && (
          <Alert variant="destructive">
            <AlertTitle>Failed to register server</AlertTitle>
            <AlertDescription>
              {registerM.error?.message ?? "Unknown error."}
            </AlertDescription>
          </Alert>
        )}
      </div>

      <DialogFooter>
        <DialogClose asChild>
          <Button
            variant="ghost"
            disabled={registerM.isPending}
            onClick={() => reset()}
          >
            Cancel
          </Button>
        </DialogClose>
        <Button onClick={submit} disabled={registerM.isPending}>
          {registerM.isPending ? "Registering…" : "Register server"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}


// ---------------------------------------------------------------------------
// Destructive confirm — deregister removes the row from the in-memory
// registry immediately. There is no undo; any agents/tools depending
// on this server will start failing on next call. Parity with the
// admin.settings delete confirm.
// ---------------------------------------------------------------------------

function DeregisterDialog({
  server,
  onClose,
}: {
  server: McpServer;
  onClose: () => void;
}) {
  const deleteM = useDeregisterMcpServer();

  return (
    <AlertDialogContent>
      <AlertDialogHeader>
        <AlertDialogTitle>Deregister {server.name}?</AlertDialogTitle>
        <AlertDialogDescription>
          Removes the server from the MCP registry. Agents that
          currently address it by name will start receiving{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
            server_not_found
          </code>{" "}
          on their next call. This action cannot be undone.
        </AlertDialogDescription>
      </AlertDialogHeader>
      {deleteM.isError && (
        <Alert variant="destructive">
          <AlertTitle>Failed to deregister</AlertTitle>
          <AlertDescription>
            {deleteM.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      )}
      <AlertDialogFooter>
        <AlertDialogCancel disabled={deleteM.isPending} onClick={onClose}>
          Cancel
        </AlertDialogCancel>
        <AlertDialogAction
          className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
          disabled={deleteM.isPending}
          onClick={(e) => {
            e.preventDefault();
            deleteM.mutate(
              { id: server.id },
              {
                onSuccess: () => onClose(),
              },
            );
          }}
        >
          {deleteM.isPending ? "Deregistering…" : "Deregister"}
        </AlertDialogAction>
      </AlertDialogFooter>
    </AlertDialogContent>
  );
}


// ---------------------------------------------------------------------------
// ToolsTab (C5.5 — row 9.2, `GET /v1/mcp/tools?server=`).
// --------------------------------------------------------------------------
// The server takes either the server id or its short `name`. We pass
// the `name` because that's the human-friendly key operators see in the
// Servers tab; the server resolves either.
//
// `useMcpTools` is `enabled` only when `selectedServer` is truthy, so
// the initial "pick a server" state doesn't fire a request. Clicking a
// tool row opens a Sheet drawer that renders `input_schema` verbatim
// as pretty JSON — same pattern as audit.tsx's detail drawer.
//
// A tiny in-panel "Refresh" reruns `toolsQ.refetch()`; the top-level
// PageHeader Refresh only touches the servers cache, matching the tab
// it lives above.
// ---------------------------------------------------------------------------

function ToolsTab({ servers }: { servers: McpServer[] }) {
  const [selectedServer, setSelectedServer] = useState<string | undefined>(
    undefined,
  );
  // Auto-select a server so the tools render on tab open instead of
  // stranding the operator on the "pick a server" empty state — the
  // common case is a single registered server (the platform's own
  // northbound-mcp). Only seeds when nothing is chosen yet, so a manual
  // pick is never overridden.
  useEffect(() => {
    if (!selectedServer && servers.length > 0) {
      setSelectedServer(servers[0]!.name);
    }
  }, [selectedServer, servers]);
  const toolsQ = useMcpTools(selectedServer);
  const [selectedTool, setSelectedTool] = useState<McpTool | null>(null);

  const tools = toolsQ.data ?? [];

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
        <div className="min-w-0 flex-1">
          <Label
            htmlFor="mcp-tools-server"
            className="mb-1 block text-xs uppercase tracking-wider text-muted-foreground"
          >
            Server
          </Label>
          <Select
            value={selectedServer ?? ""}
            onValueChange={(v) => {
              setSelectedServer(v || undefined);
              setSelectedTool(null);
            }}
          >
            <SelectTrigger id="mcp-tools-server" className="max-w-md">
              <SelectValue placeholder="Pick a server to browse its tools" />
            </SelectTrigger>
            <SelectContent>
              {servers.length === 0 ? (
                <div className="px-3 py-2 text-xs text-muted-foreground">
                  No servers registered yet.
                </div>
              ) : (
                servers.map((s) => (
                  <SelectItem key={s.id} value={s.name}>
                    <span className="font-mono text-xs">{s.name}</span>
                    {s.display_name && s.display_name !== s.name ? (
                      <span className="ml-2 text-muted-foreground">
                        &mdash; {s.display_name}
                      </span>
                    ) : null}
                  </SelectItem>
                ))
              )}
            </SelectContent>
          </Select>
        </div>
        <div className="flex items-end gap-2 pb-0.5">
          <Button
            variant="outline"
            size="sm"
            onClick={() => toolsQ.refetch()}
            disabled={!selectedServer || toolsQ.isFetching}
          >
            <RefreshCw
              className={
                toolsQ.isFetching
                  ? "mr-2 h-4 w-4 animate-spin"
                  : "mr-2 h-4 w-4"
              }
            />
            Refresh
          </Button>
        </div>
      </div>

      {!selectedServer ? (
        <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
          <Wrench className="mx-auto h-6 w-6 text-muted-foreground/70" />
          <div>
            Pick a server above to list its tools. Discovery uses a
            live{" "}
            <code className="rounded bg-muted px-1 font-mono text-[10px]">
              tools/list
            </code>{" "}
            call when the server has a base URL, and falls back to the
            snapshot recorded at registration otherwise.
          </div>
        </div>
      ) : toolsQ.isLoading ? (
        <div className="py-12 text-center text-sm text-muted-foreground">
          Loading tools&hellip;
        </div>
      ) : toolsQ.isError ? (
        <div className="space-y-1 py-12 text-center text-sm">
          <div className="text-destructive">Failed to load tools.</div>
          <div className="text-muted-foreground">
            {toolsQ.error?.message ?? "Unknown error."}
          </div>
        </div>
      ) : tools.length === 0 ? (
        <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
          <Wrench className="mx-auto h-6 w-6 text-muted-foreground/70" />
          <div>
            This server publishes no tools. If a base URL is
            configured, the upstream may be down and the snapshot is
            empty.
          </div>
        </div>
      ) : (
        <>
          <div className="flex items-center justify-between border-b border-border bg-muted/20 px-4 py-2 text-xs text-muted-foreground">
            <div>
              {tools.length} tool{tools.length === 1 ? "" : "s"}
            </div>
            <div>
              Server <span className="font-mono">{selectedServer}</span>
            </div>
          </div>
          <table className="w-full text-sm">
            <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
              <tr>
                <th className="px-4 py-2 text-left font-medium">Name</th>
                <th className="px-4 py-2 text-left font-medium">Description</th>
                <th className="px-4 py-2 text-left font-medium">
                  Input schema
                </th>
                <th className="w-16 px-4 py-2" />
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {tools.map((t) => (
                <tr
                  key={t.name}
                  className="cursor-pointer hover:bg-muted/30"
                  onClick={() => setSelectedTool(t)}
                  title="Show input schema"
                >
                  <td className="px-4 py-3">
                    <code className="rounded bg-muted px-2 py-0.5 font-mono text-xs">
                      {t.name}
                    </code>
                  </td>
                  <td className="px-4 py-3 text-muted-foreground">
                    {t.description || (
                      <span className="italic">&mdash;</span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    {Object.keys(t.input_schema).length > 0 ? (
                      <Badge variant="outline" className="font-mono text-[10px]">
                        {Object.keys(t.input_schema).length} field
                        {Object.keys(t.input_schema).length === 1 ? "" : "s"}
                      </Badge>
                    ) : (
                      <span className="text-xs italic text-muted-foreground">
                        empty
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={(e) => {
                        e.stopPropagation();
                        setSelectedTool(t);
                      }}
                    >
                      Details
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      <ToolDetailSheet
        tool={selectedTool}
        server={selectedServer}
        onOpenChange={(open) => {
          if (!open) setSelectedTool(null);
        }}
      />
    </Card>
  );
}


// ---------------------------------------------------------------------------
// ToolDetailSheet — pretty-JSON dump of the tool's `input_schema`.
// Verbatim rather than field-by-field so the console stays stable
// across MCP servers that use different JSON-schema dialects.
// ---------------------------------------------------------------------------

function ToolDetailSheet({
  tool,
  server,
  onOpenChange,
}: {
  tool: McpTool | null;
  server: string | undefined;
  onOpenChange: (open: boolean) => void;
}) {
  const open = tool !== null;
  const json = useMemo(() => {
    if (!tool) return "";
    return JSON.stringify(tool.input_schema, null, 2);
  }, [tool]);

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full sm:max-w-xl">
        <div className="mb-4">
          <SheetTitle className="flex items-center gap-2">
            <Wrench className="h-4 w-4 text-brand" />
            {tool?.name ?? "Tool"}
          </SheetTitle>
          <SheetDescription>
            {server ? (
              <>
                Published by{" "}
                <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
                  {server}
                </code>
                . Input schema shown verbatim.
              </>
            ) : (
              <>Input schema shown verbatim.</>
            )}
          </SheetDescription>
        </div>

        {tool && (
          <div className="space-y-4">
            {tool.description && (
              <div>
                <div className="mb-1 text-xs uppercase tracking-wider text-muted-foreground">
                  Description
                </div>
                <div className="text-sm">{tool.description}</div>
              </div>
            )}
            <div>
              <div className="mb-1 text-xs uppercase tracking-wider text-muted-foreground">
                Input schema
              </div>
              <pre className="max-h-[60vh] overflow-auto rounded border border-border bg-muted/30 p-3 font-mono text-[11px] leading-relaxed">
                {json || "{}"}
              </pre>
            </div>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
