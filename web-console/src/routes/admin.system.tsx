/**
 * Route: /admin/system — page 11.4 of the console (Batch C2).
 *
 * Wiring plan reference:
 *   - docs/web-console/UI.md row 11.4 ("Version & doctor — NEW-HOOK, P1").
 *   - docs/web-console/web-console-pages.md §11.4.
 *
 * TanStack file routing maps `admin.system.tsx` → `/admin/system`
 * (dot ⇒ slash). No `admin.tsx` shell exists yet: this is the first
 * `/admin/*` surface, and the sibling admin slices (11.1 tenants,
 * 11.2 quotas, 11.6 packages, 11.7 policies) will land as their
 * own top-level route files (`admin.tenants.tsx`, ...). If those
 * grow enough shared chrome we'll extract an `admin.tsx` layout
 * later; today's single page doesn't justify one.
 *
 * The two hooks this page consumes both exist already:
 *
 *   - `useSystemVersion()` — GET /v1/system/version, cached 5 min.
 *     Static-ish build metadata; only re-fetches on manual refresh.
 *   - `useDoctor()`         — GET /v1/system/doctor, polling 30 s.
 *     Live rollup of five DoD-clause checks against the running
 *     control plane (repository responsive, artifact dir writable,
 *     proxy targets configured, graduation store attached,
 *     signature verifier mode). Each check emits an "ok" / "warn"
 *     / "fail" status; the overall status is `fail` if any clause
 *     fails, `warn` if any is warn, else `ok`. See
 *     services/control-plane-api/src/control_plane_api/routers/
 *     system.py for the authoritative clause library.
 *
 * Layout mirrors the other centered C2 routes
 * (`mx-auto max-w-7xl space-y-6 p-6 lg:p-8`, see page-skeleton.tsx
 * and the 8c851c5 secrets.tsx fix-up). PageHeader gets eyebrow
 * "Admin" so it slots visually alongside the future /admin/*
 * pages, and a single Refresh action button re-runs BOTH queries
 * (version + doctor) so the operator has one obvious control.
 *
 * The Doctor card intentionally does NOT include a "Run doctor"
 * trigger: the server clause library is cheap and idempotent and
 * the hook already polls every 30 s, so surfacing a separate
 * "Run" button would only add UI noise. Refresh is the same
 * action.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  CheckCircle2,
  ClipboardCopy,
  RefreshCw,
  Stethoscope,
  Tag,
  TriangleAlert,
  XCircle,
} from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ErrorCard, PageSkeleton } from "@/components/page-skeleton";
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
import { useDoctor, useSystemVersion } from "@/lib/api/hooks";
import type { DoctorCheck } from "@/lib/api/schemas";
import { formatAbsolute } from "@/lib/format";

export const Route = createFileRoute("/admin/system")({
  head: () => ({
    meta: [
      { title: "System · plumbr" },
      {
        name: "description",
        content:
          "Build metadata and live control-plane health — the console twin of `cf doctor`.",
      },
    ],
  }),
  component: AdminSystemPage,
});

// ---------------------------------------------------------------------------
// Small building blocks
// ---------------------------------------------------------------------------

/** Map a check status to its badge presentation. */
function statusPresentation(status: DoctorCheck["status"]) {
  switch (status) {
    case "ok":
      return {
        icon: CheckCircle2,
        // No `success` badge variant exists (see components/ui/badge.tsx),
        // so we use `outline` + a semantic text/border override.
        badgeClass: "border-success/40 bg-success/10 text-success",
        label: "OK",
      };
    case "warn":
      return {
        icon: TriangleAlert,
        badgeClass: "border-warning/40 bg-warning/10 text-warning",
        label: "Warn",
      };
    case "fail":
      return {
        icon: XCircle,
        badgeClass: "border-destructive/40 bg-destructive/10 text-destructive",
        label: "Fail",
      };
  }
}

function StatusBadge({ status }: { status: DoctorCheck["status"] }) {
  const { icon: Icon, badgeClass, label } = statusPresentation(status);
  return (
    <Badge variant="outline" className={`gap-1 ${badgeClass}`}>
      <Icon className="h-3 w-3" />
      {label}
    </Badge>
  );
}

