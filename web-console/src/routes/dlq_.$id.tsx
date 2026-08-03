/**
 * Route: /dlq/$id — page 7.2 of the console (Batch C3.2).
 *
 * Wiring plan reference: docs/web-console/UI.md §"Batch C3 plan" > C3.2 and
 * docs/web-console/web-console-api-plan.md row 7.2 (`GET /v1/dlq/{id}`).
 *
 * Data comes from:
 *   - GET /v1/dlq/{id}  via useDLQEntry(id) — full envelope
 *                       (request + result opaque blobs, replay
 *                       history, DLP verdicts).
 *
 * What we render:
 *   - Header with entry id + status badge + a "back to DLQ" link.
 *   - Meta row: connector / capability / received / replays.
 *   - Two JSON panels: Request (as the runtime-worker parked it)
 *     and Result (the terminal RunResult with error type/message).
 *   - Replay history panel (populated when `replayed_at` +
 *     `replay_run_id` are set) linking to /runs/$runId.
 *   - Discard trail (when `discarded_at` is set) with the
 *     operator-supplied `discard_reason`.
 *   - Action bar with Discard + Replay (C3.3 will wrap these
 *     in confirm dialogs; this slice just wires the buttons so
 *     C3.3's diff stays isolated to the dialog).
 *
 * What we deliberately do NOT render:
 *   - A "diff" view between the parked payload and the replayed
 *     one — the server does not carry that; only the new
 *     `replay_run_id` is exposed.
 *   - Inline JSON editing of the request. Manual re-crafting of
 *     poison payloads goes through a separate admin flow, not
 *     the console.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  AlertOctagon,
  AlertTriangle,
  ArrowLeft,
  Copy,
  Loader2,
} from "lucide-react";
import { toast } from "sonner";

import { PageHeader } from "@/components/page-header";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { DiscardDialog, ReplayDialog } from "@/components/dlq-dialogs";
import { useDLQEntry, useDiscardDLQ, useReplayDLQ } from "@/lib/api/hooks";
import type { DLQEntry } from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/dlq_/$id")({
  head: ({ params }) => ({
    meta: [
      { title: `DLQ ${params.id} · plumbr` },
      {
        name: "description",
        content: "One dead-lettered record: payload, error, replay history.",
      },
    ],
  }),
  component: DLQDetailPage,
});

// ---------------------------------------------------------------------------
// Local helpers (duplicated from dlq.tsx on purpose — routes stay
// self-contained until a helper is used in three+ places).
// ---------------------------------------------------------------------------

type DLQStatus = DLQEntry["status"];

const statusStyle: Record<DLQStatus, string> = {
  pending: "bg-warning/20 text-warning-foreground",
  replayed: "bg-success/15 text-success",
  discarded: "bg-muted text-muted-foreground",
};

/** Best-effort extraction of a run id from the opaque `request` blob. */
function extractRunId(e: DLQEntry): string | null {
  const req = e.request as Record<string, unknown>;
  const direct = req?.["run_id"];
  if (typeof direct === "string" && direct.length > 0) return direct;
  const nested = (req?.["envelope"] as Record<string, unknown> | undefined)?.[
    "run_id"
  ];
  if (typeof nested === "string" && nested.length > 0) return nested;
  return null;
}

function extractErrorType(e: DLQEntry): string {
  const result = e.result as Record<string, unknown>;
  const t = result?.["error_type"] ?? result?.["type"] ?? result?.["reason"];
  return typeof t === "string" && t.length > 0 ? t : "UnknownError";
}

function extractErrorMessage(e: DLQEntry): string {
  const result = e.result as Record<string, unknown>;
  const m =
    result?.["error_message"] ?? result?.["message"] ?? result?.["detail"];
  return typeof m === "string" && m.length > 0 ? m : "No message on record.";
}

function fmt(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.valueOf()) ? iso : d.toLocaleString();
}

async function copyJson(v: unknown, label: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(JSON.stringify(v, null, 2));
    toast.success(`${label} copied to clipboard`);
  } catch (err) {
    toast.error(`Could not copy ${label}`, {
      description: err instanceof Error ? err.message : String(err),
    });
  }
}

// ---------------------------------------------------------------------------
// Page.
// ---------------------------------------------------------------------------

