/**
 * Route: /quarantine — page 6.4 of the console (Batch C5.10.4).
 *
 * Wiring plan reference: docs/web-console/UI.md row 6.4
 * ("Quarantine browser — NEW-HOOK, `quarantine.tsx` (new), P3") and
 * the C5.10.4 status block. Final slice of the C5.10 umbrella
 * (DLP + residency + quarantine) — closes C5 entirely.
 *
 * TanStack file routing: `quarantine.tsx` → `/quarantine`.
 *
 * Endpoints wired (see services/control-plane-api/src/
 * control_plane_api/routers/quarantine.py):
 *
 *   - GET  /v1/quarantine?tenant=&source=&state=&limit=
 *     → useQuarantine
 *   - GET  /v1/quarantine/{id}
 *     → useQuarantineEntry (unused today — drawer reads from list row)
 *   - POST /v1/quarantine/{id}:release  {actor, note?}
 *     → useReleaseQuarantine
 *   - POST /v1/quarantine/{id}:purge    {actor, note?}
 *     → usePurgeQuarantine
 *
 * What quarantine is.
 *   A bucket of records the DLP / DLQ / scanner services parked
 *   instead of dispatching. Each row carries only the *evidence*:
 *   tenant, run_id, connector, reason, matched data classes, and a
 *   `sha256:<hex>` digest of the redacted-out payload. The offending
 *   bytes were never stored — the digest lets an operator correlate
 *   a row with a specific event elsewhere in the audit trail
 *   without exposing anything sensitive.
 *
 *   Two terminal states beyond `quarantined`:
 *     • `released` — audit trail preserved, the record can flow again.
 *     • `purged`   — sealed as un-releasable. Row is NOT deleted; the
 *                    metadata is retained so an auditor can still
 *                    enumerate purge history.
 *
 *   Repeating a transition on an already-terminal row returns 409
 *   (quarantine.py:transition). The UI hides the Release / Purge
 *   buttons for terminal rows so operators never see a button whose
 *   only outcome is 409.
 *
 * UI shape (mirrors dlp.findings.tsx — read-mostly feed with
 * action drawers instead of edit dialogs):
 *   - PageHeader with a Refresh action.
 *   - Filter bar with drafted-then-applied inputs (tenant, source
 *     Select, state Select, limit).
 *   - Table one row per entry (relative time, tenant, source, state
 *     badge, reason, digest preview, actions).
 *   - Row click opens a detail Sheet drawer showing the full record
 *     + release/purge action buttons (hidden for terminal rows).
 *   - Release / Purge open AlertDialogs asking for actor + note.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  Filter,
  RefreshCw,
  RotateCw,
  Search,
  Skull,
  Trash2,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
import { Textarea } from "@/components/ui/textarea";
import {
  usePurgeQuarantine,
  useQuarantine,
  useReleaseQuarantine,
  type QuarantineFilter,
} from "@/lib/api/hooks";
import type { QuarantineEntry } from "@/lib/api/schemas";
import { formatAbsolute, formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/quarantine")({
  head: () => ({
    meta: [
      { title: "Quarantine · plumbr" },
      {
        name: "description",
        content:
          "Records the DLP / DLQ / scanner services parked instead of dispatching. Release or purge with an audit trail.",
      },
    ],
  }),
  component: QuarantinePage,
});

const STATE_TONE: Record<string, string> = {
  quarantined: "bg-warning/10 text-warning border-warning/20",
  released: "bg-success/10 text-success border-success/20",
  purged: "bg-destructive/10 text-destructive border-destructive/20",
};

const SOURCE_OPTIONS = ["dlp", "dlq", "scanner"] as const;
const STATE_OPTIONS = ["quarantined", "released", "purged"] as const;

const ALL = "__all__";

function digestPreview(digest: string): string {
  // digest is "sha256:<hex64>"; show sha256:xxxxxxxx…
  const m = /^(sha256:)([0-9a-f]{8})/.exec(digest);
  return m ? `${m[1]}${m[2]}…` : digest;
}


// ---------------------------------------------------------------------------
// Page component
// ---------------------------------------------------------------------------

function QuarantinePage() {
  const [draftTenant, setDraftTenant] = useState("");
  const [draftSource, setDraftSource] = useState<string>(ALL);
  const [draftState, setDraftState] = useState<string>("quarantined"); // most common view
  const [draftLimit, setDraftLimit] = useState("100");

  const [filter, setFilter] = useState<QuarantineFilter | undefined>({
    state: "quarantined",
  });
  const [viewing, setViewing] = useState<QuarantineEntry | null>(null);
  const [releasing, setReleasing] = useState<QuarantineEntry | null>(null);
  const [purging, setPurging] = useState<QuarantineEntry | null>(null);

  const entries = useQuarantine(filter);

  const applyFilter = () => {
    const next: QuarantineFilter = {};
    const t = draftTenant.trim();
    if (t) next.tenant = t;
    if (draftSource !== ALL) next.source = draftSource;
    if (draftState !== ALL) next.state = draftState;
    const lim = Number(draftLimit);
    if (Number.isFinite(lim) && lim > 0 && lim !== 100) {
      next.limit = Math.min(500, Math.max(1, Math.floor(lim)));
    }
    setFilter(Object.keys(next).length > 0 ? next : undefined);
  };

  const clearFilter = () => {
    setDraftTenant("");
    setDraftSource(ALL);
    setDraftState(ALL);
    setDraftLimit("100");
    setFilter(undefined);
  };

  const activeCount = filter ? Object.keys(filter).length : 0;

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Security"
        title="Quarantine"
        description="Records the DLP / DLQ / scanner services parked instead of dispatching. Release to allow flow, purge to seal as un-releasable."
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => entries.refetch()}
            disabled={entries.isFetching}
          >
            <RefreshCw
              className={cn(
                "mr-2 h-4 w-4",
                entries.isFetching && "animate-spin",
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
          <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
            <div className="space-y-1">
              <Label htmlFor="q-tenant" className="text-xs">
                Tenant
              </Label>
              <Input
                id="q-tenant"
                value={draftTenant}
                onChange={(e) => setDraftTenant(e.target.value)}
                placeholder="e.g. acme"
                className="h-9"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="q-source" className="text-xs">
                Source
              </Label>
              <Select value={draftSource} onValueChange={setDraftSource}>
                <SelectTrigger id="q-source" className="h-9">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL}>All</SelectItem>
                  {SOURCE_OPTIONS.map((s) => (
                    <SelectItem key={s} value={s}>
                      <span className="font-mono text-xs">{s}</span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="q-state" className="text-xs">
                State
              </Label>
              <Select value={draftState} onValueChange={setDraftState}>
                <SelectTrigger id="q-state" className="h-9">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL}>All</SelectItem>
                  {STATE_OPTIONS.map((s) => (
                    <SelectItem key={s} value={s}>
                      <span className="font-mono text-xs">{s}</span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="q-limit" className="text-xs">
                Limit
              </Label>
              <Input
                id="q-limit"
                type="number"
                min={1}
                max={500}
                value={draftLimit}
                onChange={(e) => setDraftLimit(e.target.value)}
                className="h-9 tabular-nums"
              />
            </div>
          </div>
          <div className="mt-4 flex justify-end">
            <Button size="sm" onClick={applyFilter}>
              <Search className="mr-1.5 h-3.5 w-3.5" />
              Apply
            </Button>
          </div>
        </CardContent>
      </Card>

      {entries.isError ? (
        <Alert variant="destructive">
          <AlertTitle>Could not load quarantine</AlertTitle>
          <AlertDescription>
            {entries.error?.detail ?? entries.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      ) : null}

      <QuarantineTable
        entries={entries.data}
        isLoading={entries.isLoading}
        onSelect={setViewing}
        onRelease={setReleasing}
        onPurge={setPurging}
      />

      <EntryDrawer
        entry={viewing}
        onOpenChange={(o) => !o && setViewing(null)}
        onRelease={() => {
          if (viewing) {
            setReleasing(viewing);
            setViewing(null);
          }
        }}
        onPurge={() => {
          if (viewing) {
            setPurging(viewing);
            setViewing(null);
          }
        }}
      />

      <ReleaseDialog
        entry={releasing}
        onOpenChange={(o) => !o && setReleasing(null)}
      />
      <PurgeDialog
        entry={purging}
        onOpenChange={(o) => !o && setPurging(null)}
      />
    </div>
  );
}


// ---------------------------------------------------------------------------
// Table
// ---------------------------------------------------------------------------

interface QuarantineTableProps {
  entries: QuarantineEntry[] | undefined;
  isLoading: boolean;
  onSelect: (entry: QuarantineEntry) => void;
  onRelease: (entry: QuarantineEntry) => void;
  onPurge: (entry: QuarantineEntry) => void;
}

function QuarantineTable({
  entries,
  isLoading,
  onSelect,
  onRelease,
  onPurge,
}: QuarantineTableProps) {
  if (isLoading) {
    return (
      <Card>
        <CardContent className="py-12 text-center text-sm text-muted-foreground">
          Loading quarantine entries…
        </CardContent>
      </Card>
    );
  }

  if (!entries || entries.length === 0) {
    return (
      <Card>
        <CardContent className="py-12 text-center">
          <Skull className="mx-auto mb-3 h-8 w-8 text-muted-foreground/40" />
          <div className="text-sm font-medium">No entries match this filter</div>
          <div className="mt-1 text-xs text-muted-foreground">
            The DLP / DLQ / scanner services push rows here as they park
            records. An empty feed means either everything is flowing or the
            services haven't been called yet.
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
              <TableHead>Source</TableHead>
              <TableHead>State</TableHead>
              <TableHead>Reason</TableHead>
              <TableHead>Digest</TableHead>
              <TableHead className="w-24 text-right">Actions</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {entries.map((e) => {
              const isTerminal = e.state !== "quarantined";
              return (
                <TableRow
                  key={e.id}
                  className="cursor-pointer"
                  onClick={() => onSelect(e)}
                >
                  <TableCell
                    className="text-xs text-muted-foreground"
                    title={formatAbsolute(e.at)}
                  >
                    {formatRelative(e.at)}
                  </TableCell>
                  <TableCell className="font-mono text-xs">
                    {e.tenant ?? (
                      <span className="italic text-muted-foreground">—</span>
                    )}
                  </TableCell>
                  <TableCell>
                    <Badge variant="outline" className="font-mono text-xs">
                      {e.source}
                    </Badge>
                  </TableCell>
                  <TableCell>
                    <Badge
                      variant="outline"
                      className={cn(
                        "font-mono text-xs",
                        STATE_TONE[e.state] ?? "",
                      )}
                    >
                      {e.state}
                    </Badge>
                  </TableCell>
                  <TableCell className="max-w-md truncate text-sm">
                    {e.reason}
                  </TableCell>
                  <TableCell className="font-mono text-[10px] text-muted-foreground">
                    {digestPreview(e.digest)}
                  </TableCell>
                  <TableCell
                    className="text-right"
                    onClick={(ev) => ev.stopPropagation()}
                  >
                    {isTerminal ? (
                      <span className="text-[10px] italic text-muted-foreground">
                        terminal
                      </span>
                    ) : (
                      <>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => onRelease(e)}
                          aria-label="Release"
                          title="Release"
                        >
                          <RotateCw className="h-4 w-4 text-success" />
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => onPurge(e)}
                          aria-label="Purge"
                          title="Purge"
                        >
                          <Trash2 className="h-4 w-4 text-destructive" />
                        </Button>
                      </>
                    )}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}


// ---------------------------------------------------------------------------
// Detail drawer
// ---------------------------------------------------------------------------

interface EntryDrawerProps {
  entry: QuarantineEntry | null;
  onOpenChange: (open: boolean) => void;
  onRelease: () => void;
  onPurge: () => void;
}

function EntryDrawer({
  entry,
  onOpenChange,
  onRelease,
  onPurge,
}: EntryDrawerProps) {
  if (!entry) return null;
  const isTerminal = entry.state !== "quarantined";

  return (
    <Sheet open={entry !== null} onOpenChange={onOpenChange}>
      <SheetContent className="w-full sm:max-w-2xl">
        <SheetTitle className="flex items-center gap-2">
          <Skull className="h-5 w-5 text-brand" />
          Quarantined record
          <Badge
            variant="outline"
            className={cn(
              "ml-2 font-mono text-xs",
              STATE_TONE[entry.state] ?? "",
            )}
          >
            {entry.state}
          </Badge>
        </SheetTitle>
        <SheetDescription>
          <span className="font-mono text-xs">{entry.id}</span> ·{" "}
          {formatAbsolute(entry.at)}
        </SheetDescription>

        <div className="mt-6 space-y-4">
          <div className="grid grid-cols-2 gap-3 text-xs">
            <div>
              <div className="text-muted-foreground">Source</div>
              <div className="font-mono">{entry.source}</div>
            </div>
            <div>
              <div className="text-muted-foreground">Tenant</div>
              <div className="font-mono">
                {entry.tenant ?? (
                  <span className="italic text-muted-foreground">—</span>
                )}
              </div>
            </div>
            <div>
              <div className="text-muted-foreground">Connector</div>
              <div className="font-mono">
                {entry.connector ?? (
                  <span className="italic text-muted-foreground">—</span>
                )}
              </div>
            </div>
            <div>
              <div className="text-muted-foreground">Run</div>
              <div className="font-mono">
                {entry.run_id ?? (
                  <span className="italic text-muted-foreground">—</span>
                )}
              </div>
            </div>
          </div>

          <div>
            <div className="mb-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Reason
            </div>
            <p className="rounded-md border bg-muted/30 px-3 py-2 text-sm">
              {entry.reason}
            </p>
          </div>

          <div>
            <div className="mb-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Digest
            </div>
            <p className="break-all rounded-md border bg-muted/30 px-3 py-2 font-mono text-[10px]">
              {entry.digest}
            </p>
            <p className="mt-1 text-[10px] text-muted-foreground">
              SHA-256 of the redacted-out payload. The bytes themselves were
              never stored — this digest is the correlation key.
            </p>
          </div>

          {entry.data_classes.length > 0 ? (
            <div>
              <div className="mb-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">
                Data classes ({entry.data_classes.length})
              </div>
              <div className="flex flex-wrap gap-1">
                {entry.data_classes.map((dc) => (
                  <Badge
                    key={dc}
                    variant="outline"
                    className="font-mono text-xs"
                  >
                    {dc}
                  </Badge>
                ))}
              </div>
            </div>
          ) : null}

          {entry.released_at || entry.purged_at ? (
            <div className="rounded-md border bg-muted/30 p-3 text-xs">
              <div className="mb-1 font-medium uppercase tracking-wide text-muted-foreground">
                Transition
              </div>
              {entry.released_at ? (
                <div>
                  Released by{" "}
                  <span className="font-mono">{entry.released_by ?? "—"}</span>{" "}
                  <span
                    className="text-muted-foreground"
                    title={formatAbsolute(entry.released_at)}
                  >
                    {formatRelative(entry.released_at)}
                  </span>
                </div>
              ) : null}
              {entry.purged_at ? (
                <div>
                  Purged by{" "}
                  <span className="font-mono">{entry.purged_by ?? "—"}</span>{" "}
                  <span
                    className="text-muted-foreground"
                    title={formatAbsolute(entry.purged_at)}
                  >
                    {formatRelative(entry.purged_at)}
                  </span>
                </div>
              ) : null}
            </div>
          ) : null}

          {!isTerminal ? (
            <div className="flex justify-end gap-2 border-t pt-4">
              <Button variant="outline" size="sm" onClick={onRelease}>
                <RotateCw className="mr-1.5 h-3.5 w-3.5 text-success" />
                Release
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={onPurge}
                className="border-destructive/20 text-destructive hover:bg-destructive/10"
              >
                <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                Purge
              </Button>
            </div>
          ) : null}
        </div>
      </SheetContent>
    </Sheet>
  );
}


// ---------------------------------------------------------------------------
// Action dialogs (Release / Purge)
// ---------------------------------------------------------------------------

// Shared shape — both actions take the same body {actor, note?} and
// hit near-identical endpoints. We parametrise a single dialog
// component with the verb + destructive tone + call site.

interface ActionDialogProps {
  entry: QuarantineEntry | null;
  onOpenChange: (open: boolean) => void;
  verb: "release" | "purge";
}

function ActionDialog({ entry, onOpenChange, verb }: ActionDialogProps) {
  const [actor, setActor] = useState("");
  const [note, setNote] = useState("");
  const [fieldError, setFieldError] = useState<string | null>(null);
  const release = useReleaseQuarantine();
  const purge = usePurgeQuarantine();
  const mut = verb === "release" ? release : purge;

  // Reset on close.
  const handleOpenChange = (open: boolean) => {
    if (!open) {
      setActor("");
      setNote("");
      setFieldError(null);
    }
    onOpenChange(open);
  };

  const handleConfirm = () => {
    setFieldError(null);
    const a = actor.trim();
    if (!a) {
      setFieldError("Actor is required — record who is taking this action.");
      return;
    }
    if (a.length > 128) {
      setFieldError("Actor must be at most 128 characters.");
      return;
    }
    const n = note.trim();
    if (n.length > 1024) {
      setFieldError("Note must be at most 1024 characters.");
      return;
    }
    if (!entry) return;
    mut.mutate(
      { id: entry.id, body: { actor: a, note: n || null } },
      { onSuccess: () => handleOpenChange(false) },
    );
  };

  const destructive = verb === "purge";
  const title = destructive ? "Purge this record?" : "Release this record?";
  const description = destructive
    ? "The row is not deleted — the metadata is preserved for audit — but the state is sealed as un-releasable. There is no undo."
    : "Release the record back into normal flow. The audit trail is preserved.";

  return (
    <AlertDialog open={entry !== null} onOpenChange={handleOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription>{description}</AlertDialogDescription>
        </AlertDialogHeader>

        <div className="space-y-3">
          <div className="rounded-md border bg-muted/30 p-3 text-xs">
            <div className="text-muted-foreground">Record</div>
            <div className="mt-0.5 font-mono">{entry?.id}</div>
            <div className="mt-1 line-clamp-2 text-muted-foreground">
              {entry?.reason}
            </div>
          </div>

          <div className="space-y-2">
            <Label htmlFor="q-actor">Actor</Label>
            <Input
              id="q-actor"
              value={actor}
              onChange={(e) => setActor(e.target.value)}
              placeholder="e.g. alice@example.com"
              maxLength={128}
              required
            />
            <p className="text-xs text-muted-foreground">
              Recorded in the audit log for this transition.
            </p>
          </div>

          <div className="space-y-2">
            <Label htmlFor="q-note">
              Note <span className="text-muted-foreground">(optional)</span>
            </Label>
            <Textarea
              id="q-note"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Optional context for auditors."
              rows={2}
              maxLength={1024}
            />
          </div>

          {fieldError ? (
            <Alert variant="destructive">
              <AlertDescription>{fieldError}</AlertDescription>
            </Alert>
          ) : null}
          {mut.error ? (
            <Alert variant="destructive">
              <AlertTitle>Server rejected the request</AlertTitle>
              <AlertDescription>
                {mut.error.detail ?? mut.error.message}
              </AlertDescription>
            </Alert>
          ) : null}
        </div>

        <AlertDialogFooter>
          <AlertDialogCancel disabled={mut.isPending}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            onClick={handleConfirm}
            disabled={mut.isPending}
            className={cn(
              destructive
                ? "bg-destructive text-destructive-foreground hover:bg-destructive/90"
                : "",
            )}
          >
            {mut.isPending
              ? verb === "release"
                ? "Releasing…"
                : "Purging…"
              : verb === "release"
                ? "Release"
                : "Purge"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

function ReleaseDialog(props: {
  entry: QuarantineEntry | null;
  onOpenChange: (open: boolean) => void;
}) {
  return <ActionDialog {...props} verb="release" />;
}

function PurgeDialog(props: {
  entry: QuarantineEntry | null;
  onOpenChange: (open: boolean) => void;
}) {
  return <ActionDialog {...props} verb="purge" />;
}
