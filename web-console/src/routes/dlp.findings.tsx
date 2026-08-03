/**
 * Route: /dlp/findings — page 6.2 of the console (Batch C5.10.2).
 *
 * Wiring plan reference: docs/web-console/UI.md row 6.2
 * ("DLP findings — NEW-HOOK, `dlp.findings.tsx` (new), P3") and the
 * C5.10.2 status block. Sibling route `dlp.policies.tsx` (row 6.1)
 * shipped in the previous slice under the same C5.10 umbrella.
 *
 * TanStack file routing: `dlp.findings.tsx` (dot-nested) →
 * `/dlp/findings`. Slots into the Security sidebar group beneath
 * DLP (which links to `/dlp/policies`).
 *
 * Endpoint wired (see services/control-plane-api/src/
 * control_plane_api/routers/dlp_admin.py):
 *
 *   - GET /v1/dlp/findings?tenant=&action=&profile=&since=&limit=
 *     → useDlpFindings → DlpFinding[]
 *
 * What a finding is.
 *   A recorded verdict from the DLP scanner: one row per
 *   `Action.REDACT` or `Action.REFUSE` decision (allow verdicts are
 *   accepted for shadow-mode profiles but rarely surface — the
 *   scanner suppresses them for performance). No payload is stored;
 *   the row carries only the *evidence* — tenant, profile, action,
 *   data classes matched, and a hit count. That's a deliberate
 *   privacy posture: storing the offending bytes would violate the
 *   very policy the row is documenting.
 *
 * Retention.
 *   The gateway keeps a bounded in-process ring (max 10k rows, FIFO
 *   eviction — see `DlpFindingStore.__init__(max_rows=10_000)`).
 *   Long-term retention belongs in the audit sink. That's why we
 *   describe this feed as "recent findings" rather than a browseable
 *   archive.
 *
 * UI shape (mirrors mcp.invocations.tsx — the closest existing
 * read-only-audit-feed page):
 *   - PageHeader with a Refresh action.
 *   - Filter bar with drafted-then-applied inputs (tenant, action
 *     Select, profile, since, limit). Applying the filter cycles
 *     the query key so switching filters spawns fresh cache entries
 *     instead of overwriting them.
 *   - Table one row per finding (relative time + tenant + action
 *     badge + profile + data classes + hits). Row click opens a
 *     Sheet drawer showing the full record as pretty JSON.
 *
 * The `since` field accepts an ISO-8601 timestamp or an offset like
 * `1h` / `24h` / `7d` — the client widens common shortcuts into ISO
 * before the request goes out so an operator doesn't have to hand-
 * type a full timestamp for "last day".
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  Filter,
  RefreshCw,
  Search,
  ShieldAlert,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useDlpFindings, type DlpFindingsFilter } from "@/lib/api/hooks";
import type { DlpFinding } from "@/lib/api/schemas";
import { formatAbsolute, formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/dlp/findings")({
  head: () => ({
    meta: [
      { title: "DLP findings · plumbr" },
      {
        name: "description",
        content:
          "Recent DLP redact/refuse verdicts recorded by the scanner. Bounded ring, newest first.",
      },
    ],
  }),
  component: DlpFindingsPage,
});

// Reuses the same tone tokens as dlp.policies.tsx so the action
// badge is visually consistent across the DLP surface.
const ACTION_TONE: Record<string, string> = {
  allow: "bg-success/10 text-success border-success/20",
  redact: "bg-warning/10 text-warning border-warning/20",
  refuse: "bg-destructive/10 text-destructive border-destructive/20",
};

const ACTION_OPTIONS = ["allow", "redact", "refuse"] as const;

// Sentinel so the Select can render an "All" option — Radix Select
// forbids `""` as a value, so we use a placeholder and unwrap it on
// apply.
const ALL_ACTIONS = "__all__";


// ---------------------------------------------------------------------------
// `since` shorthand parser
// ---------------------------------------------------------------------------

// Widens `1h` / `24h` / `7d` / `30d` (and plain digits interpreted as
// hours) into ISO-8601 relative to `now`. A full ISO string passes
// through unchanged. Returns `null` when the input is unparseable so
// the caller can surface a field error.
function parseSince(raw: string, now = new Date()): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  // ISO passthrough: naive check — if it parses as a Date and is
  // >= 1970, trust the browser's parser.
  if (/^\d{4}-\d{2}-\d{2}/.test(trimmed)) {
    const d = new Date(trimmed);
    if (!Number.isNaN(d.getTime())) return d.toISOString();
    return null;
  }
  const m = /^(\d+)\s*([hdm]?)$/i.exec(trimmed);
  if (!m) return null;
  const n = Number(m[1]);
  if (!Number.isFinite(n) || n <= 0) return null;
  const unit = (m[2] || "h").toLowerCase();
  const ms = { m: 60_000, h: 3_600_000, d: 86_400_000 }[unit] ?? 3_600_000;
  return new Date(now.getTime() - n * ms).toISOString();
}

// ---------------------------------------------------------------------------
// Page component
// ---------------------------------------------------------------------------

function DlpFindingsPage() {
  // Draft state (uncontrolled inputs) — separated from applied state
  // so typing doesn't fire a request on every keystroke.
  const [draftTenant, setDraftTenant] = useState("");
  const [draftAction, setDraftAction] = useState<string>(ALL_ACTIONS);
  const [draftProfile, setDraftProfile] = useState("");
  const [draftSince, setDraftSince] = useState("");
  const [draftLimit, setDraftLimit] = useState("100");
  const [sinceError, setSinceError] = useState<string | null>(null);

  // Applied filter — what the hook actually sees. `undefined` for
  // an empty filter (so the query key is just `["dlp", "findings"]`
  // rather than `["dlp", "findings", {}]`).
  const [filter, setFilter] = useState<DlpFindingsFilter | undefined>(
    undefined,
  );
  const [viewing, setViewing] = useState<DlpFinding | null>(null);

  const findings = useDlpFindings(filter);

  const applyFilter = () => {
    setSinceError(null);
    const next: DlpFindingsFilter = {};

    const t = draftTenant.trim();
    if (t) next.tenant = t;

    if (draftAction !== ALL_ACTIONS) next.action = draftAction;

    const p = draftProfile.trim();
    if (p) next.profile = p;

    const s = draftSince.trim();
    if (s) {
      const iso = parseSince(s);
      if (iso === null) {
        setSinceError(
          "Could not parse — use ISO-8601 (2024-01-01T00:00Z) or a shorthand like 1h / 24h / 7d.",
        );
        return;
      }
      next.since = iso;
    }

    const lim = Number(draftLimit);
    if (Number.isFinite(lim) && lim > 0 && lim !== 100) {
      next.limit = Math.min(500, Math.max(1, Math.floor(lim)));
    }

    setFilter(Object.keys(next).length > 0 ? next : undefined);
  };

  const clearFilter = () => {
    setDraftTenant("");
    setDraftAction(ALL_ACTIONS);
    setDraftProfile("");
    setDraftSince("");
    setDraftLimit("100");
    setSinceError(null);
    setFilter(undefined);
  };

  const activeCount = filter ? Object.keys(filter).length : 0;

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Security"
        title="DLP findings"
        description="Recent redact / refuse verdicts recorded by the scanner. Bounded ring on the gateway — newest first."
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => findings.refetch()}
            disabled={findings.isFetching}
          >
            <RefreshCw
              className={cn(
                "mr-2 h-4 w-4",
                findings.isFetching && "animate-spin",
              )}
            />
            Refresh
          </Button>
        }
      />

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-medium">
              <Filter className="h-4 w-4 text-muted-foreground" />
              Filters
              {activeCount > 0 ? (
                <Badge variant="outline" className="text-xs">
                  {activeCount} active
                </Badge>
              ) : null}
            </div>
            {activeCount > 0 ? (
              <Button variant="ghost" size="sm" onClick={clearFilter}>
                <X className="mr-1.5 h-3.5 w-3.5" />
                Clear
              </Button>
            ) : null}
          </div>
        </CardHeader>
        <CardContent className="pt-0">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-5">
            <div className="space-y-1">
              <Label htmlFor="f-tenant" className="text-xs">
                Tenant
              </Label>
              <Input
                id="f-tenant"
                value={draftTenant}
                onChange={(e) => setDraftTenant(e.target.value)}
                placeholder="e.g. acme"
                className="h-9"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="f-action" className="text-xs">
                Action
              </Label>
              <Select value={draftAction} onValueChange={setDraftAction}>
                <SelectTrigger id="f-action" className="h-9">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL_ACTIONS}>All</SelectItem>
                  {ACTION_OPTIONS.map((a) => (
                    <SelectItem key={a} value={a}>
                      <span className="font-mono text-xs">{a}</span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="f-profile" className="text-xs">
                Profile
              </Label>
              <Input
                id="f-profile"
                value={draftProfile}
                onChange={(e) => setDraftProfile(e.target.value)}
                placeholder="e.g. pii-redact"
                className="h-9 font-mono text-xs"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="f-since" className="text-xs">
                Since
              </Label>
              <Input
                id="f-since"
                value={draftSince}
                onChange={(e) => setDraftSince(e.target.value)}
                placeholder="24h, 7d, or ISO"
                className="h-9"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="f-limit" className="text-xs">
                Limit
              </Label>
              <Input
                id="f-limit"
                type="number"
                min={1}
                max={500}
                value={draftLimit}
                onChange={(e) => setDraftLimit(e.target.value)}
                className="h-9 tabular-nums"
              />
            </div>
          </div>
          {sinceError ? (
            <Alert variant="destructive" className="mt-3">
              <AlertDescription>{sinceError}</AlertDescription>
            </Alert>
          ) : null}
          <div className="mt-4 flex justify-end">
            <Button size="sm" onClick={applyFilter}>
              <Search className="mr-1.5 h-3.5 w-3.5" />
              Apply
            </Button>
          </div>
        </CardContent>
      </Card>

      {findings.isError ? (
        <Alert variant="destructive">
          <AlertTitle>Could not load findings</AlertTitle>
          <AlertDescription>
            {findings.error?.detail ?? findings.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      ) : null}

      <FindingsTable
        findings={findings.data}
        isLoading={findings.isLoading}
        onSelect={setViewing}
      />

      <FindingDrawer
        finding={viewing}
        onOpenChange={(o) => !o && setViewing(null)}
      />
    </div>
  );
}


// ---------------------------------------------------------------------------
// Findings table
// ---------------------------------------------------------------------------

interface FindingsTableProps {
  findings: DlpFinding[] | undefined;
  isLoading: boolean;
  onSelect: (finding: DlpFinding) => void;
}

function FindingsTable({ findings, isLoading, onSelect }: FindingsTableProps) {
  if (isLoading) {
    return (
      <Card>
        <CardContent className="py-12 text-center text-sm text-muted-foreground">
          Loading findings…
        </CardContent>
      </Card>
    );
  }

  if (!findings || findings.length === 0) {
    return (
      <Card>
        <CardContent className="py-12 text-center">
          <ShieldAlert className="mx-auto mb-3 h-8 w-8 text-muted-foreground/40" />
          <div className="text-sm font-medium">No findings match this filter</div>
          <div className="mt-1 text-xs text-muted-foreground">
            The scanner records one row per redact / refuse verdict. If this feed
            is empty, the DLP service either hasn't been called yet or is
            configured to allow every hit.
          </div>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardContent className="p-0">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>When</TableHead>
              <TableHead>Tenant</TableHead>
              <TableHead>Action</TableHead>
              <TableHead>Profile</TableHead>
              <TableHead>Data classes</TableHead>
              <TableHead className="text-right">Hits</TableHead>
              <TableHead>Run</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {findings.map((f) => (
              <TableRow
                key={f.id}
                className="cursor-pointer"
                onClick={() => onSelect(f)}
              >
                <TableCell
                  className="text-xs text-muted-foreground"
                  title={formatAbsolute(f.at)}
                >
                  {formatRelative(f.at)}
                </TableCell>
                <TableCell className="font-mono text-xs">
                  {f.tenant ?? (
                    <span className="italic text-muted-foreground">—</span>
                  )}
                </TableCell>
                <TableCell>
                  <Badge
                    variant="outline"
                    className={cn(
                      "font-mono text-xs",
                      ACTION_TONE[f.action] ?? "",
                    )}
                  >
                    {f.action}
                  </Badge>
                </TableCell>
                <TableCell className="font-mono text-xs">{f.profile}</TableCell>
                <TableCell className="max-w-md">
                  {f.data_classes.length === 0 ? (
                    <span className="italic text-muted-foreground">—</span>
                  ) : (
                    <div className="flex flex-wrap gap-1">
                      {f.data_classes.slice(0, 4).map((dc) => (
                        <Badge
                          key={dc}
                          variant="outline"
                          className="font-mono text-[10px]"
                        >
                          {dc}
                        </Badge>
                      ))}
                      {f.data_classes.length > 4 ? (
                        <span className="text-xs text-muted-foreground">
                          +{f.data_classes.length - 4}
                        </span>
                      ) : null}
                    </div>
                  )}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {f.hits_count}
                </TableCell>
                <TableCell className="font-mono text-xs text-muted-foreground">
                  {f.run_id ? (
                    f.run_id.slice(0, 8)
                  ) : (
                    <span className="italic">—</span>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Finding detail drawer (pretty JSON)
// ---------------------------------------------------------------------------

interface FindingDrawerProps {
  finding: DlpFinding | null;
  onOpenChange: (open: boolean) => void;
}

function FindingDrawer({ finding, onOpenChange }: FindingDrawerProps) {
  const pretty = useMemo(
    () => (finding ? JSON.stringify(finding, null, 2) : ""),
    [finding],
  );

  if (!finding) return null;

  return (
    <Sheet open={finding !== null} onOpenChange={onOpenChange}>
      <SheetContent className="w-full sm:max-w-2xl">
        <SheetTitle className="flex items-center gap-2">
          <ShieldAlert className="h-5 w-5 text-brand" />
          Finding
          <Badge
            variant="outline"
            className={cn(
              "ml-2 font-mono text-xs",
              ACTION_TONE[finding.action] ?? "",
            )}
          >
            {finding.action}
          </Badge>
        </SheetTitle>
        <SheetDescription>
          <span className="font-mono text-xs">{finding.id}</span> ·{" "}
          {formatAbsolute(finding.at)}
        </SheetDescription>

        <div className="mt-6 space-y-3">
          <div className="grid grid-cols-2 gap-3 text-xs">
            <div>
              <div className="text-muted-foreground">Tenant</div>
              <div className="font-mono">
                {finding.tenant ?? (
                  <span className="italic text-muted-foreground">—</span>
                )}
              </div>
            </div>
            <div>
              <div className="text-muted-foreground">Profile</div>
              <div className="font-mono">{finding.profile}</div>
            </div>
            <div>
              <div className="text-muted-foreground">Hits</div>
              <div className="tabular-nums">{finding.hits_count}</div>
            </div>
            <div>
              <div className="text-muted-foreground">Run</div>
              <div className="font-mono">
                {finding.run_id ?? (
                  <span className="italic text-muted-foreground">—</span>
                )}
              </div>
            </div>
          </div>

          <div>
            <div className="mb-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Data classes ({finding.data_classes.length})
            </div>
            {finding.data_classes.length === 0 ? (
              <p className="text-xs text-muted-foreground italic">
                No data classes recorded.
              </p>
            ) : (
              <div className="flex flex-wrap gap-1">
                {finding.data_classes.map((dc) => (
                  <Badge
                    key={dc}
                    variant="outline"
                    className="font-mono text-xs"
                  >
                    {dc}
                  </Badge>
                ))}
              </div>
            )}
          </div>

          <div>
            <div className="mb-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Raw
            </div>
            <pre className="max-h-96 overflow-auto rounded-md border bg-muted/30 p-3 text-xs">
              {pretty}
            </pre>
          </div>
        </div>
      </SheetContent>
    </Sheet>
  );
}
