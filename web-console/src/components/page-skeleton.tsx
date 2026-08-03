/**
 * Shared loading + error primitives (Batch C1, A.6).
 *
 * Every wired route today implements its own spinner + error card;
 * this module centralises the shape so the surface feels consistent
 * and future pages have less boilerplate. Nothing here fetches — the
 * caller passes the query state in.
 *
 *   <PageSkeleton />         top-of-page shimmer during initial load
 *   <ErrorCard />            inline error state with "Copy trace id"
 *   <FullPageErrorCard />    router-level errorComponent fallback
 */

import { AlertTriangle, Copy, Loader2 } from "lucide-react";
import { useState } from "react";

import { ApiError } from "@/lib/api/client";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { cn } from "@/lib/utils";

// ---------------------------------------------------------------------------
// PageSkeleton
// ---------------------------------------------------------------------------

export interface PageSkeletonProps {
  /** Approx. row count to shimmer. Defaults to 6. */
  rows?: number;
  /** Extra classes on the outer wrapper. */
  className?: string;
  /** Label rendered under the spinner. Defaults to "Loading…". */
  label?: string;
}

/** Full-page loading placeholder: header shimmer + N row shimmers. */
export function PageSkeleton(props: PageSkeletonProps) {
  const rows = props.rows ?? 6;
  const label = props.label ?? "Loading\u2026";
  return (
    <div
      className={cn("mx-auto max-w-7xl space-y-6 p-6 lg:p-8", props.className)}
    >
      <div className="space-y-3">
        <div className="h-3 w-24 animate-pulse rounded bg-muted/60" />
        <div className="h-8 w-64 animate-pulse rounded bg-muted/60" />
        <div className="h-4 w-96 max-w-full animate-pulse rounded bg-muted/40" />
      </div>
      <Card className="overflow-hidden border-border/60">
        <div className="divide-y divide-border/60">
          {Array.from({ length: rows }).map((_, i) => (
            <div key={i} className="flex items-center gap-4 px-4 py-3">
              <div className="h-4 w-4 shrink-0 animate-pulse rounded-full bg-muted/60" />
              <div className="h-4 flex-1 animate-pulse rounded bg-muted/50" />
              <div className="h-4 w-24 animate-pulse rounded bg-muted/40" />
              <div className="h-4 w-16 animate-pulse rounded bg-muted/40" />
            </div>
          ))}
        </div>
      </Card>
      <div
        className="flex items-center justify-center gap-2 text-xs text-muted-foreground"
        role="status"
        aria-live="polite"
      >
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        {label}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Trace-id + detail extraction.
// ---------------------------------------------------------------------------

/**
 * Best-effort trace-id extractor. The gateway echoes `trace_id` into
 * the ProblemDetail `extra` bag; older 4xx paths leave it unset. For
 * plain Errors we return null.
 */
function extractTraceId(err: unknown): string | null {
  if (err instanceof ApiError) {
    const t = err.extra?.["trace_id"];
    if (typeof t === "string" && t.length > 0) return t;
  }
  return null;
}

function extractDetail(err: unknown): string {
  if (err instanceof ApiError) return err.detail || err.message;
  if (err instanceof Error) return err.message;
  return String(err);
}

// ---------------------------------------------------------------------------
// ErrorCard (inline)
// ---------------------------------------------------------------------------

export interface ErrorCardProps {
  error: unknown;
  /** Headline. Defaults to "Something broke". */
  title?: string;
  /** Optional retry button; omit to hide. */
  onRetry?: () => void;
  className?: string;
}

/** Styled error surface for use inside a page body. */
export function ErrorCard(props: ErrorCardProps) {
  const { error, onRetry, className } = props;
  const title = props.title ?? "Something broke";
  const traceId = extractTraceId(error);
  const detail = extractDetail(error);
  const [copied, setCopied] = useState(false);

  const copyTrace = async () => {
    if (!traceId) return;
    try {
      await navigator.clipboard.writeText(traceId);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard denied (non-secure context). Fail quietly; the id
      // is still visible on screen for manual selection.
    }
  };

  return (
    <Alert variant="destructive" className={cn("space-y-3", className)}>
      <AlertTriangle className="h-4 w-4" />
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription className="space-y-3">
        <div>{detail}</div>
        {traceId && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-muted-foreground">trace</span>
            <code className="rounded bg-muted px-1.5 py-0.5 font-mono">
              {traceId}
            </code>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-2"
              onClick={copyTrace}
            >
              <Copy className="mr-1 h-3 w-3" />
              {copied ? "Copied" : "Copy"}
            </Button>
          </div>
        )}
        {onRetry && (
          <div>
            <Button size="sm" variant="outline" onClick={onRetry}>
              Try again
            </Button>
          </div>
        )}
      </AlertDescription>
    </Alert>
  );
}

// ---------------------------------------------------------------------------
// FullPageErrorCard (router errorComponent)
// ---------------------------------------------------------------------------

export interface FullPageErrorCardProps {
  error: unknown;
  reset?: () => void;
}

/** Centered variant used by the router-level errorComponent. */
export function FullPageErrorCard(props: FullPageErrorCardProps) {
  const { error, reset } = props;
  const traceId = extractTraceId(error);
  const detail = extractDetail(error);
  const [copied, setCopied] = useState(false);

  const copyTrace = async () => {
    if (!traceId) return;
    try {
      await navigator.clipboard.writeText(traceId);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      /* ignore */
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4">
      <Card className="w-full max-w-md border-destructive/40">
        <CardContent className="space-y-4 p-6 text-center">
          <div className="flex justify-center">
            <div className="rounded-full bg-destructive/10 p-3 text-destructive">
              <AlertTriangle className="h-6 w-6" />
            </div>
          </div>
          <div className="space-y-1">
            <h1 className="font-display text-2xl">Something broke</h1>
            <p className="text-sm text-muted-foreground">
              A route failed to render. Try again, or copy the trace id and
              share it with support.
            </p>
          </div>

          <div className="rounded-md border border-border/60 bg-muted/30 p-3 text-left text-xs">
            <div className="break-all font-mono text-[11px] text-muted-foreground">
              {detail}
            </div>
          </div>

          {traceId && (
            <div className="flex flex-wrap items-center justify-center gap-2 text-xs">
              <span className="text-muted-foreground">trace</span>
              <code className="rounded bg-muted px-1.5 py-0.5 font-mono">
                {traceId}
              </code>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-6 px-2"
                onClick={copyTrace}
              >
                <Copy className="mr-1 h-3 w-3" />
                {copied ? "Copied" : "Copy"}
              </Button>
            </div>
          )}

          <div className="flex justify-center gap-2 pt-2">
            {reset && (
              <Button variant="outline" size="sm" onClick={reset}>
                Try again
              </Button>
            )}
            <a
              href="/"
              className="inline-flex items-center justify-center rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90"
            >
              Go home
            </a>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
