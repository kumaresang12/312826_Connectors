/**
 * Route: /waves/$id — page 8.2 of the console (Batch C4).
 *
 * Wiring plan reference: docs/web-console/UI.md row 8.2 and Batch C4 plan
 * block ("C4.5"). Sibling to `waves.tsx` (list, 8.1); shares
 * the graduation-decision dialogs in
 * `components/graduation-dialogs.tsx` (8.3).
 *
 * Server endpoints:
 *   - GET  /v1/waves/{id}                      → useWave
 *   - POST /v1/graduation/{id}/apply|reject|rollback → the three
 *     decision mutations (`useApplyGraduation`,
 *     `useRejectGraduation`, `useRollbackGraduation`)
 *   - GET  /v1/graduation/by-package/{package} → useGraduationByPackage
 *     (right rail: sibling records under the same package)
 *
 * The action set depends on the record's current state:
 *   - PROPOSED    → Approve  or Reject
 *   - APPROVED    → Rollback
 *   - REJECTED    → (no forward action; can re-propose from CLI)
 *   - ROLLED_BACK → (terminal for this record)
 *
 * We use the shared dialogs which take a `GraduationRecord`. The
 * wave detail endpoint returns a `WaveSummary` (a subset with an
 * added `tenant_count`); the two shapes share every field the
 * dialogs actually read, so we adapt without a round-trip to the
 * graduation router.
 */

import { createFileRoute, Link, useParams } from "@tanstack/react-router";
import { ArrowLeft, Layers3, RefreshCw, Users } from "lucide-react";
import { useState } from "react";

import {
  ApplyGraduationDialog,
  RejectGraduationDialog,
  RollbackGraduationDialog,
} from "@/components/graduation-dialogs";
import { PageHeader } from "@/components/page-header";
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
import {
  useApplyGraduation,
  useGraduationByPackage,
  useRejectGraduation,
  useRollbackGraduation,
  useWave,
} from "@/lib/api/hooks";
import type { GraduationRecord, WaveSummary } from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/waves/$id")({
  head: () => ({
    meta: [{ title: "Wave · plumbr" }],
  }),
  component: WaveDetailPage,
});

function stateTone(v: string): string {
  switch (v.toUpperCase()) {
    case "APPROVED":
      return "border-success/40 bg-success/10 text-success";
    case "PROPOSED":
      return "border-brand/40 bg-brand-soft text-brand";
    case "REJECTED":
      return "border-destructive/40 bg-destructive/10 text-destructive";
    case "ROLLED_BACK":
      return "border-warning/40 bg-warning/10 text-warning";
    default:
      return "border-border bg-muted text-muted-foreground";
  }
}

/** Adapt a WaveSummary to the subset of GraduationRecord the shared
 *  dialogs actually read. Fields the dialogs don't touch
 *  (`scorecard_hash`, `blast_radius_review_uri`, `decided_at`) are
 *  filled with server-consistent defaults. */
function toGraduationRecord(w: WaveSummary): GraduationRecord {
  return {
    id: w.id,
    package: w.package,
    capability: w.capability,
    version: w.version,
    target_wave: w.target_wave,
    state: w.state,
    scorecard_hash: w.scorecard_hash,
    reviewer: w.reviewer ?? null,
    blast_radius_review_uri: null,
    ring: w.ring ?? null,
    reasons: w.reasons,
    proposed_at: w.proposed_at,
    decided_at: w.decided_at ?? null,
  };
}

