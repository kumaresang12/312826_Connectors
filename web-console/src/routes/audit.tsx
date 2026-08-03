/**
 * Route: /audit — page 5.6 of the console.
 *
 * Wiring plan reference: docs/web-console/UI.md row 5.6 and
 * docs/web-console/web-console-pages.md §5.6.
 *
 * Read-only viewer over the append-only control-plane audit log. Every
 * mutating endpoint on the control plane calls `audit.record(...)` after
 * its write succeeds (see services/control-plane-api/src/control_plane_api/
 * audit.py), so this table is the operator's single "who did what,
 * against which resource, and when" surface.
 *
 * The server contract (services/control-plane-api/src/control_plane_api/
 * routers/audit.py) is:
 *   GET /v1/audit?tenant_id=&actor=&action=&resource_type=&limit=&cursor=
 *   -> { items: AuditRecordOut[], next_cursor: string | null }
 *
 * Every filter is ANDed. Pagination is cursor-based on `at desc` — the
 * server returns the ISO-8601 timestamp of the oldest row on the current
 * page in `next_cursor`; we hand it back verbatim to fetch the next page.
 *
 * docs/web-console/web-console-pages.md §5.6 also lists "outcome" and "CSV/JSON
 * export" for the P1 shape. `outcome` isn't a first-class column on
 * `AuditRecordOut` today (it's carried inside `detail` for the endpoints
 * that emit it — see approvals/graduation), so we surface it in the JSON
 * drawer rather than making up a table column that would be null on most
 * rows. Export is deferred until the server grows a streaming CSV
 * endpoint; a client-side "download current page" would only cover the
 * 100 rows in view and mislead auditors.
 *
 * This page shares the "centered container" layout with all other C2
 * routes (mx-auto max-w-7xl space-y-6 p-6 lg:p-8 — see page-skeleton.tsx
 * and the 8c851c5 secrets.tsx fix-up).
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  ChevronLeft,
  ChevronRight,
  ClipboardList,
  Filter,
  RefreshCw,
  ScrollText,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
import { getActiveTenant } from "@/lib/api/client";
import { useAudit } from "@/lib/api/hooks";
import type { AuditRecord } from "@/lib/api/schemas";
import { formatAbsolute, formatRelative } from "@/lib/format";

export const Route = createFileRoute("/audit")({
  head: () => ({
    meta: [
      { title: "Audit \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Append-only audit log of every control-plane mutation \u2014 who, what, when, and against which resource.",
      },
    ],
  }),
  component: AuditPage,
});

// Same tenant fallback as secrets.tsx / connections_.new.tsx.
const DEFAULT_TENANT_ID = "dev";
const PAGE_SIZE = 100;

function AuditPage() {
  const tenantId = getActiveTenant() ?? DEFAULT_TENANT_ID;

  // Applied filters (what the query actually uses). Kept separate from
  // the draft filter inputs so typing in the box doesn't refetch on
  // every keystroke.
  const [applied, setApplied] = useState<{
    actor: string;
    action: string;
    resource_type: string;
  }>({ actor: "", action: "", resource_type: "" });

  // Draft inputs.
  const [actorDraft, setActorDraft] = useState("");
  const [actionDraft, setActionDraft] = useState("");
  const [resourceTypeDraft, setResourceTypeDraft] = useState("");

  // Cursor history stack — index 0 is the first page (`undefined`
  // cursor). Push `next_cursor` when advancing; pop when going back.
  // Storing the whole stack (instead of just the current cursor)
  // lets us wire a Back button without needing bidirectional pagination
  // in the server.
  const [cursorStack, setCursorStack] = useState<Array<string | undefined>>([
    undefined,
  ]);
  const currentCursor = cursorStack[cursorStack.length - 1];

  const auditQ = useAudit({
    tenant_id: tenantId,
    actor: applied.actor || undefined,
    action: applied.action || undefined,
    resource_type: applied.resource_type || undefined,
    cursor: currentCursor,
    limit: PAGE_SIZE,
  });

  const rows: AuditRecord[] = useMemo(
    () => auditQ.data?.items ?? [],
    [auditQ.data],
  );
  const nextCursor = auditQ.data?.next_cursor ?? null;

  const applyFilters = () => {
    setApplied({
      actor: actorDraft.trim(),
      action: actionDraft.trim(),
      resource_type: resourceTypeDraft.trim(),
    });
    setCursorStack([undefined]); // reset paging when filters change
  };

  const clearFilters = () => {
    setActorDraft("");
    setActionDraft("");
    setResourceTypeDraft("");
    setApplied({ actor: "", action: "", resource_type: "" });
    setCursorStack([undefined]);
  };

  const anyFilterApplied =
    applied.actor !== "" ||
    applied.action !== "" ||
    applied.resource_type !== "";

  const goNext = () => {
    if (nextCursor) {
      setCursorStack((s) => [...s, nextCursor]);
    }
  };
  const goPrev = () => {
    setCursorStack((s) => (s.length > 1 ? s.slice(0, -1) : s));
  };

  // Drawer state — clicking a row opens the JSON detail view.
  const [selected, setSelected] = useState<AuditRecord | null>(null);

  const pageIndex = cursorStack.length; // 1-based

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Security"
        title="Audit log"
        description={
          <span className="inline-flex items-center gap-1.5">
            <ScrollText className="h-3.5 w-3.5 text-brand" />
            Append-only record of every control-plane mutation &mdash; newest first.
          </span>
        }
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => auditQ.refetch()}
            disabled={auditQ.isFetching}
          >
            <RefreshCw
              className={
                auditQ.isFetching ? "mr-2 h-4 w-4 animate-spin" : "mr-2 h-4 w-4"
              }
            />
            Refresh
          </Button>
        }
      />

      <Card className="overflow-hidden">
        {/* Filter bar. All four filters ANDed on the server. */}
        <div className="border-b border-border bg-muted/20 px-4 py-3">
          <div className="mb-2 flex items-center gap-2 text-xs uppercase tracking-wider text-muted-foreground">
            <Filter className="h-3.5 w-3.5" />
            Filters
            <span className="ml-auto">
              Tenant <span className="font-mono">{tenantId}</span>
            </span>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1.5">
              <Label htmlFor="audit-actor" className="text-xs">
                Actor
              </Label>
              <Input
                id="audit-actor"
                value={actorDraft}
                onChange={(e) => setActorDraft(e.target.value)}
                placeholder="alice@example.com"
                className="font-mono"
                onKeyDown={(e) => {
                  if (e.key === "Enter") applyFilters();
                }}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="audit-action" className="text-xs">
                Action
              </Label>
              <Input
                id="audit-action"
                value={actionDraft}
                onChange={(e) => setActionDraft(e.target.value)}
                placeholder="connector.create"
                className="font-mono"
                onKeyDown={(e) => {
                  if (e.key === "Enter") applyFilters();
                }}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="audit-resource-type" className="text-xs">
                Resource type
              </Label>
              <Input
                id="audit-resource-type"
                value={resourceTypeDraft}
                onChange={(e) => setResourceTypeDraft(e.target.value)}
                placeholder="connector_instance"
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
              <th className="px-4 py-2 text-left font-medium">Action</th>
              <th className="px-4 py-2 text-left font-medium">Resource</th>
              <th className="w-16 px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((r) => (
              <AuditRow key={r.id} r={r} onOpen={() => setSelected(r)} />
            ))}
          </tbody>
        </table>

        {auditQ.isLoading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading audit entries&hellip;
          </div>
        ) : auditQ.isError ? (
          <div className="space-y-1 py-12 text-center text-sm">
            <div className="text-destructive">Failed to load audit log.</div>
            <div className="text-muted-foreground">
              {auditQ.error?.message ?? "Unknown error."}
            </div>
          </div>
        ) : rows.length === 0 ? (
          <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <ClipboardList className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {anyFilterApplied
                ? "No audit entries match the current filters."
                : "No audit entries yet. Mutations against the control plane will appear here."}
            </div>
          </div>
        ) : null}

        {/* Pagination footer. */}
        {(rows.length > 0 || cursorStack.length > 1) && (
          <div className="flex items-center justify-between gap-2 border-t border-border px-4 py-3 text-xs text-muted-foreground">
            <div>
              Page {pageIndex} &middot; showing {rows.length} entries
            </div>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={goPrev}
                disabled={cursorStack.length <= 1 || auditQ.isFetching}
              >
                <ChevronLeft className="mr-1 h-4 w-4" />
                Previous
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={goNext}
                disabled={!nextCursor || auditQ.isFetching}
              >
                Next
                <ChevronRight className="ml-1 h-4 w-4" />
              </Button>
            </div>
          </div>
        )}
      </Card>

      <AuditDetailSheet
        record={selected}
        onOpenChange={(open) => {
          if (!open) setSelected(null);
        }}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Row — one audit record. Actor and action are rendered mono because they
