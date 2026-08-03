/**
 * Route: /traces/$traceId — page 10.2 of the console (Batch C5.6).
 *
 * Wiring plan reference: docs/web-console/UI.md row 10.2
 * ("Trace detail — NEW-HOOK, `traces.$id.tsx` (new), P3") and the
 * C5.6 status block. The filename `traces_.$traceId.tsx` (underscore
 * suffix on `traces`) matches the console's dynamic-detail convention
 * (`runs_.$runId.tsx`, `dlq_.$id.tsx`, `connections_.$id.tsx`) — the
 * underscore tells TanStack file routing not to nest this route under
 * the `traces.tsx` layout.
 *
 * Endpoint wired (see services/control-plane-api/src/
 * control_plane_api/routers/traces.py):
 *
 *   - GET /v1/traces/{trace_id}
 *     → useTraceDetail → Record<string, unknown>
 *
 * The router intentionally forwards Tempo's JSON verbatim rather than
 * projecting a stable shape — the trace viewer is a thin wrapper over
 * Tempo's / Jaeger's own `batches` / `resourceSpans` layout. This
 * page therefore renders:
 *
 *   - A summary strip pulling the few shape-agnostic top-level keys
 *     Tempo commonly emits (`batches`, `resourceSpans`, `spans`)
 *     into a per-key row count. It's a smoke test, not a viewer.
 *   - A pretty-printed JSON blob with a Copy button. Rich waterfall
 *     rendering is out of scope for this slice — Grafana is the
 *     right home for it.
 *
 * Error handling:
 *   - 503 tempo_not_configured  → muted inline banner (parity with
 *                                 the list route).
 *   - 404 (unknown trace id)    → "trace not found" empty state; the
 *                                 hook is configured not to retry on
 *                                 404 so the paint is immediate.
 */

import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import {
  ArrowLeft,
  Copy,
  RefreshCw,
  Search,
  Waypoints,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { isTempoNotConfigured, useTraceDetail } from "@/lib/api/hooks";
import type { ApiError } from "@/lib/api/client";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/traces_/$traceId")({
  head: ({ params }) => ({
    meta: [{ title: `Trace ${params.traceId} \u00b7 plumbr` }],
  }),
  component: TraceDetailPage,
});


// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/**
 * Count the top-level array lengths for the keys Tempo commonly uses
 * for span containers. This gives the operator an at-a-glance sense
 * that the response is populated without a full waterfall renderer.
 */
function summariseTrace(raw: Record<string, unknown> | undefined): {
  key: string;
  count: number;
}[] {
  if (!raw) return [];
  const summary: { key: string; count: number }[] = [];
  for (const key of ["batches", "resourceSpans", "spans", "traces"]) {
    const val = raw[key];
    if (Array.isArray(val)) {
      summary.push({ key, count: val.length });
    }
  }
  return summary;
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function TraceDetailPage() {
  const { traceId } = Route.useParams();
  const navigate = useNavigate();

  const q = useTraceDetail(traceId);
  const notConfigured = isTempoNotConfigured(q.error);
  const err = q.error as ApiError | null;
  const isNotFound = err?.status === 404;

  const summary = useMemo(() => summariseTrace(q.data), [q.data]);
  const pretty = useMemo(
    () => (q.data ? JSON.stringify(q.data, null, 2) : ""),
    [q.data],
  );

  const [copied, setCopied] = useState(false);
  const copy = async () => {
    if (!pretty) return;
    try {
      await navigator.clipboard.writeText(pretty);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      /* ignore */
    }
  };

  return (
    <div className="flex flex-col gap-6 p-6">
      <div>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => navigate({ to: "/traces" })}
          className="mb-2 -ml-2"
        >
          <ArrowLeft className="mr-2 h-4 w-4" />
          Back to traces
        </Button>
        <PageHeader
          icon={Waypoints}
          title="Trace detail"
          description={traceId}
          actions={
            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={copy}
                disabled={!pretty}
              >
                <Copy className="mr-2 h-4 w-4" />
                {copied ? "Copied" : "Copy JSON"}
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => q.refetch()}
                disabled={q.isFetching || notConfigured}
              >
                <RefreshCw
                  className={cn(
                    "mr-2 h-4 w-4",
                    q.isFetching && "animate-spin",
                  )}
                />
                Refresh
              </Button>
            </div>
          }
        />
      </div>

      {notConfigured ? (
        <Alert>
          <AlertTitle>Tracing backend not configured</AlertTitle>
          <AlertDescription>
            The control plane returned{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-xs">
              tempo_not_configured
            </code>
            . Set{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-xs">
              CF_CONTROL_TEMPO_URL
            </code>{" "}
            on the gateway to view traces.
          </AlertDescription>
        </Alert>
      ) : null}

      {isNotFound ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-2 p-10 text-center text-sm text-muted-foreground">
            <Search className="h-8 w-8 opacity-40" />
            <p>Trace not found.</p>
            <p className="text-xs">
              Tempo may have evicted it from its retention window, or the id
              was mistyped.{" "}
              <Link to="/traces" className="underline hover:text-foreground">
                Search again
              </Link>
              .
            </p>
          </CardContent>
        </Card>
      ) : null}

      {q.isError && !notConfigured && !isNotFound ? (
        <Alert variant="destructive">
          <AlertTitle>Failed to load trace</AlertTitle>
          <AlertDescription>
            {err?.detail || err?.title || "Unknown error"}
          </AlertDescription>
        </Alert>
      ) : null}

      {q.isLoading ? (
        <Card>
          <CardContent className="p-6 text-sm text-muted-foreground">
            Loading trace{"\u2026"}
          </CardContent>
        </Card>
      ) : null}

      {q.data && !isNotFound ? (
        <>
          {summary.length > 0 ? (
            <Card>
              <CardContent className="flex flex-wrap gap-3 p-4">
                {summary.map((row) => (
                  <Badge key={row.key} variant="secondary">
                    <span className="font-mono text-xs">{row.key}</span>
                    <span className="ml-2 tabular-nums">{row.count}</span>
                  </Badge>
                ))}
              </CardContent>
            </Card>
          ) : null}

          <Card>
            <CardContent className="p-0">
              <div className="border-b px-4 py-2 text-xs text-muted-foreground">
                Raw Tempo response {"\u2014"} the console renders this verbatim
                because the future waterfall viewer will consume Tempo's own
                <code className="mx-1 rounded bg-muted px-1 py-0.5">
                  batches
                </code>
                /
                <code className="mx-1 rounded bg-muted px-1 py-0.5">
                  resourceSpans
                </code>
                layout.
              </div>
              <pre className="max-h-[70vh] overflow-auto bg-muted/30 p-4 text-xs leading-relaxed">
                <code>{pretty}</code>
              </pre>
            </CardContent>
          </Card>
        </>
      ) : null}
    </div>
  );
}