function WaveDetailPage() {
  const { id } = useParams({ from: "/waves/$id" });
  const waveQ = useWave(id);
  const applyM = useApplyGraduation();
  const rejectM = useRejectGraduation();
  const rollbackM = useRollbackGraduation();

  const [approveOpen, setApproveOpen] = useState(false);
  const [rejectOpen, setRejectOpen] = useState(false);
  const [rollbackOpen, setRollbackOpen] = useState(false);

  if (waveQ.isPending) {
    return (
      <div className="mx-auto max-w-5xl space-y-6 p-6 lg:p-8">
        <div className="text-sm text-muted-foreground">Loading wave&hellip;</div>
      </div>
    );
  }
  if (waveQ.isError || !waveQ.data) {
    return (
      <div className="mx-auto max-w-5xl space-y-6 p-6 lg:p-8">
        <Link
          to="/waves"
          className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-4 w-4" /> Back to waves
        </Link>
        <Alert variant="destructive">
          <AlertTitle>Failed to load wave</AlertTitle>
          <AlertDescription>
            {waveQ.error?.message ??
              "The record was not found or the endpoint returned an error."}
          </AlertDescription>
        </Alert>
      </div>
    );
  }

  const w = waveQ.data;
  const record = toGraduationRecord(w);
  const state = w.state.toUpperCase();
  const canApply = state === "PROPOSED";
  const canReject = state === "PROPOSED";
  const canRollback = state === "APPROVED";

  return (
    <div className="mx-auto max-w-5xl space-y-6 p-6 lg:p-8">
      <Link
        to="/waves"
        className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="h-4 w-4" /> Back to waves
      </Link>

      <PageHeader
        eyebrow="Governance"
        title={`${w.package} / ${w.capability}`}
        description={
          <span className="inline-flex items-center gap-1.5">
            <Layers3 className="h-3.5 w-3.5 text-brand" />
            Version{" "}
            <code className="rounded bg-muted px-1 text-[11px]">
              {w.version}
            </code>{" "}
            targeting wave{" "}
            <Badge variant="outline" className="font-mono">
              {w.target_wave}
            </Badge>
          </span>
        }
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => waveQ.refetch()}
              disabled={waveQ.isFetching}
            >
              <RefreshCw
                className={
                  waveQ.isFetching
                    ? "mr-2 h-4 w-4 animate-spin"
                    : "mr-2 h-4 w-4"
                }
              />
              Refresh
            </Button>
            {canApply && (
              <Button size="sm" onClick={() => setApproveOpen(true)}>
                Approve
              </Button>
            )}
            {canReject && (
              <Button
                variant="destructive"
                size="sm"
                onClick={() => setRejectOpen(true)}
              >
                Reject
              </Button>
            )}
            {canRollback && (
              <Button
                variant="destructive"
                size="sm"
                onClick={() => setRollbackOpen(true)}
              >
                Roll back
              </Button>
            )}
          </div>
        }
      />

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            State
            <Badge variant="outline" className={stateTone(w.state)}>
              {w.state}
            </Badge>
          </CardTitle>
          <CardDescription>
            Reviewer: {w.reviewer ?? "—"} · Ring: {w.ring ?? "—"} · Proposed{" "}
            {formatRelative(w.proposed_at)}
            {w.decided_at ? ` · Decided ${formatRelative(w.decided_at)}` : ""}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          <div className="flex items-center gap-2">
            <Users className="h-3.5 w-3.5 text-muted-foreground" />
            <span className="text-muted-foreground">
              Tenants pinned to this wave:
            </span>
            <span className="font-medium">{w.tenant_count}</span>
          </div>

          <div>
            <div className="mb-1 text-xs uppercase tracking-wider text-muted-foreground">
              Scorecard hash
            </div>
            <code className="block rounded bg-muted px-2 py-1 font-mono text-xs">
              {w.scorecard_hash}
            </code>
          </div>

          <div>
            <div className="mb-1 text-xs uppercase tracking-wider text-muted-foreground">
              Reasons
            </div>
            {w.reasons.length === 0 ? (
              <div className="text-muted-foreground">
                No reasons recorded on this record yet.
              </div>
            ) : (
              <ul className="list-disc space-y-0.5 pl-5">
                {w.reasons.map((r, i) => (
                  <li key={i} className="font-mono text-xs">
                    {r}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </CardContent>
      </Card>

      <SiblingRecords pkg={w.package} currentId={w.id} />

      <ApplyGraduationDialog
        open={approveOpen}
        onOpenChange={setApproveOpen}
        record={record}
        mutation={applyM}
        onDone={() => waveQ.refetch()}
      />
      <RejectGraduationDialog
        open={rejectOpen}
        onOpenChange={setRejectOpen}
        record={record}
        mutation={rejectM}
        onDone={() => waveQ.refetch()}
      />
      <RollbackGraduationDialog
        open={rollbackOpen}
        onOpenChange={setRollbackOpen}
        record={record}
        mutation={rollbackM}
        onDone={() => waveQ.refetch()}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sibling records under the same package — useful context: an
// operator debating approval usually wants to see prior verdicts.
// ---------------------------------------------------------------------------

function SiblingRecords({
  pkg,
  currentId,
}: {
  pkg: string;
  currentId: string;
}) {
  const siblingsQ = useGraduationByPackage(pkg);
  const items = (siblingsQ.data ?? []).filter((r) => r.id !== currentId);

  if (siblingsQ.isPending) {
    return null;
  }
  if (siblingsQ.isError) {
    return null;
  }
  if (items.length === 0) {
    return null;
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Other records for {pkg}</CardTitle>
        <CardDescription>
          Sibling graduation records under the same package.
        </CardDescription>
      </CardHeader>
      <CardContent className="p-0">
        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">Capability</th>
              <th className="px-4 py-2 text-left font-medium">Version</th>
              <th className="px-4 py-2 text-left font-medium">Wave</th>
              <th className="px-4 py-2 text-left font-medium">State</th>
              <th className="px-4 py-2 text-left font-medium">Proposed</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {items.map((r) => (
              <tr key={r.id} className="hover:bg-muted/30">
                <td className="px-4 py-3">
                  <Link
                    to="/waves/$id"
                    params={{ id: r.id }}
                    className="text-brand hover:underline"
                  >
                    {r.capability}
                  </Link>
                </td>
                <td className="px-4 py-3 font-mono text-xs text-muted-foreground">
                  {r.version}
                </td>
                <td className="px-4 py-3">
                  <Badge variant="outline" className="font-mono">
                    {r.target_wave}
                  </Badge>
                </td>
                <td className="px-4 py-3">
                  <Badge variant="outline" className={stateTone(r.state)}>
                    {r.state}
                  </Badge>
                </td>
                <td className="px-4 py-3 text-muted-foreground">
                  {formatRelative(r.proposed_at)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </CardContent>
    </Card>
  );
}
