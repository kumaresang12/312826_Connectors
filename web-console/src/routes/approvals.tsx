import { createFileRoute, Link } from "@tanstack/react-router";
import { PageHeader } from "@/components/page-header";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useApprovals, useDecideApproval } from "@/lib/api/hooks";
import { approvalState } from "@/lib/api/schemas";
import type { Approval, ApprovalState } from "@/lib/api/schemas";
import { AlertTriangle, Check, History, Inbox, Loader2, Search, Shield, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/approvals")({
  head: () => ({
    meta: [
      { title: "Approvals · plumbr" },
      { name: "description", content: "Human-in-the-loop approvals and JIT elevations." },
    ],
  }),
  component: ApprovalsPage,
});

/**
 * The states this page groups by.
 *
 * These are `ApprovalState` values (see `approvals.models.ApprovalState`) — the
 * server's flattened join of a request's lifecycle status and its decision
 * outcome — *not* the raw `status` column. `channel_failed` and `decided` are
 * real states too, but they get no tab of their own: they belong to "all",
 * where the badge explains them.
 */
type TabState = "pending" | "granted" | "denied" | "timed_out";

const statusStyle: Record<ApprovalState, string> = {
  pending: "bg-warning/20 text-warning-foreground",
  granted: "bg-success/15 text-success",
  denied: "bg-destructive/15 text-destructive",
  timed_out: "bg-muted text-muted-foreground",
  channel_failed: "bg-destructive/15 text-destructive",
  decided: "bg-muted text-muted-foreground",
};

const statusLabel: Record<ApprovalState, string> = {
  pending: "pending",
  granted: "granted",
  denied: "denied",
  timed_out: "timed out",
  channel_failed: "undelivered",
  decided: "decided",
};

const riskStyle: Record<string, string> = {
  low: "text-muted-foreground",
  medium: "text-warning-foreground",
  high: "text-destructive",
  critical: "text-destructive",
};

/**
 * Approver subject used when the console decides an approval.
 *
 * A real OIDC-derived subject arrives in Phase 6 (see §7 of
 * docs/planning/phase-5.6-plan.md — "Deferred to Phase 6: real OIDC sign-in").
 * Until then the /decision endpoint accepts an operator-supplied
 * subject verbatim; we pin one so audit trails are still coherent.
 */
const CONSOLE_APPROVER_SUBJECT = "console-operator";

/**
 * Who settled a request, when, and why — shown where the Approve/Reject
 * buttons sit on a pending row.
 *
 * This is the payoff for the server joining the decision into the list: before,
 * a settled approval carried no trace of its outcome, so History could only
 * list rows it could not describe.
 */
function DecisionTrail({ approval }: { approval: Approval }) {
  const state = approvalState(approval);
  if (state === "pending") return null;

  const who =
    approval.approver_subject ??
    (state === "timed_out"
      ? "no one — it expired before a decision"
      : state === "channel_failed"
        ? "no one — no approval channel accepted it"
        : "unknown");

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border/60 pt-3 text-[11px] text-muted-foreground">
      <span>
        {state === "granted"
          ? "Approved"
          : state === "denied"
            ? "Rejected"
            : "Closed"}{" "}
        by <span className="font-mono">{who}</span>
      </span>
      {approval.decision_reason && (
        <>
          <span>·</span>
          <span className="italic">“{approval.decision_reason}”</span>
        </>
      )}
    </div>
  );
}

/** Pull a `context.reason` string out of an approval's opaque context. */
function extractReason(a: Approval): string {
  const raw = a.context?.["reason"];
  if (typeof raw === "string" && raw.length > 0) return raw;
  return `${a.capability} on ${a.connector}`;
}

/** Pull a `context.risk` string, falling back to "medium". */
function extractRisk(a: Approval): string {
  const raw = a.context?.["risk"];
  if (typeof raw === "string" && raw.length > 0) return raw;
  return "medium";
}

/** Format an ISO timestamp for display; degrades gracefully. */
function fmt(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.valueOf()) ? iso : d.toLocaleString();
}

