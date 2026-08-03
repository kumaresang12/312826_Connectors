/**
 * Route: /mcp/policies -- page 9.4 of the console (Batch C7.3).
 *
 * MCP consent policies. Read-only projection of the policy plane's
 * MCP tuples via `GET /v1/mcp/policies` (see
 * services/control-plane-api/src/control_plane_api/routers/mcp_admin.py
 * `list_policies`).
 *
 * Backend status
 * --------------
 * Shipped: `GET /v1/mcp/policies` returns
 * `list[McpPolicyBinding]` = `[{subject, tool, server, granted}]`.
 * Empty until the policy plane exposes an `mcp_bindings()` iterator,
 * so the console renders a "no bindings yet" empty state today. The
 * endpoint itself works, and any bindings surfaced by a later
 * `PolicyEngine` will appear here immediately.
 *
 * Mutations (POST / PUT / DELETE) are Phase 5.5 hardening. The page
 * ships a disabled "New binding" button with a tooltip announcing
 * the future state; when the mutations land we swap the disabled
 * flag for the mutation's `isPending`.
 *
 * UI shape
 * --------
 *   - `PageHeader` + Refresh + a disabled "New binding" primary
 *     button (tooltip explains the block).
 *   - Filter bar: server (Select seeded by
 *     `useMcpServers()`), tool (free-text), subject (free-text).
 *   - Card containing a table: subject / tool / server / granted
 *     badge. Rows are dense; a click-to-copy on the subject id
 *     surfaces the OpenFGA-shaped tuple for CLI parity.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  AlertTriangle,
  Copy,
  Info,
  Lock,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  ShieldOff,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useMcpPolicies, useMcpServers } from "@/lib/api/hooks";
import { toast } from "sonner";

const ALL_SERVERS = "__all__";

export const Route = createFileRoute("/mcp/policies")({
  head: () => ({
    meta: [
      { title: "MCP consent policies \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Read-only view of the policy plane's MCP consent bindings (subject / tool / server).",
      },
    ],
  }),
  component: McpPoliciesPage,
});


function McpPoliciesPage() {
  const policiesQ = useMcpPolicies();
  const serversQ = useMcpServers();

  const [serverFilter, setServerFilter] = useState<string>(ALL_SERVERS);
  const [toolFilter, setToolFilter] = useState("");
  const [subjectFilter, setSubjectFilter] = useState("");

  const filtered = useMemo(() => {
    const all = policiesQ.data ?? [];
    const t = toolFilter.trim().toLowerCase();
    const s = subjectFilter.trim().toLowerCase();
    return all.filter((row) => {
      if (serverFilter !== ALL_SERVERS && row.server !== serverFilter) return false;
      if (t.length > 0 && !row.tool.toLowerCase().includes(t)) return false;
      if (s.length > 0 && !row.subject.toLowerCase().includes(s)) return false;
      return true;
    });
  }, [policiesQ.data, serverFilter, toolFilter, subjectFilter]);

  return (
    <TooltipProvider delayDuration={200}>
      <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
        <PageHeader
          eyebrow="MCP"
          title="Consent policies"
          description="Which subject can call which MCP tool on which server. Backed by the policy plane; mutations land in Phase 5.5 hardening."
          actions={
            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => policiesQ.refetch()}
                disabled={policiesQ.isFetching}
              >
                <RefreshCw
                  className={
                    policiesQ.isFetching
                      ? "mr-1.5 h-3.5 w-3.5 animate-spin"
                      : "mr-1.5 h-3.5 w-3.5"
                  }
                />
                Refresh
              </Button>
              <Tooltip>
                <TooltipTrigger asChild>
                  <span>
                    <Button size="sm" disabled aria-disabled>
                      <Plus className="mr-1.5 h-3.5 w-3.5" />
                      New binding
                    </Button>
                  </span>
                </TooltipTrigger>
                <TooltipContent>
                  Mutations land in Phase 5.5. Read-only for now.
                </TooltipContent>
              </Tooltip>
            </div>
          }
        />

        <ReadOnlyBanner />

        {policiesQ.isError ? (
          <Alert variant="destructive">
            <AlertTriangle className="h-4 w-4" />
            <AlertTitle>Could not load MCP policies</AlertTitle>
            <AlertDescription>{policiesQ.error?.message}</AlertDescription>
          </Alert>
        ) : null}

        <FilterBar
          serverFilter={serverFilter}
          onServerFilter={setServerFilter}
          servers={(serversQ.data ?? []).map((s) => s.name)}
          toolFilter={toolFilter}
          onToolFilter={setToolFilter}
          subjectFilter={subjectFilter}
          onSubjectFilter={setSubjectFilter}
        />

        <PoliciesTable
          rows={filtered}
          isLoading={policiesQ.isLoading}
          isEmpty={(policiesQ.data ?? []).length === 0}
        />
      </div>
    </TooltipProvider>
  );
}

function ReadOnlyBanner() {
  return (
    <Alert>
      <Info className="h-4 w-4" />
      <AlertTitle>Read-only view</AlertTitle>
      <AlertDescription>
        <p>
          The policy plane exposes MCP bindings through{" "}
          <span className="font-mono">GET /v1/mcp/policies</span>. Create /
          update / delete mutations are tracked in Phase 5.5 hardening; the
          empty state below is expected until the plane grows its{" "}
          <span className="font-mono">mcp_bindings()</span> iterator.
        </p>
      </AlertDescription>
    </Alert>
  );
}


// ---------------------------------------------------------------------------
// Filter bar (server / tool / subject)
// ---------------------------------------------------------------------------

function FilterBar(props: {
  serverFilter: string;
  onServerFilter: (v: string) => void;
  servers: string[];
  toolFilter: string;
  onToolFilter: (v: string) => void;
  subjectFilter: string;
  onSubjectFilter: (v: string) => void;
}) {
  const {
    serverFilter,
    onServerFilter,
    servers,
    toolFilter,
    onToolFilter,
    subjectFilter,
    onSubjectFilter,
  } = props;
  return (
    <Card className="grid gap-3 p-4 md:grid-cols-3">
      <div>
        <label className="text-xs text-muted-foreground">Server</label>
        <Select value={serverFilter} onValueChange={onServerFilter}>
          <SelectTrigger className="h-8">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL_SERVERS}>All servers</SelectItem>
            {servers.map((s) => (
              <SelectItem key={s} value={s}>
                {s}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div>
        <label htmlFor="mcp-pol-tool" className="text-xs text-muted-foreground">
          Tool
        </label>
        <div className="relative">
          <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            id="mcp-pol-tool"
            value={toolFilter}
            onChange={(e) => onToolFilter(e.target.value)}
            placeholder="Filter by tool name"
            className="h-8 pl-7"
          />
        </div>
      </div>
      <div>
        <label
          htmlFor="mcp-pol-subject"
          className="text-xs text-muted-foreground"
        >
          Subject
        </label>
        <div className="relative">
          <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            id="mcp-pol-subject"
            value={subjectFilter}
            onChange={(e) => onSubjectFilter(e.target.value)}
            placeholder="user:alice, group:sales, \u2026"
            className="h-8 pl-7 font-mono"
          />
        </div>
      </div>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Bindings table
// ---------------------------------------------------------------------------

function PoliciesTable(props: {
  rows: Array<{ subject: string; tool: string; server: string; granted: boolean }>;
  isLoading: boolean;
  isEmpty: boolean;
}) {
  const { rows, isLoading, isEmpty } = props;

  const copyTuple = async (row: { subject: string; tool: string; server: string }) => {
    // OpenFGA-shaped triple: "server:<name>#tool:<tool>@<subject>".
    const tuple = `server:${row.server}#tool:${row.tool}@${row.subject}`;
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard) {
        await navigator.clipboard.writeText(tuple);
        toast.success("Tuple copied to clipboard", {
          description: tuple,
        });
      } else {
        toast.info(tuple);
      }
    } catch (cause) {
      toast.error("Could not copy", {
        description: cause instanceof Error ? cause.message : String(cause),
      });
    }
  };

  return (
    <Card className="overflow-hidden">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Subject</TableHead>
            <TableHead>Tool</TableHead>
            <TableHead>Server</TableHead>
            <TableHead className="w-[8rem]">Grant</TableHead>
            <TableHead className="w-[6rem] text-right">Actions</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {isLoading ? (
            <TableRow>
              <TableCell colSpan={5} className="text-muted-foreground">
                Loading bindings&hellip;
              </TableCell>
            </TableRow>
          ) : isEmpty ? (
            <TableRow>
              <TableCell colSpan={5} className="text-muted-foreground">
                <div className="flex items-center gap-2">
                  <Lock className="h-4 w-4" />
                  No consent bindings yet. Bindings authored via the
                  policy plane will appear here as soon as the{" "}
                  <span className="font-mono">mcp_bindings()</span> iterator
                  is implemented.
                </div>
              </TableCell>
            </TableRow>
          ) : rows.length === 0 ? (
            <TableRow>
              <TableCell colSpan={5} className="text-muted-foreground">
                No rows match your filters.
              </TableCell>
            </TableRow>
          ) : (
            rows.map((row, i) => (
              <TableRow key={`${row.subject}:${row.tool}:${row.server}:${i}`}>
                <TableCell className="font-mono text-xs">{row.subject}</TableCell>
                <TableCell className="font-mono text-xs">{row.tool}</TableCell>
                <TableCell className="font-mono text-xs">{row.server}</TableCell>
                <TableCell>
                  {row.granted ? (
                    <Badge variant="secondary" className="gap-1">
                      <ShieldCheck className="h-3 w-3" />
                      allow
                    </Badge>
                  ) : (
                    <Badge variant="destructive" className="gap-1">
                      <ShieldOff className="h-3 w-3" />
                      deny
                    </Badge>
                  )}
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => copyTuple(row)}
                    title="Copy OpenFGA-shaped tuple"
                  >
                    <Copy className="h-3.5 w-3.5" />
                  </Button>
                </TableCell>
              </TableRow>
            ))
          )}
        </TableBody>
      </Table>
    </Card>
  );
}
