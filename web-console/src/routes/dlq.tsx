import { createFileRoute, Link } from "@tanstack/react-router";
import { PageHeader } from "@/components/page-header";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useDLQ, useDiscardDLQ, useReplayDLQ } from "@/lib/api/hooks";
import type { DLQEntry } from "@/lib/api/schemas";
import { AlertOctagon, AlertTriangle, Loader2, Search } from "lucide-react";
import { useState } from "react";
import { cn } from "@/lib/utils";
import { DiscardDialog, ReplayDialog } from "@/components/dlq-dialogs";

export const Route = createFileRoute("/dlq")({
  head: () => ({
    meta: [
      { title: "DLQ · plumbr" },
      { name: "description", content: "Dead-letter queue browser — replay or discard failed run records." },
    ],
  }),
  component: DLQPage,
});

type DLQStatus = DLQEntry["status"];

const statusStyle: Record<DLQStatus, string> = {
  pending: "bg-warning/20 text-warning-foreground",
  replayed: "bg-success/15 text-success",
  discarded: "bg-muted text-muted-foreground",
};

/**
 * Extract the run id an entry originated from, if we can find it.
 *
 * The DLQ envelope's `request` block is opaque on the wire; the
 * runtime-worker always includes a `run_id` field but we defensively
 * walk a few likely spots to stay resilient to schema drift.
 */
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

/**
 * Extract an "error type" string from the terminal-result payload
 * so operators see something meaningful in the table.
 */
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

function fmt(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.valueOf()) ? iso : d.toLocaleString();
}

function DLQPage() {
  const [q, setQ] = useState("");
  const [tab, setTab] = useState<DLQStatus | "all">("pending");

  const dlqQuery = useDLQ();
  const replay = useReplayDLQ();
  const discard = useDiscardDLQ();

  const rows = dlqQuery.data ?? [];

  const filtered = rows.filter((e) => {
    const needle = q.toLowerCase();
    const matchesQ =
      needle === "" ||
      extractErrorType(e).toLowerCase().includes(needle) ||
      extractErrorMessage(e).toLowerCase().includes(needle) ||
      e.connector.toLowerCase().includes(needle) ||
      e.id.toLowerCase().includes(needle);
    const matchesTab = tab === "all" ? true : e.status === tab;
    return matchesQ && matchesTab;
  });

  const counts = {
    all: rows.length,
    pending: rows.filter((e) => e.status === "pending").length,
    replayed: rows.filter((e) => e.status === "replayed").length,
    discarded: rows.filter((e) => e.status === "discarded").length,
  } as const;

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Reliability"
        title="Dead-letter queue"
        description="Records that failed after all retries. Replay to re-enqueue with a fresh run id, or discard once triaged."
      />

      <div className="flex flex-wrap items-center gap-2">
        <div className="inline-flex rounded-md border border-border/60 bg-muted/30 p-0.5 text-sm">
          {(["pending", "replayed", "discarded", "all"] as const).map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              className={cn(
                "rounded px-3 py-1 text-xs font-medium capitalize transition",
                tab === t
                  ? "bg-background text-foreground shadow-sm"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {t}{" "}
              <span className="ml-1 text-[10px] text-muted-foreground">{counts[t]}</span>
            </button>
          ))}
        </div>
        <div className="relative w-full max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Filter by error, connector, message"
            className="pl-9"
          />
        </div>
      </div>

      {dlqQuery.isLoading && (
        <div className="flex items-center gap-2 rounded-lg border border-dashed border-border/60 p-6 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading DLQ from the gateway…
        </div>
      )}

      {dlqQuery.isError && (
        <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/5 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 text-destructive" />
          <div className="space-y-1">
            <div className="font-medium text-destructive">
              Couldn&apos;t load DLQ entries.
            </div>
            <div className="text-muted-foreground">
              {dlqQuery.error.detail ?? dlqQuery.error.message}
            </div>
          </div>
        </div>
      )}

      {!dlqQuery.isLoading && !dlqQuery.isError && (
        <Card className="overflow-hidden border-border/60">
          <table className="w-full text-sm">
            <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
              <tr>
                <th className="px-4 py-3 text-left font-medium">Entry</th>
                <th className="px-4 py-3 text-left font-medium">Connector</th>
                <th className="px-4 py-3 text-left font-medium">Error</th>
                <th className="px-4 py-3 text-left font-medium">Landed</th>
                <th className="px-4 py-3 text-left font-medium">Replays</th>
                <th className="px-4 py-3 text-left font-medium">Status</th>
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody>
              {filtered.map((e) => {
                const runId = extractRunId(e);
                return (
                  <tr key={e.id} className="border-t border-border/60 hover:bg-muted/30 align-top">
                    <td className="px-4 py-3">
                      <div className="font-mono text-xs">{e.id}</div>
                      {runId ? (
                        <Link
                          to="/runs/$runId"
                          params={{ runId }}
                          className="font-mono text-[11px] text-brand hover:underline"
                        >
                          {runId}
                        </Link>
                      ) : (
                        <span className="font-mono text-[11px] text-muted-foreground">
                          —
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <div className="font-medium">{e.connector}</div>
                      <div className="font-mono text-[11px] text-muted-foreground">
                        {e.capability}
                      </div>
                    </td>
                    <td className="px-4 py-3">
                      <div className="font-medium">{extractErrorType(e)}</div>
                      <div className="text-xs text-muted-foreground line-clamp-2 max-w-md">
                        {extractErrorMessage(e)}
                      </div>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-muted-foreground">
                      {fmt(e.received_at)}
                    </td>
                    <td className="px-4 py-3 tabular-nums">{e.replay_count}</td>
                    <td className="px-4 py-3">
                      <span
                        className={cn(
                          "rounded-full px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider",
                          statusStyle[e.status],
                        )}
                      >
                        {e.status}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-1">
                        <Link
                          to="/dlq/$id"
                          params={{ id: e.id }}
                          className="rounded px-2 py-1 text-[11px] text-brand hover:underline"
                        >
                          View
                        </Link>
                        {e.status === "pending" && (
                          <>
                            <DiscardDialog entry={e} mutation={discard} />
                            <ReplayDialog entry={e} mutation={replay} />
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {filtered.length === 0 && (
            <div className="flex flex-col items-center gap-3 py-12 text-center">
              <AlertOctagon className="h-8 w-8 text-muted-foreground" />
              <div className="text-sm text-muted-foreground">
                Nothing dead-lettered in this bucket.
              </div>
            </div>
          )}
        </Card>
      )}
    </div>
  );
}