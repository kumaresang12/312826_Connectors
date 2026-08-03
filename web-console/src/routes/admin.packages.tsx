/**
 * Route: /admin/packages — page 11.6 of the console (Batch C4).
 *
 * Wiring plan reference: docs/web-console/UI.md row 11.6 and Batch C4 plan
 * block ("C4.4 — 11.6 admin.packages.tsx"). Backfills the A.2
 * lifecycle-action affordance in the same commit — the connector
 * type detail page (`connectors_.$slug.tsx`) now surfaces a
 * "Manage in admin" link into the row of this page.
 *
 * Server endpoints (all shipped):
 *   - GET  /v1/packages                                     → useConnectorPackages
 *   - GET  /v1/packages/{name}/versions                     → useConnectorVersions
 *   - POST /v1/packages/{name}/versions/{version}/lifecycle → useLifecyclePackage
 *
 * Publish (POST /v1/packages) is CLI-first (`cf pkg publish`
 * uploads a wheel + signature bundle via multipart); the hook
 * `usePublishPackage` covers the JSON dry-run only. This route
 * therefore does NOT expose a "Publish" button — publishing a
 * wheel via a browser upload is out of scope for MVP. Operators
 * see every already-published version and can only move it along
 * the lifecycle state machine.
 *
 * Lifecycle transitions the server accepts (see
 * services/control-plane-api/src/control_plane_api/lifecycle.py):
 *   DRAFT  → VERIFIED     (successful signature/gate verification)
 *   VERIFIED → PUBLISHED  (make deployable)
 *   VERIFIED → DRAFT      (rewind a bad verification)
 *   PUBLISHED → DEPRECATED (still deployable, warning header)
 *   DEPRECATED → PUBLISHED (un-deprecate)
 *   any non-DRAFT → RETIRED (terminal; refuses new deployments)
 *
 * The console does not attempt to compute the "allowed" set
 * client-side — an illegal transition returns 409 and we surface
 * that as an inline error in the dialog. Fail-closed on the
 * server, one authoritative rule.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  ChevronDown,
  ChevronRight,
  Package,
  RefreshCw,
  Search,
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
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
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
  useConnectorPackages,
  useConnectorVersions,
  useLifecyclePackage,
} from "@/lib/api/hooks";
import type {
  ConnectorPackage,
  ConnectorVersion,
  LifecycleTarget,
} from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/admin/packages")({
  head: () => ({
    meta: [
      { title: "Packages · plumbr" },
      {
        name: "description",
        content:
          "Every connector package the control plane knows about, with lifecycle transitions.",
      },
    ],
  }),
  component: AdminPackagesPage,
});

// Mirrors control_plane_api.lifecycle.PackageLifecycle. Order is
// display-only; the state machine on the server enforces which
// transitions are legal from a given current state.
const LIFECYCLES: LifecycleTarget[] = [
  "DRAFT",
  "VERIFIED",
  "PUBLISHED",
  "DEPRECATED",
  "RETIRED",
];

function lifecycleTone(v: string): string {
  switch (v.toUpperCase()) {
    case "PUBLISHED":
      return "border-success/40 bg-success/10 text-success";
    case "VERIFIED":
      return "border-brand/40 bg-brand-soft text-brand";
    case "DEPRECATED":
      return "border-warning/40 bg-warning/10 text-warning";
    case "RETIRED":
      return "border-destructive/40 bg-destructive/10 text-destructive";
    default:
      return "border-border bg-muted text-muted-foreground";
  }
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function AdminPackagesPage() {
  const packagesQ = useConnectorPackages();
  const [q, setQ] = useState("");
  const [expanded, setExpanded] = useState<string | null>(null);

  const rows = useMemo(() => {
    const all = packagesQ.data ?? [];
    const needle = q.trim().toLowerCase();
    if (!needle) return all;
    return all.filter(
      (p) =>
        p.name.toLowerCase().includes(needle) ||
        p.display_name.toLowerCase().includes(needle) ||
        p.vendor.toLowerCase().includes(needle),
    );
  }, [packagesQ.data, q]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Admin"
        title="Packages"
        description={
          <>
            <Package className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-brand" />
            Every connector package registered with the control plane.
            Publishing a new wheel is a CLI flow (
            <code className="rounded bg-muted px-1 font-mono text-[11px]">
              cf pkg publish
            </code>
            ); from here you can move existing versions along the
            lifecycle state machine.
          </>
        }
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => packagesQ.refetch()}
            disabled={packagesQ.isFetching}
          >
            <RefreshCw
              className={
                packagesQ.isFetching
                  ? "mr-2 h-4 w-4 animate-spin"
                  : "mr-2 h-4 w-4"
              }
            />
            Refresh
          </Button>
        }
      />

      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <div className="relative min-w-0 flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              placeholder="Search by name, vendor, or display name"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              className="pl-9"
            />
          </div>
          <div className="text-xs text-muted-foreground">
            {rows.length} of {packagesQ.data?.length ?? 0}
          </div>
        </div>

        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="w-10 px-2 py-2" />
              <th className="px-4 py-2 text-left font-medium">Name</th>
              <th className="px-4 py-2 text-left font-medium">Display</th>
              <th className="px-4 py-2 text-left font-medium">Vendor</th>
              <th className="px-4 py-2 text-left font-medium">Registered</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((p) => (
              <PackageRows
                key={p.name}
                pkg={p}
                expanded={expanded === p.name}
                onToggle={() =>
                  setExpanded(expanded === p.name ? null : p.name)
                }
              />
            ))}
          </tbody>
        </table>

        {packagesQ.isLoading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading packages&hellip;
          </div>
        ) : packagesQ.isError ? (
          <div className="space-y-1 py-12 text-center text-sm">
            <div className="text-destructive">Failed to load packages.</div>
            <div className="text-muted-foreground">
              {packagesQ.error?.message ?? "Unknown error."}
            </div>
          </div>
        ) : rows.length === 0 ? (
          <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <Package className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {q.trim()
                ? "No matches."
                : "No packages registered yet."}
            </div>
          </div>
        ) : null}
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Row with an expandable versions drilldown. Kept as a single tbody
// group so we can render the versions inline as a nested table
// without breaking row striping.
// ---------------------------------------------------------------------------

function PackageRows({
  pkg,
  expanded,
  onToggle,
}: {
  pkg: ConnectorPackage;
  expanded: boolean;
  onToggle: () => void;
}) {
  return (
    <>
      <tr className="cursor-pointer hover:bg-muted/30" onClick={onToggle}>
        <td className="px-2 py-3 text-muted-foreground">
          {expanded ? (
            <ChevronDown className="h-4 w-4" />
          ) : (
            <ChevronRight className="h-4 w-4" />
          )}
        </td>
        <td className="px-4 py-3">
          <code className="rounded bg-muted px-2 py-0.5 font-mono text-xs">
            {pkg.name}
          </code>
        </td>
        <td className="px-4 py-3 font-medium">{pkg.display_name}</td>
        <td className="px-4 py-3 text-muted-foreground">{pkg.vendor}</td>
        <td className="px-4 py-3 text-muted-foreground">
          {formatRelative(pkg.created_at)}
        </td>
      </tr>
      {expanded && (
        <tr>
          <td colSpan={5} className="bg-muted/20 px-4 py-3">
            <VersionsPanel name={pkg.name} />
          </td>
        </tr>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Versions sub-table — one row per version, with a lifecycle action
// dialog gating every transition.
// ---------------------------------------------------------------------------

function VersionsPanel({ name }: { name: string }) {
  const versionsQ = useConnectorVersions(name);

  if (versionsQ.isPending) {
    return (
      <div className="py-2 text-xs text-muted-foreground">
        Loading versions&hellip;
      </div>
    );
  }
  if (versionsQ.isError) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Failed to load versions</AlertTitle>
        <AlertDescription>
          {versionsQ.error?.message ?? "Unknown error."}
        </AlertDescription>
      </Alert>
    );
  }
  const versions = versionsQ.data ?? [];
  if (versions.length === 0) {
    return (
      <div className="py-2 text-xs text-muted-foreground">
        No versions published yet.
      </div>
    );
  }

  return (
    <table className="w-full text-xs">
      <thead className="text-[10px] uppercase tracking-wider text-muted-foreground">
        <tr>
          <th className="px-2 py-1 text-left font-medium">Version</th>
          <th className="px-2 py-1 text-left font-medium">Lifecycle</th>
          <th className="px-2 py-1 text-left font-medium">Signature</th>
          <th className="px-2 py-1 text-left font-medium">Wheel</th>
          <th className="px-2 py-1 text-left font-medium">Registered</th>
          <th className="w-32 px-2 py-1" />
        </tr>
      </thead>
      <tbody className="divide-y divide-border/60">
        {versions.map((v) => (
          <VersionRow key={v.id} v={v} />
        ))}
      </tbody>
    </table>
  );
}

function VersionRow({ v }: { v: ConnectorVersion }) {
  const [open, setOpen] = useState(false);
  return (
    <tr className="hover:bg-background/60">
      <td className="px-2 py-2 font-mono">v{v.version}</td>
      <td className="px-2 py-2">
        <Badge variant="outline" className={lifecycleTone(v.lifecycle)}>
          {v.lifecycle}
        </Badge>
      </td>
      <td className="px-2 py-2 text-muted-foreground">
        {v.signature_verified ? "verified" : "unverified"}
        {v.signature_verifier ? ` (${v.signature_verifier})` : ""}
      </td>
      <td className="px-2 py-2 font-mono text-muted-foreground">
        {v.wheel_filename ?? "—"}
      </td>
      <td className="px-2 py-2 text-muted-foreground">
        {formatRelative(v.created_at)}
      </td>
      <td className="px-2 py-2 text-right">
        <AlertDialog open={open} onOpenChange={setOpen}>
          <AlertDialogTrigger asChild>
            <Button variant="outline" size="sm">
              Lifecycle
            </Button>
          </AlertDialogTrigger>
          <LifecycleDialog
            v={v}
            onSuccess={() => setOpen(false)}
          />
        </AlertDialog>
      </td>
    </tr>
  );
}

// ---------------------------------------------------------------------------
// Lifecycle transition dialog. AlertDialog because RETIRED is
// terminal and DEPRECATED changes deployment behaviour — every
// transition deserves an explicit confirm.
// ---------------------------------------------------------------------------

function LifecycleDialog({
  v,
  onSuccess,
}: {
  v: ConnectorVersion;
  onSuccess: () => void;
}) {
  const mutM = useLifecyclePackage();
  const [target, setTarget] = useState<LifecycleTarget>(
    (v.lifecycle.toUpperCase() as LifecycleTarget) ?? "DRAFT",
  );

  const noop = target === v.lifecycle.toUpperCase();

  return (
    <AlertDialogContent>
      <AlertDialogHeader>
        <AlertDialogTitle>
          Transition{" "}
          <code className="rounded bg-muted px-1 text-xs">
            {v.package_name} v{v.version}
          </code>
        </AlertDialogTitle>
        <AlertDialogDescription asChild>
          <div className="space-y-2">
            <div>
              Current state:{" "}
              <Badge variant="outline" className={lifecycleTone(v.lifecycle)}>
                {v.lifecycle}
              </Badge>
            </div>
            <div className="text-muted-foreground">
              The state machine on the server enforces which
              transitions are legal from the current state; an
              illegal choice returns 409 and appears below.
              <br />
              <strong>RETIRED</strong> is terminal — after retiring, new
              deployments referencing this version are refused.
            </div>
          </div>
        </AlertDialogDescription>
      </AlertDialogHeader>

      <div className="space-y-1.5">
        <Label htmlFor="lifecycle-target">Target</Label>
        <Select
          value={target}
          onValueChange={(x) => setTarget(x as LifecycleTarget)}
        >
          <SelectTrigger id="lifecycle-target">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {LIFECYCLES.map((s) => (
              <SelectItem key={s} value={s}>
                {s}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {mutM.isError && (
        <Alert variant="destructive">
          <AlertTitle>Transition rejected</AlertTitle>
          <AlertDescription>
            {mutM.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      )}

      <AlertDialogFooter>
        <AlertDialogCancel disabled={mutM.isPending}>Cancel</AlertDialogCancel>
        <AlertDialogAction
          disabled={mutM.isPending || noop}
          onClick={(e) => {
            e.preventDefault();
            mutM.mutate(
              {
                name: v.package_name,
                version: v.version,
                body: { target },
              },
              { onSuccess: () => onSuccess() },
            );
          }}
        >
          {mutM.isPending ? "Applying…" : `Move to ${target}`}
        </AlertDialogAction>
      </AlertDialogFooter>
    </AlertDialogContent>
  );
}