function DLQDetailPage() {
  const { id } = Route.useParams();

  const entryQuery = useDLQEntry(id);
  const replay = useReplayDLQ();
  const discard = useDiscardDLQ();

  const entry = entryQuery.data;

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6 lg:p-8">
      <div>
        <Link
          to="/dlq"
          className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to DLQ
        </Link>
      </div>

      <PageHeader
        eyebrow="Reliability"
        title={`DLQ entry ${id}`}
        description="One dead-lettered record. Inspect the parked payload and the terminal error, then replay or discard."
      />

      {entryQuery.isLoading && (
        <div className="flex items-center gap-2 rounded-lg border border-dashed border-border/60 p-6 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading DLQ entry from the gateway…
        </div>
      )}

      {entryQuery.isError && (
        <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/5 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 text-destructive" />
          <div className="space-y-1">
            <div className="font-medium text-destructive">
              Couldn&apos;t load DLQ entry {id}.
            </div>
            <div className="text-muted-foreground">
              {entryQuery.error.detail ?? entryQuery.error.message}
            </div>
          </div>
        </div>
      )}

      {entry && (
        <>
          {/* Meta / status strip */}
          <Card className="border-border/60">
            <CardContent className="grid gap-4 p-4 sm:grid-cols-2 lg:grid-cols-4">
              <MetaCell label="Status">
                <span
                  className={cn(
                    "rounded-full px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider",
                    statusStyle[entry.status],
                  )}
                >
                  {entry.status}
                </span>
              </MetaCell>
              <MetaCell label="Connector">
                <div className="font-medium">{entry.connector}</div>
                <div className="font-mono text-[11px] text-muted-foreground">
                  {entry.capability}
                </div>
              </MetaCell>
              <MetaCell label="Received">
                <span className="font-mono text-xs">{fmt(entry.received_at)}</span>
              </MetaCell>
              <MetaCell label="Replays">
                <span className="tabular-nums">{entry.replay_count}</span>
              </MetaCell>
            </CardContent>
          </Card>

          {/* Origin run id (if we can find it) */}
          {(() => {
            const runId = extractRunId(entry);
            if (!runId) return null;
            return (
              <Card className="border-border/60">
                <CardContent className="flex items-center justify-between gap-4 p-4 text-sm">
                  <div>
                    <div className="text-xs uppercase tracking-wider text-muted-foreground">
                      Origin run
                    </div>
                    <div className="font-mono text-xs">{runId}</div>
                  </div>
                  <Link
                    to="/runs/$runId"
                    params={{ runId }}
                    className="text-xs text-brand hover:underline"
                  >
                    Open run →
                  </Link>
                </CardContent>
              </Card>
            );
          })()}

          {/* Terminal error summary */}
          <Card className="border-border/60">
            <CardContent className="space-y-1 p-4">
              <div className="text-xs uppercase tracking-wider text-muted-foreground">
                Terminal error
              </div>
              <div className="text-sm font-medium">{extractErrorType(entry)}</div>
              <div className="text-xs text-muted-foreground">
                {extractErrorMessage(entry)}
              </div>
            </CardContent>
          </Card>

          {/* Replay / discard trail */}
          {entry.status === "replayed" && entry.replayed_at && (
            <Card className="border-border/60">
              <CardContent className="space-y-1 p-4 text-sm">
                <div className="text-xs uppercase tracking-wider text-muted-foreground">
                  Replay history
                </div>
                <div>
                  Replayed at{" "}
                  <span className="font-mono text-xs">
                    {fmt(entry.replayed_at)}
                  </span>
                  {entry.replay_run_id ? (
                    <>
                      {" "}as run{" "}
                      <Link
                        to="/runs/$runId"
                        params={{ runId: entry.replay_run_id }}
                        className="font-mono text-xs text-brand hover:underline"
                      >
                        {entry.replay_run_id}
                      </Link>
                    </>
                  ) : null}
                  .
                </div>
              </CardContent>
            </Card>
          )}

          {entry.status === "discarded" && entry.discarded_at && (
            <Card className="border-border/60">
              <CardContent className="space-y-1 p-4 text-sm">
                <div className="text-xs uppercase tracking-wider text-muted-foreground">
                  Discarded
                </div>
                <div>
                  Discarded at{" "}
                  <span className="font-mono text-xs">
                    {fmt(entry.discarded_at)}
                  </span>
                  {entry.discard_reason ? (
                    <>
                      {" "}— {entry.discard_reason}
                    </>
                  ) : null}
                  .
                </div>
              </CardContent>
            </Card>
          )}

          {/* Two JSON panels */}
          <JsonPanel
            title="Request"
            description="The RunRequest envelope the runtime-worker parked."
            payload={entry.request}
          />
          <JsonPanel
            title="Result"
            description="The terminal RunResult, including error metadata."
            payload={entry.result}
          />

          {/* Action bar (only when the entry is still actionable) */}
          {entry.status === "pending" && (
            <div className="flex items-center justify-end gap-2">
              <DiscardDialog
                entry={entry}
                mutation={discard}
                size="default"
              />
              <ReplayDialog
                entry={entry}
                mutation={replay}
                size="default"
              />
            </div>
          )}

          {entry.status !== "pending" && (
            <div className="flex items-center gap-2 rounded-lg border border-dashed border-border/60 p-4 text-sm text-muted-foreground">
              <AlertOctagon className="h-4 w-4" />
              This entry has already been {entry.status}; no further action is available.
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Local building blocks.
// ---------------------------------------------------------------------------

function MetaCell({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="space-y-1">
      <div className="text-xs uppercase tracking-wider text-muted-foreground">
        {label}
      </div>
      <div className="text-sm">{children}</div>
    </div>
  );
}

function JsonPanel({
  title,
  description,
  payload,
}: {
  title: string;
  description: string;
  payload: unknown;
}) {
  return (
    <Card className="border-border/60">
      <CardContent className="space-y-2 p-4">
        <div className="flex items-center justify-between gap-2">
          <div>
            <div className="text-xs uppercase tracking-wider text-muted-foreground">
              {title}
            </div>
            <div className="text-xs text-muted-foreground">{description}</div>
          </div>
          <Button
            size="sm"
            variant="outline"
            onClick={() => copyJson(payload, title)}
          >
            <Copy className="mr-1.5 h-3.5 w-3.5" /> Copy JSON
          </Button>
        </div>
        <pre className="max-h-96 overflow-auto rounded-md bg-muted/40 p-3 font-mono text-[11px] leading-relaxed">
          {JSON.stringify(payload, null, 2)}
        </pre>
      </CardContent>
    </Card>
  );
}