function ApprovalsPage() {
  const [q, setQ] = useState("");
  // Top-level view: "inbox" (default — shows pending + everything)
  // or "history" (hides `pending`; defaults to `granted`). Row 5.5
  // of docs/web-console/UI.md; introduced in Batch C3.5.
  const [view, setView] = useState<"inbox" | "history">("inbox");
  const [tab, setTab] = useState<TabState | "all">("pending");

  // The tabs that make sense in each view. Inbox keeps the full set
  // (operators triage pending, then can drill into recent decisions
  // without leaving the page). History hides `pending` because a
  // pending row is by definition not history yet.
  const inboxTabs = [
    "pending",
    "granted",
    "denied",
    "timed_out",
    "all",
  ] as const;
  const historyTabs = ["granted", "denied", "timed_out", "all"] as const;
  const activeTabs: readonly (TabState | "all")[] =
    view === "inbox" ? inboxTabs : historyTabs;

  // Keep the selected tab valid when flipping views: entering History
  // from `pending` would leave no rows visible; entering Inbox from a
  // decided tab is fine.
  function onViewChange(next: "inbox" | "history") {
    if (next === view) return;
    if (next === "history" && tab === "pending") setTab("granted");
    if (next === "inbox" && tab === "all") setTab("pending");
    setView(next);
  }

  // The server accepts an optional `status` filter, but we always
  // fetch the full set and filter locally so the tab counts stay in
  // sync without a second round-trip per tab click.
  const approvalsQuery = useApprovals();
  const decide = useDecideApproval();

  const rows = approvalsQuery.data ?? [];

  const filtered = rows.filter((a) => {
    const state = approvalState(a);
    // In history view, `pending` rows are never shown — even under
    // the "all" tab — because history means decided/timed-out.
    if (view === "history" && state === "pending") return false;
    const matchesTab = tab === "all" ? true : state === tab;
    const needle = q.toLowerCase();
    const matchesQ =
      needle === "" ||
      extractReason(a).toLowerCase().includes(needle) ||
      a.connector.toLowerCase().includes(needle) ||
      a.requester_subject.toLowerCase().includes(needle) ||
      a.request_id.toLowerCase().includes(needle);
    return matchesTab && matchesQ;
  });

  // Counted on `state`, like the tabs filter on it. Counting the raw `status`
  // was what made every tab read 0 while "all" read 2: a settled request's
  // status is `decided`, which is none of these four.
  const counts = {
    all: rows.length,
    pending: rows.filter((a) => approvalState(a) === "pending").length,
    granted: rows.filter((a) => approvalState(a) === "granted").length,
    denied: rows.filter((a) => approvalState(a) === "denied").length,
    timed_out: rows.filter((a) => approvalState(a) === "timed_out").length,
  } as const;

  const onDecide = (a: Approval, outcome: "granted" | "denied") => {
    decide.mutate(
      {
        id: a.request_id,
        outcome,
        approver_subject: CONSOLE_APPROVER_SUBJECT,
      },
      {
        onSuccess: () => {
          toast.success(
            outcome === "granted"
              ? `Approved ${a.request_id}`
              : `Rejected ${a.request_id}`,
            {
              description:
                outcome === "granted"
                  ? "Runtime resumed."
                  : "Requester notified.",
            },
          );
        },
        onError: (err) => {
          // A 409 is not an operator error: the request was settled elsewhere
          // (another approver, a Teams card, or the expiry sweeper) while this
          // page was open. Say that rather than echoing the raw detail — and
          // the list refetches on settle, so the row corrects itself.
          const conflict = err.status === 409;
          toast.error(
            conflict
              ? "This approval was already decided"
              : `Could not ${outcome === "granted" ? "approve" : "reject"} ${a.request_id}`,
            {
              description: conflict
                ? "Someone else decided it, or it expired. The list has been refreshed."
                : (err.detail ?? err.message),
            },
          );
        },
      },
    );
  };

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Governance"
        title="Approvals"
        description={
          view === "history"
            ? "Every decided, denied, or timed-out approval. Read-only."
            : "Every capability behind a HUMAN or JIT gate. Approve or reject inline; the runtime resumes automatically."
        }
      />

      {/* View toggle: Inbox (default triage view) vs. History
          (dedicated read-only decided/denied/timed-out view).
          Slice C3.5 — row 5.5 of docs/web-console/UI.md. */}
      <div className="inline-flex rounded-md border border-border/60 bg-muted/30 p-0.5 text-sm">
        <button
          type="button"
          onClick={() => onViewChange("inbox")}
          className={cn(
            "inline-flex items-center gap-1.5 rounded px-3 py-1 text-xs font-medium transition",
            view === "inbox"
              ? "bg-background text-foreground shadow-sm"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          <Inbox className="h-3.5 w-3.5" />
          Inbox
        </button>
        <button
          type="button"
          onClick={() => onViewChange("history")}
          className={cn(
            "inline-flex items-center gap-1.5 rounded px-3 py-1 text-xs font-medium transition",
            view === "history"
              ? "bg-background text-foreground shadow-sm"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          <History className="h-3.5 w-3.5" />
          History
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="inline-flex rounded-md border border-border/60 bg-muted/30 p-0.5 text-sm">
          {activeTabs.map((t) => (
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
              {t === "timed_out" ? "timed out" : t}{" "}
              <span className="ml-1 text-[10px] text-muted-foreground">{counts[t]}</span>
            </button>
          ))}
        </div>
        <div className="relative w-full max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Filter approvals"
            className="pl-9"
          />
        </div>
      </div>

      {approvalsQuery.isLoading && (
        <div className="flex items-center gap-2 rounded-lg border border-dashed border-border/60 p-6 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading approvals from the gateway…
        </div>
      )}

      {approvalsQuery.isError && (
        <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/5 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 text-destructive" />
          <div className="space-y-1">
            <div className="font-medium text-destructive">
              Couldn&apos;t load approvals.
            </div>
            <div className="text-muted-foreground">
              {approvalsQuery.error.detail ?? approvalsQuery.error.message}
            </div>
          </div>
        </div>
      )}

      {!approvalsQuery.isLoading && !approvalsQuery.isError && (
        <div className="space-y-3">
          {filtered.map((a) => {
            const state = approvalState(a);
            const risk = extractRisk(a);
            const reason = extractReason(a);
            // A pending request whose deadline has passed: the sweeper hasn't
            // run, so the server would still accept a verdict — but whatever
            // was waiting on it has almost certainly given up. Say so instead
            // of presenting it as a live decision.
            const stale =
              state === "pending" &&
              new Date(a.expires_at).valueOf() < Date.now();
            return (
              <Card key={a.request_id} className="border-border/60">
                <CardContent className="p-5 space-y-3">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="inline-flex items-center gap-1 rounded-md border border-border/60 bg-brand-soft/40 px-2 py-0.5 font-mono text-[10px] text-brand">
                          <Shield className="h-3 w-3" /> {a.gate}
                        </span>
                        <span
                          className={cn(
                            "rounded-full px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider",
                            statusStyle[state],
                          )}
                        >
                          {statusLabel[state]}
                        </span>
                        {stale && (
                          <span className="rounded-full bg-muted px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
                            expired
                          </span>
                        )}
                        <span
                          className={cn(
                            "text-[10px] uppercase tracking-wider font-medium",
                            riskStyle[risk] ?? riskStyle.medium,
                          )}
                        >
                          {risk} risk
                        </span>
                      </div>
                      <div className="font-medium">{reason}</div>
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[11px] text-muted-foreground">
                        <span>{a.request_id}</span>
                        <span>·</span>
                        <span>
                          {a.connector}:{a.capability}
                        </span>
                        <span>·</span>
                        <Link
                          to="/runs/$runId"
                          params={{ runId: a.run_id }}
                          className="text-brand hover:underline"
                        >
                          {a.run_id}
                        </Link>
                        <span>·</span>
                        <span>by {a.requester_subject}</span>
                      </div>
                    </div>
                    <div className="flex flex-col items-end gap-1 text-[11px] text-muted-foreground">
                      <span>requested {fmt(a.created_at)}</span>
                      {state === "pending" ? (
                        <span>expires {fmt(a.expires_at)}</span>
                      ) : (
                        a.decided_at && <span>decided {fmt(a.decided_at)}</span>
                      )}
                    </div>
                  </div>

                  {/* Buttons only while a verdict would actually be accepted.
                      Offering them on a settled request is what produced
                      "Approval is already decided" on click. */}
                  {state === "pending" ? (
                    <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border/60 pt-3">
                      {stale && (
                        <span className="mr-auto text-[11px] text-muted-foreground">
                          Past its deadline — the requesting run has likely
                          stopped waiting.
                        </span>
                      )}
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={decide.isPending}
                        onClick={() => onDecide(a, "denied")}
                      >
                        <X className="mr-1.5 h-3.5 w-3.5" /> Reject
                      </Button>
                      <Button
                        size="sm"
                        disabled={decide.isPending}
                        className="bg-brand hover:bg-brand/90 text-brand-foreground"
                        onClick={() => onDecide(a, "granted")}
                      >
                        <Check className="mr-1.5 h-3.5 w-3.5" /> Approve
                      </Button>
                    </div>
                  ) : (
                    <DecisionTrail approval={a} />
                  )}
                </CardContent>
              </Card>
            );
          })}

          {filtered.length === 0 && (
            <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed border-border/60 p-12 text-center">
              <Inbox className="h-8 w-8 text-muted-foreground" />
              <div className="text-sm text-muted-foreground">
                {view === "history"
                  ? "No decided approvals in this bucket."
                  : "No approvals in this queue."}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}