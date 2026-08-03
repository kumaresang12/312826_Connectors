/**
 * Route: /mcp/invocations — page 9.3 of the console (Batch C5.5).
 *
 * Wiring plan reference: docs/web-console/UI.md row 9.3
 * ("Invocation log — NEW-HOOK, `mcp.invocations.tsx` (new), P3")
 * and the C5.5 status block.
 *
 * TanStack file routing: `mcp.invocations.tsx` (dot-nested) →
 * `/mcp/invocations`. Sibling route `mcp-servers.tsx` (hyphenated)
 * → `/mcp-servers` and hosts the servers + tools tabs; putting
 * this page at `/mcp/invocations` keeps the URL tree matching
 * the sidebar's MCP group.
 *
 * Endpoint wired (see services/control-plane-api/src/
 * control_plane_api/routers/mcp_admin.py):
 *
 *   - GET /v1/mcp/invocations?since=&server=&tool=&limit=
 *     → useMcpInvocations → list[McpInvocationOut]
 *
 * The server projects the audit log to rows whose `action` starts
 * with `mcp.` (northbound-mcp emits `mcp.tool.invoked` after every
 * call). Response is newest-first, no cursor — `limit` (1..500,
 * default 100) caps the page; widen it or narrow `since` to see
 * more history.
 *
 * UI shape (mirrors audit.tsx):
 *   - PageHeader with a Refresh action.
 *   - Filter bar (server, tool, since, limit) using drafted-then-
 *     applied inputs.
 *   - Table one row per invocation. Row click opens a Sheet
 *     drawer showing the full record as pretty JSON.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  ClipboardList,
  Filter,
  RefreshCw,
  Waypoints,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "@/components/ui/sheet";
import { useMcpInvocations } from "@/lib/api/hooks";
import type { McpInvocation } from "@/lib/api/schemas";
import { formatAbsolute, formatRelative } from "@/lib/format";

export const Route = createFileRoute("/mcp/invocations")({
  head: () => ({
    meta: [
      { title: "MCP invocations \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Recent MCP tool invocations across all registered servers, projected from the audit log.",
      },
    ],
  }),
  component: McpInvocationsPage,
});

const DEFAULT_LIMIT = 100;
const MAX_LIMIT = 500;

function McpInvocationsPage() {
  const [applied, setApplied] = useState<{
    server: string;
    tool: string;
    since: string;
    limit: number;
  }>({ server: "", tool: "", since: "", limit: DEFAULT_LIMIT });

  const [serverDraft, setServerDraft] = useState("");
  const [toolDraft, setToolDraft] = useState("");
  const [sinceDraft, setSinceDraft] = useState("");
  const [limitDraft, setLimitDraft] = useState<string>(String(DEFAULT_LIMIT));

  const invocationsQ = useMcpInvocations({
    server: applied.server || undefined,
    tool: applied.tool || undefined,
    since: applied.since || undefined,
    limit: applied.limit,
  });

  const rows: McpInvocation[] = useMemo(
    () => invocationsQ.data ?? [],
    [invocationsQ.data],
  );

  const applyFilters = () => {
    const nextLimit = Math.min(
      MAX_LIMIT,
      Math.max(1, Number.parseInt(limitDraft, 10) || DEFAULT_LIMIT),
    );
    setApplied({
      server: serverDraft.trim(),
      tool: toolDraft.trim(),
      since: sinceDraft.trim(),
      limit: nextLimit,
    });
  };

  const clearFilters = () => {
    setServerDraft("");
    setToolDraft("");
    setSinceDraft("");
    setLimitDraft(String(DEFAULT_LIMIT));
    setApplied({ server: "", tool: "", since: "", limit: DEFAULT_LIMIT });
  };

  const anyFilterApplied =
    applied.server !== "" ||
    applied.tool !== "" ||
    applied.since !== "" ||
    applied.limit !== DEFAULT_LIMIT;

  const [selected, setSelected] = useState<McpInvocation | null>(null);


  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="MCP"
        title="Tool invocations"
        description={
          <span className="inline-flex items-center gap-1.5">
            <Waypoints className="h-3.5 w-3.5 text-brand" />
            Recent MCP tool calls across every registered server &mdash; projected from the audit log, newest first.
          </span>
        }
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => invocationsQ.refetch()}
            disabled={invocationsQ.isFetching}
          >
            <RefreshCw
              className={
                invocationsQ.isFetching
                  ? "mr-2 h-4 w-4 animate-spin"
                  : "mr-2 h-4 w-4"
              }
            />
            Refresh
          </Button>
        }
      />

      <Card className="overflow-hidden">
        <div className="border-b border-border bg-muted/20 px-4 py-3">
          <div className="mb-2 flex items-center gap-2 text-xs uppercase tracking-wider text-muted-foreground">
            <Filter className="h-3.5 w-3.5" />
            Filters
            <span className="ml-auto">
              {rows.length} row{rows.length === 1 ? "" : "s"} shown
            </span>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
            <div className="space-y-1.5">
              <Label htmlFor="inv-server" className="text-xs">
                Server
              </Label>
              <Input
                id="inv-server"
                value={serverDraft}
                onChange={(e) => setServerDraft(e.target.value)}
                placeholder="acme-servicenow"
                className="font-mono"
                onKeyDown={(e) => {
                  if (e.key === "Enter") applyFilters();
                }}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="inv-tool" className="text-xs">
                Tool
              </Label>
              <Input
                id="inv-tool"
                value={toolDraft}
                onChange={(e) => setToolDraft(e.target.value)}
                placeholder="create_incident"
                className="font-mono"
                onKeyDown={(e) => {
                  if (e.key === "Enter") applyFilters();
                }}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="inv-since" className="text-xs">
                Since
              </Label>
              <Input
                id="inv-since"
                type="datetime-local"
                value={sinceDraft}
                onChange={(e) => setSinceDraft(e.target.value)}
                className="font-mono"
                onKeyDown={(e) => {
                  if (e.key === "Enter") applyFilters();
                }}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="inv-limit" className="text-xs">
                Limit (1&ndash;{MAX_LIMIT})
              </Label>
              <Input
                id="inv-limit"
                type="number"
                min={1}
                max={MAX_LIMIT}
                value={limitDraft}
                onChange={(e) => setLimitDraft(e.target.value)}
                className="font-mono"
                onKeyDown={(e) => {
                  if (e.key === "Enter") applyFilters();
                }}
              />
            </div>
            <div className="flex items-end gap-2">
              <Button size="sm" onClick={applyFilters}>
                Apply
              </Button>
              {anyFilterApplied && (
                <Button size="sm" variant="ghost" onClick={clearFilters}>
                  <X className="mr-1 h-4 w-4" />
                  Clear
                </Button>
              )}
            </div>
          </div>
        </div>

        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">When</th>
              <th className="px-4 py-2 text-left font-medium">Actor</th>
              <th className="px-4 py-2 text-left font-medium">Server</th>
              <th className="px-4 py-2 text-left font-medium">Tool</th>
              <th className="px-4 py-2 text-left font-medium">Action</th>
              <th className="w-16 px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((r) => (
              <InvocationRow
                key={r.id}
                r={r}
                onOpen={() => setSelected(r)}
              />
            ))}
          </tbody>
        </table>

        {invocationsQ.isLoading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading invocations&hellip;
          </div>
        ) : invocationsQ.isError ? (
          <div className="space-y-1 py-12 text-center text-sm">
            <div className="text-destructive">
              Failed to load invocations.
            </div>
            <div className="text-muted-foreground">
              {invocationsQ.error?.message ?? "Unknown error."}
            </div>
          </div>
        ) : rows.length === 0 ? (
          <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <ClipboardList className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {anyFilterApplied
                ? "No invocations match the current filters."
                : "No MCP tool invocations recorded yet. Calls will appear here as agents exercise registered servers."}
            </div>
          </div>
        ) : null}
      </Card>

      <InvocationDetailSheet
        record={selected}
        onOpenChange={(open) => {
          if (!open) setSelected(null);
        }}
      />
    </div>
  );
}


// ---------------------------------------------------------------------------
// InvocationRow — one audit-projected mcp.* row. Actor and action are
// rendered mono because they're dotted identifiers; the whole row is
// clickable for the JSON drawer (same pattern as audit.tsx).
// ---------------------------------------------------------------------------

function InvocationRow({
  r,
  onOpen,
}: {
  r: McpInvocation;
  onOpen: () => void;
}) {
  return (
    <tr
      className="cursor-pointer hover:bg-muted/30"
      onClick={onOpen}
      title="Show full record"
    >
      <td className="whitespace-nowrap px-4 py-3 font-mono text-xs">
        <div>{formatAbsolute(r.at)}</div>
        <div className="text-[10px] text-muted-foreground">
          {formatRelative(r.at)}
        </div>
      </td>
      <td className="px-4 py-3 font-mono text-xs">{r.actor}</td>
      <td className="px-4 py-3">
        {r.server ? (
          <code className="rounded bg-muted px-2 py-0.5 font-mono text-xs">
            {r.server}
          </code>
        ) : (
          <span className="text-xs italic text-muted-foreground">&mdash;</span>
        )}
      </td>
      <td className="px-4 py-3">
        {r.tool ? (
          <code className="rounded bg-muted px-2 py-0.5 font-mono text-xs">
            {r.tool}
          </code>
        ) : (
          <span className="text-xs italic text-muted-foreground">&mdash;</span>
        )}
      </td>
      <td className="px-4 py-3">
        <Badge variant="outline" className="font-mono text-[11px]">
          {r.action}
        </Badge>
      </td>
      <td className="px-4 py-3 text-right">
        <Button
          variant="ghost"
          size="sm"
          onClick={(e) => {
            e.stopPropagation();
            onOpen();
          }}
        >
          Details
        </Button>
      </td>
    </tr>
  );
}


// ---------------------------------------------------------------------------
// InvocationDetailSheet — full record as pretty JSON. Verbatim by
// design: the `detail` payload varies by tool call (arguments, return
// value shape, error info) and the audit trail is the canonical
// record. Same idea as audit.tsx's detail drawer.
// ---------------------------------------------------------------------------

function InvocationDetailSheet({
  record,
  onOpenChange,
}: {
  record: McpInvocation | null;
  onOpenChange: (open: boolean) => void;
}) {
  const open = record !== null;
  const json = useMemo(() => {
    if (!record) return "";
    return JSON.stringify(record, null, 2);
  }, [record]);

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full sm:max-w-xl">
        <div className="mb-4">
          <SheetTitle className="flex items-center gap-2">
            <ClipboardList className="h-4 w-4 text-brand" />
            MCP invocation
          </SheetTitle>
          <SheetDescription>
            Verbatim record from the control-plane audit log.
          </SheetDescription>
        </div>

        {record && (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-3 text-xs">
              <div>
                <div className="mb-1 uppercase tracking-wider text-muted-foreground">
                  When
                </div>
                <div className="font-mono">{formatAbsolute(record.at)}</div>
                <div className="text-[10px] text-muted-foreground">
                  {formatRelative(record.at)}
                </div>
              </div>
              <div>
                <div className="mb-1 uppercase tracking-wider text-muted-foreground">
                  Actor
                </div>
                <div className="break-all font-mono">{record.actor}</div>
              </div>
              <div>
                <div className="mb-1 uppercase tracking-wider text-muted-foreground">
                  Server
                </div>
                <div className="font-mono">
                  {record.server ?? (
                    <span className="italic text-muted-foreground">&mdash;</span>
                  )}
                </div>
              </div>
              <div>
                <div className="mb-1 uppercase tracking-wider text-muted-foreground">
                  Tool
                </div>
                <div className="font-mono">
                  {record.tool ?? (
                    <span className="italic text-muted-foreground">&mdash;</span>
                  )}
                </div>
              </div>
              <div>
                <div className="mb-1 uppercase tracking-wider text-muted-foreground">
                  Action
                </div>
                <Badge variant="outline" className="font-mono text-[11px]">
                  {record.action}
                </Badge>
              </div>
            </div>

            <div>
              <div className="mb-1 text-xs uppercase tracking-wider text-muted-foreground">
                Full record
              </div>
              <pre className="max-h-[60vh] overflow-auto rounded border border-border bg-muted/30 p-3 font-mono text-[11px] leading-relaxed">
                {json}
              </pre>
            </div>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