// Copy helper — same shape as connections_.$id.tsx's version.
function useClipboard() {
  const [copied, setCopied] = useState<string | null>(null);
  const copy = async (value: string, label = "value") => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(label);
      toast.success(`Copied ${label}`);
      window.setTimeout(() => setCopied(null), 1500);
    } catch {
      toast.error("Copy failed — clipboard unavailable");
    }
  };
  return { copied, copy };
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function AdminSystemPage() {
  const versionQ = useSystemVersion();
  const doctorQ = useDoctor();

  const anyFetching = versionQ.isFetching || doctorQ.isFetching;
  const refreshAll = () => {
    versionQ.refetch();
    doctorQ.refetch();
  };

  // First-load skeleton: only when *both* queries are pending and
  // neither has produced data. Once either has data we render the
  // real layout so a slow doctor doesn't block the version card.
  if (
    versionQ.isPending &&
    doctorQ.isPending &&
    !versionQ.data &&
    !doctorQ.data
  ) {
    return (
      <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
        <PageSkeleton rows={4} label="Loading system status…" />
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Admin"
        title="System"
        description={
          <>
            <Stethoscope className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-brand" />
            Build metadata and a live rollup of the control-plane's
            self-checks &mdash; the console twin of{" "}
            <code className="rounded bg-muted px-1 font-mono text-[11px]">
              cf doctor
            </code>
            .
          </>
        }
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={refreshAll}
            disabled={anyFetching}
          >
            <RefreshCw
              className={
                anyFetching ? "mr-2 h-4 w-4 animate-spin" : "mr-2 h-4 w-4"
              }
            />
            Refresh
          </Button>
        }
      />

      <VersionCard query={versionQ} />
      <DoctorCard query={doctorQ} />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Version card
// ---------------------------------------------------------------------------

function VersionCard({
  query,
}: {
  query: ReturnType<typeof useSystemVersion>;
}) {
  const { copied, copy } = useClipboard();

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <Tag className="h-4 w-4 text-brand" />
          <CardTitle>Build</CardTitle>
        </div>
        <CardDescription>
          Reported by <code className="text-[11px]">GET /v1/system/version</code>.
          Static per deploy &mdash; refresh only re-reads it.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {query.isError ? (
          <ErrorCard
            title="Could not load version"
            error={query.error}
            onRetry={() => query.refetch()}
          />
        ) : query.data ? (
          <dl className="grid grid-cols-1 gap-x-8 gap-y-3 text-sm sm:grid-cols-2">
            <Field label="Service" value={query.data.service} />
            <Field label="Version" value={query.data.version} mono />
            <Field
              label="Git SHA"
              value={query.data.git_sha ?? "—"}
              mono
              copyable={
                query.data.git_sha
                  ? {
                      value: query.data.git_sha,
                      label: "git sha",
                      copy,
                      copied,
                    }
                  : undefined
              }
            />
            <Field
              label="Build time"
              value={
                query.data.build_time
                  ? formatAbsolute(query.data.build_time)
                  : "—"
              }
            />
          </dl>
        ) : (
          <p className="text-sm text-muted-foreground">Loading…</p>
        )}
      </CardContent>
    </Card>
  );
}

function Field({
  label,
  value,
  mono,
  copyable,
}: {
  label: string;
  value: string;
  mono?: boolean;
  copyable?: {
    value: string;
    label: string;
    copy: (v: string, l?: string) => void;
    copied: string | null;
  };
}) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-xs uppercase tracking-wider text-muted-foreground">
        {label}
      </dt>
      <dd className="flex items-center gap-2">
        <span className={mono ? "font-mono" : ""}>{value}</span>
        {copyable && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-6 w-6 p-0"
            onClick={() => copyable.copy(copyable.value, copyable.label)}
            title={`Copy ${copyable.label}`}
          >
            {copyable.copied === copyable.label ? (
              <CheckCircle2 className="h-3.5 w-3.5 text-success" />
            ) : (
              <ClipboardCopy className="h-3.5 w-3.5" />
            )}
          </Button>
        )}
      </dd>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Doctor card
// ---------------------------------------------------------------------------

function DoctorCard({ query }: { query: ReturnType<typeof useDoctor> }) {
  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Stethoscope className="h-4 w-4 text-brand" />
            <CardTitle>Doctor</CardTitle>
          </div>
          {query.data && <StatusBadge status={query.data.status} />}
        </div>
        <CardDescription>
          Reported by <code className="text-[11px]">GET /v1/system/doctor</code>.
          Polls every 30&nbsp;s. Overall is <em>fail</em> if any clause fails,
          <em> warn</em> if any is warn, else <em>ok</em>.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {query.isError ? (
          <ErrorCard
            title="Could not run doctor"
            error={query.error}
            onRetry={() => query.refetch()}
          />
        ) : query.data ? (
          query.data.checks.length === 0 ? (
            <Alert>
              <AlertTitle>No clauses reported</AlertTitle>
              <AlertDescription>
                The doctor endpoint returned zero checks. This usually means
                the running control-plane build is older than 11.4 and its
                clause library hasn't been wired yet.
              </AlertDescription>
            </Alert>
          ) : (
            <ul className="divide-y divide-border rounded-md border">
              {query.data.checks.map((check) => (
                <DoctorCheckRow key={check.name} check={check} />
              ))}
            </ul>
          )
        ) : (
          <p className="text-sm text-muted-foreground">Running checks…</p>
        )}
      </CardContent>
    </Card>
  );
}

function DoctorCheckRow({ check }: { check: DoctorCheck }) {
  return (
    <li className="flex flex-col gap-1 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex items-center gap-3">
        <StatusBadge status={check.status} />
        <span className="font-mono text-sm">{check.name}</span>
      </div>
      {check.detail && (
        <span className="text-xs text-muted-foreground sm:max-w-[60%] sm:text-right">
          {check.detail}
        </span>
      )}
    </li>
  );
}