// tend to be dotted identifiers ("alice@example.com", "connector.create").
// The whole row is clickable so operators can drill into the JSON detail
// (which is where fields like `outcome`, `reason`, `sod_tags_evaluated`
// live for approvals rows). Clicking anywhere but the "Details" button
// still opens the drawer.
// ---------------------------------------------------------------------------

function AuditRow({ r, onOpen }: { r: AuditRecord; onOpen: () => void }) {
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
        <Badge variant="outline" className="font-mono text-[11px]">
          {r.action}
        </Badge>
      </td>
      <td className="px-4 py-3">
        <div className="text-xs">
          <span className="text-muted-foreground">{r.resource_type}</span>
          <span className="mx-1 text-muted-foreground/60">/</span>
          <span className="font-mono">
            {r.resource_id.length > 24
              ? `${r.resource_id.slice(0, 12)}\u2026${r.resource_id.slice(-8)}`
              : r.resource_id}
          </span>
        </div>
      </td>
      <td className="px-4 py-3 text-right">
        <Button
          variant="ghost"
          size="sm"
          onClick={(e) => {
            // Stop the row-level onClick from double-firing.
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
// Detail drawer — full record as pretty JSON. Deliberately verbatim: the
// `detail` payload varies per action (approvals rows include `outcome` +
// `reason`, graduation rows include the scorecard hash, etc.) and the
// audit trail is the canonical record. Rendering it as JSON keeps the
// UI stable across payload shapes and matches the spec ("JSON drawer on
// row click", docs/web-console/web-console-pages.md §5.6).
// ---------------------------------------------------------------------------

function AuditDetailSheet({
  record,
  onOpenChange,
}: {
  record: AuditRecord | null;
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
            <ScrollText className="h-4 w-4 text-brand" />
            Audit entry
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
                  Action
                </div>
                <Badge variant="outline" className="font-mono text-[11px]">
                  {record.action}
                </Badge>
              </div>
              <div>
                <div className="mb-1 uppercase tracking-wider text-muted-foreground">
                  Tenant
                </div>
                <div className="font-mono">
                  {record.tenant_id ?? (
                    <span className="text-muted-foreground">&mdash;</span>
                  )}
                </div>
              </div>
              <div className="col-span-2">
                <div className="mb-1 uppercase tracking-wider text-muted-foreground">
                  Resource
                </div>
                <div className="break-all font-mono">
                  {record.resource_type} / {record.resource_id}
                </div>
              </div>
              <div className="col-span-2">
                <div className="mb-1 uppercase tracking-wider text-muted-foreground">
                  ID
                </div>
                <div className="break-all font-mono">{record.id}</div>
              </div>
            </div>

            <div>
              <div className="mb-1 text-xs uppercase tracking-wider text-muted-foreground">
                Raw record
              </div>
              <pre className="max-h-96 overflow-auto rounded border border-border bg-muted/40 p-3 font-mono text-[11px] leading-relaxed">
                {json}
              </pre>
            </div>

            <Alert>
              <AlertTitle className="text-xs">Append-only</AlertTitle>
              <AlertDescription className="text-xs">
                Audit records are immutable. To correct or annotate an
                action, emit a follow-up audit event via the responsible
                endpoint &mdash; never redact this row.
              </AlertDescription>
            </Alert>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
