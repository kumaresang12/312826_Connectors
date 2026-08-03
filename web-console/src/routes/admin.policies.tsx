/**
 * Route: /admin/policies — page 11.7 of the console (Batch C5, slice C5.1).
 *
 * Wiring plan reference: docs/web-console/UI.md row 11.7 and Batch C5 planning
 * block ("advanced surfaces, P3"). First slice of C5; the batch is
 * intentionally row-by-row rather than a batch commit, since not
 * every C5 row is required for GA.
 *
 * Server endpoints (all shipped — see
 * services/control-plane-api/src/control_plane_api/routers/policies.py):
 *   - GET    /v1/policies/bundles                    → usePolicyBundles
 *   - GET    /v1/policies/bundles/{name}             → usePolicyBundle
 *   - PUT    /v1/policies/bundles/{name}             → useUpsertPolicyBundle
 *   - DELETE /v1/policies/bundles/{name}             → useDeletePolicyBundle
 *   - POST   /v1/policies/evaluate                   → useEvaluatePolicy
 *
 * A bundle is either **global** (tenant_id null — fallback for every
 * tenant) or **tenant-scoped** (tenant_id set). The resolver on the
 * server falls back tenant → global on evaluate, so the same
 * `package` name can be defined in two scopes without collision. We
 * mirror that in the UI: rows are grouped Global / <tenant> so an
 * operator sees exactly which layer of the fallback stack they're
 * touching.
 *
 * Row actions:
 *   - Edit     — re-uses the Create dialog form, prefilled. Name and
 *                scope are locked (server keys on (tenant_id, name)).
 *   - Delete   — AlertDialog confirm, no typed reason (parity with
 *                admin.settings.tsx's DeleteSettingDialog).
 *   - Evaluate — opens the dry-run dialog with the bundle preselected;
 *                shows `allow` + `reasons` inline. Never writes to
 *                cache — the response is transient dialog state.
 *
 * The Rego source editor is a monospace Textarea with a mild size
 * hint; malformed source round-trips as a 400 and surfaces via
 * `mutation.error?.detail`. No client-side Rego parser — we let the
 * server's cf-policy compiler be the single source of truth.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  FileText,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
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
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  useDeletePolicyBundle,
  useEvaluatePolicy,
  usePolicyBundles,
  useUpsertPolicyBundle,
} from "@/lib/api/hooks";
import {
  PolicyBundleUpsertSchema,
  type PolicyBundle,
  type PolicyEvaluateResponse,
} from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/admin/policies")({
  head: () => ({
    meta: [
      { title: "Policies · plumbr" },
      {
        name: "description",
        content:
          "OPA / Rego-subset policy bundles — global fallbacks and tenant overrides for the control plane's deny-by-default engine.",
      },
    ],
  }),
  component: AdminPoliciesPage,
});

// Server-side pattern from control_plane_api.schemas.PolicyBundleUpsert.
const NAME_PATTERN = /^[a-z0-9][a-z0-9._\-]{0,127}$/;
const PACKAGE_PATTERN = /^[a-z][a-z0-9_.]*$/;

/**
 * The server sets `bundle.id = resolve_bundle_id(tenant_id, name)`:
 * global bundles have `id === name`, tenant-scoped bundles have
 * `id === "${tenant_id}::${name}"`. We derive the human name here
 * for row rendering + delete keys.
 */
function bundleName(bundle: PolicyBundle): string {
  const idx = bundle.id.indexOf("::");
  return idx === -1 ? bundle.id : bundle.id.slice(idx + 2);
}

function scopeLabel(bundle: PolicyBundle): string {
  return bundle.tenant_id ? bundle.tenant_id : "Global";
}


// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function AdminPoliciesPage() {
  const bundlesQ = usePolicyBundles({ include_global: true });
  const [q, setQ] = useState("");
  const [createOpen, setCreateOpen] = useState(false);

  const rows = useMemo(() => {
    const all = bundlesQ.data ?? [];
    const needle = q.trim().toLowerCase();
    if (!needle) return all;
    return all.filter(
      (b) =>
        bundleName(b).toLowerCase().includes(needle) ||
        b.package.toLowerCase().includes(needle) ||
        (b.description ?? "").toLowerCase().includes(needle) ||
        (b.tenant_id ?? "global").toLowerCase().includes(needle),
    );
  }, [bundlesQ.data, q]);

  // Group by scope: "Global" first (fallback layer), then one card
  // per tenant in the order the server returned them.
  const byScope = useMemo(() => {
    const acc = new Map<string, PolicyBundle[]>();
    for (const b of rows) {
      const key = b.tenant_id ?? "";
      const list = acc.get(key) ?? [];
      list.push(b);
      acc.set(key, list);
    }
    return acc;
  }, [rows]);

  const orderedScopeKeys = useMemo(() => {
    const keys = Array.from(byScope.keys());
    // Global (empty-string key) first; tenants alphabetical.
    keys.sort((a, b) => {
      if (a === "") return -1;
      if (b === "") return 1;
      return a.localeCompare(b);
    });
    return keys;
  }, [byScope]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Admin"
        title="Policies"
        description={
          <>
            <ShieldCheck className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-brand" />
            OPA-style bundles for the control plane's deny-by-default
            policy engine. Bundles are either{" "}
            <strong>global</strong> (fallback for every tenant) or{" "}
            <strong>tenant-scoped</strong>; the engine falls back
            tenant → global on evaluate.
          </>
        }
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => bundlesQ.refetch()}
              disabled={bundlesQ.isFetching}
            >
              <RefreshCw
                className={
                  bundlesQ.isFetching
                    ? "mr-2 h-4 w-4 animate-spin"
                    : "mr-2 h-4 w-4"
                }
              />
              Refresh
            </Button>
            <Dialog open={createOpen} onOpenChange={setCreateOpen}>
              <DialogTrigger asChild>
                <Button size="sm">
                  <Plus className="mr-2 h-4 w-4" />
                  New bundle
                </Button>
              </DialogTrigger>
              <BundleDialog
                mode="create"
                onSuccess={() => setCreateOpen(false)}
              />
            </Dialog>
          </div>
        }
      />

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            placeholder="Search by name, package, tenant, or description"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            className="pl-9"
          />
        </div>
        <div className="text-xs text-muted-foreground">
          {rows.length} of {bundlesQ.data?.length ?? 0}
        </div>
      </div>

      {bundlesQ.isError && (
        <Alert variant="destructive">
          <AlertTitle>Failed to load policy bundles</AlertTitle>
          <AlertDescription>
            {bundlesQ.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      )}

      {bundlesQ.isLoading ? (
        <div className="py-12 text-center text-sm text-muted-foreground">
          Loading policy bundles&hellip;
        </div>
      ) : rows.length === 0 ? (
        <Card>
          <CardContent className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <FileText className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {q.trim()
                ? "No matches."
                : "No policy bundles yet. Click New bundle to create one."}
            </div>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-4">
          {orderedScopeKeys.map((scopeKey) => (
            <ScopeCard
              key={scopeKey || "__global__"}
              scopeKey={scopeKey}
              rows={byScope.get(scopeKey) ?? []}
            />
          ))}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// One card per scope (Global or a specific tenant).
// ---------------------------------------------------------------------------

function ScopeCard({
  scopeKey,
  rows,
}: {
  scopeKey: string;
  rows: PolicyBundle[];
}) {
  const isGlobal = scopeKey === "";
  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between">
          <div>
            <CardTitle className="flex items-center gap-2">
              {isGlobal ? "Global" : scopeKey}
              <Badge variant={isGlobal ? "secondary" : "outline"}>
                {rows.length} {rows.length === 1 ? "bundle" : "bundles"}
              </Badge>
            </CardTitle>
            <CardDescription>
              {isGlobal
                ? "Fallback bundles usable by every tenant that doesn't override the same package."
                : `Overrides for tenant ${scopeKey}. Wins over any global bundle with the same package.`}
            </CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-2">
        {rows.map((bundle) => (
          <BundleRow key={bundle.id} bundle={bundle} />
        ))}
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// A single bundle row: name + package + description + actions.
// ---------------------------------------------------------------------------

function BundleRow({ bundle }: { bundle: PolicyBundle }) {
  const [editOpen, setEditOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [evaluateOpen, setEvaluateOpen] = useState(false);
  const name = bundleName(bundle);

  return (
    <div className="flex flex-wrap items-start gap-3 rounded-md border border-border/60 bg-background/60 p-3">
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <code className="rounded bg-muted px-1.5 py-0.5 text-xs font-medium">
            {name}
          </code>
          <Badge variant="outline" className="font-mono text-[10px]">
            package {bundle.package}
          </Badge>
          <span className="text-[11px] text-muted-foreground">
            created {formatRelative(bundle.created_at)}
          </span>
        </div>
        {bundle.description ? (
          <div className="text-sm text-muted-foreground">
            {bundle.description}
          </div>
        ) : null}
        <details className="pt-1">
          <summary className="cursor-pointer text-[11px] text-muted-foreground hover:text-foreground">
            View Rego source ({bundle.source.length.toLocaleString()} chars)
          </summary>
          <pre className="mt-2 max-h-64 overflow-auto rounded bg-muted/60 p-2 text-[11px] leading-snug">
            {bundle.source}
          </pre>
        </details>
      </div>
      <div className="flex flex-shrink-0 items-center gap-1">
        <Dialog open={evaluateOpen} onOpenChange={setEvaluateOpen}>
          <DialogTrigger asChild>
            <Button size="sm" variant="ghost" title="Evaluate">
              <Play className="h-4 w-4" />
            </Button>
          </DialogTrigger>
          <EvaluateDialog bundle={bundle} onClose={() => setEvaluateOpen(false)} />
        </Dialog>
        <Dialog open={editOpen} onOpenChange={setEditOpen}>
          <DialogTrigger asChild>
            <Button size="sm" variant="ghost" title="Edit">
              <Pencil className="h-4 w-4" />
            </Button>
          </DialogTrigger>
          <BundleDialog
            mode="edit"
            bundle={bundle}
            onSuccess={() => setEditOpen(false)}
          />
        </Dialog>
        <AlertDialog open={deleteOpen} onOpenChange={setDeleteOpen}>
          <Button
            size="sm"
            variant="ghost"
            title="Delete"
            onClick={() => setDeleteOpen(true)}
          >
            <Trash2 className="h-4 w-4 text-destructive" />
          </Button>
          <DeleteBundleDialog
            bundle={bundle}
            onClose={() => setDeleteOpen(false)}
          />
        </AlertDialog>
      </div>
    </div>
  );
}


// ---------------------------------------------------------------------------
// Create / Edit dialog — shared form.
// ---------------------------------------------------------------------------

function BundleDialog({
  mode,
  bundle,
  onSuccess,
}: {
  mode: "create" | "edit";
  bundle?: PolicyBundle;
  onSuccess: () => void;
}) {
  const upsertM = useUpsertPolicyBundle();
  const isEdit = mode === "edit" && bundle !== undefined;

  const [name, setName] = useState(isEdit ? bundleName(bundle!) : "");
  const [tenantId, setTenantId] = useState(
    isEdit ? (bundle!.tenant_id ?? "") : "",
  );
  const [pkg, setPkg] = useState(isEdit ? bundle!.package : "");
  const [description, setDescription] = useState(
    isEdit ? bundle!.description : "",
  );
  const [source, setSource] = useState(isEdit ? bundle!.source : "");
  const [clientError, setClientError] = useState<string | null>(null);

  function submit() {
    setClientError(null);
    if (!NAME_PATTERN.test(name)) {
      setClientError(
        "Bundle name must match /^[a-z0-9][a-z0-9._-]{0,127}$/.",
      );
      return;
    }
    if (!PACKAGE_PATTERN.test(pkg)) {
      setClientError(
        "Package must start with a lower-case letter; a-z 0-9 _ . only.",
      );
      return;
    }
    const parsed = PolicyBundleUpsertSchema.safeParse({
      tenant_id: tenantId.trim() === "" ? null : tenantId.trim(),
      description,
      package: pkg,
      source,
    });
    if (!parsed.success) {
      setClientError(parsed.error.issues[0]?.message ?? "Invalid input.");
      return;
    }
    upsertM.mutate(
      { name, body: parsed.data },
      { onSuccess: () => onSuccess() },
    );
  }

  return (
    <DialogContent className="max-w-3xl">
      <DialogHeader>
        <DialogTitle>
          {isEdit ? `Edit bundle ${bundleName(bundle!)}` : "New policy bundle"}
        </DialogTitle>
        <DialogDescription>
          {isEdit
            ? "Update the Rego source or description. Name and tenant scope are keyed on the server and cannot be changed here — delete and recreate to move a bundle between scopes."
            : "Create or replace an OPA-style policy bundle. The server re-compiles the Rego source; malformed source is rejected with a 400."}
        </DialogDescription>
      </DialogHeader>
      <div className="space-y-3">
        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1">
            <Label htmlFor="bundle-name">Name</Label>
            <Input
              id="bundle-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="egress"
              disabled={isEdit}
              autoFocus={!isEdit}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="bundle-tenant">Tenant (blank = global)</Label>
            <Input
              id="bundle-tenant"
              value={tenantId}
              onChange={(e) => setTenantId(e.target.value)}
              placeholder="acme"
              disabled={isEdit}
            />
          </div>
        </div>
        <div className="space-y-1">
          <Label htmlFor="bundle-package">Package</Label>
          <Input
            id="bundle-package"
            value={pkg}
            onChange={(e) => setPkg(e.target.value)}
            placeholder="egress"
            className="font-mono text-sm"
          />
          <p className="text-[11px] text-muted-foreground">
            The Rego package this bundle exports. Must match the{" "}
            <code>package …</code> declaration in the source.
          </p>
        </div>
        <div className="space-y-1">
          <Label htmlFor="bundle-description">Description</Label>
          <Input
            id="bundle-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="What this bundle guards"
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="bundle-source">Rego source</Label>
          <Textarea
            id="bundle-source"
            value={source}
            onChange={(e) => setSource(e.target.value)}
            rows={14}
            className="font-mono text-[12px] leading-snug"
            placeholder={"package egress\n\nallow {\n  input.method == \"GET\"\n}"}
          />
        </div>
        {clientError && (
          <Alert variant="destructive">
            <AlertDescription>{clientError}</AlertDescription>
          </Alert>
        )}
        {upsertM.isError && (
          <Alert variant="destructive">
            <AlertTitle>Server rejected the bundle</AlertTitle>
            <AlertDescription>
              {upsertM.error?.detail ?? upsertM.error?.message ?? "Unknown error."}
            </AlertDescription>
          </Alert>
        )}
      </div>
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline" size="sm">
            Cancel
          </Button>
        </DialogClose>
        <Button size="sm" onClick={submit} disabled={upsertM.isPending}>
          {upsertM.isPending
            ? "Saving…"
            : isEdit
              ? "Save changes"
              : "Create bundle"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}

// ---------------------------------------------------------------------------
// Delete confirmation.
// ---------------------------------------------------------------------------

function DeleteBundleDialog({
  bundle,
  onClose,
}: {
  bundle: PolicyBundle;
  onClose: () => void;
}) {
  const deleteM = useDeletePolicyBundle();
  const name = bundleName(bundle);

  function confirm() {
    deleteM.mutate(
      { name, tenant_id: bundle.tenant_id ?? undefined },
      { onSuccess: () => onClose() },
    );
  }

  return (
    <AlertDialogContent>
      <AlertDialogHeader>
        <AlertDialogTitle>Delete bundle {name}?</AlertDialogTitle>
        <AlertDialogDescription>
          {bundle.tenant_id
            ? `This will remove the ${bundle.tenant_id}-scoped override for package ${bundle.package}. Any subsequent evaluate will fall back to the global bundle (if one exists) or deny by default.`
            : `This will remove the global bundle for package ${bundle.package}. Any tenant without its own override will start denying by default.`}
        </AlertDialogDescription>
      </AlertDialogHeader>
      {deleteM.isError && (
        <Alert variant="destructive">
          <AlertDescription>
            {deleteM.error?.detail ?? deleteM.error?.message ?? "Delete failed."}
          </AlertDescription>
        </Alert>
      )}
      <AlertDialogFooter>
        <AlertDialogCancel onClick={onClose}>Cancel</AlertDialogCancel>
        <AlertDialogAction
          onClick={confirm}
          disabled={deleteM.isPending}
          className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
        >
          {deleteM.isPending ? "Deleting…" : "Delete"}
        </AlertDialogAction>
      </AlertDialogFooter>
    </AlertDialogContent>
  );
}

// ---------------------------------------------------------------------------
// Evaluate dialog — dry-run against a bundle.
// ---------------------------------------------------------------------------

function EvaluateDialog({
  bundle,
  onClose,
}: {
  bundle: PolicyBundle;
  onClose: () => void;
}) {
  const evalM = useEvaluatePolicy();
  const [pkg, setPkg] = useState(bundle.package);
  const [inputJson, setInputJson] = useState("{}");
  const [parseError, setParseError] = useState<string | null>(null);
  const [result, setResult] = useState<PolicyEvaluateResponse | null>(null);

  function submit() {
    setParseError(null);
    let parsedInput: Record<string, unknown> = {};
    const trimmed = inputJson.trim();
    if (trimmed !== "") {
      try {
        const v = JSON.parse(trimmed);
        if (v === null || typeof v !== "object" || Array.isArray(v)) {
          setParseError("Input must be a JSON object.");
          return;
        }
        parsedInput = v as Record<string, unknown>;
      } catch (e) {
        setParseError(
          e instanceof Error ? e.message : "Input is not valid JSON.",
        );
        return;
      }
    }
    evalM.mutate(
      {
        package: pkg,
        input: parsedInput,
        bundle: bundleName(bundle),
        tenant_id: bundle.tenant_id ?? null,
      },
      { onSuccess: (r) => setResult(r) },
    );
  }

  return (
    <DialogContent className="max-w-2xl">
      <DialogHeader>
        <DialogTitle>Evaluate {bundleName(bundle)}</DialogTitle>
        <DialogDescription>
          Dry-run a decision request against this bundle. Never writes
          state — the response is displayed here and discarded on
          close. Scoped to{" "}
          <strong>
            {bundle.tenant_id ? `tenant ${bundle.tenant_id}` : "global"}
          </strong>
          .
        </DialogDescription>
      </DialogHeader>
      <div className="space-y-3">
        <div className="space-y-1">
          <Label htmlFor="eval-package">Package</Label>
          <Input
            id="eval-package"
            value={pkg}
            onChange={(e) => setPkg(e.target.value)}
            className="font-mono text-sm"
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="eval-input">Input (JSON object)</Label>
          <Textarea
            id="eval-input"
            value={inputJson}
            onChange={(e) => setInputJson(e.target.value)}
            rows={8}
            className="font-mono text-[12px] leading-snug"
            placeholder={'{\n  "method": "GET",\n  "path": "/api/users"\n}'}
          />
        </div>
        {parseError && (
          <Alert variant="destructive">
            <AlertDescription>{parseError}</AlertDescription>
          </Alert>
        )}
        {evalM.isError && (
          <Alert variant="destructive">
            <AlertTitle>Evaluate failed</AlertTitle>
            <AlertDescription>
              {evalM.error?.detail ?? evalM.error?.message ?? "Unknown error."}
            </AlertDescription>
          </Alert>
        )}
        {result && (
          <Alert
            variant={result.allow ? "default" : "destructive"}
            className={
              result.allow ? "border-emerald-500/40 bg-emerald-500/10" : ""
            }
          >
            <AlertTitle>
              {result.allow ? "allow = true" : "allow = false"}
            </AlertTitle>
            <AlertDescription>
              {result.reasons.length === 0 ? (
                <span className="text-muted-foreground">No reasons returned.</span>
              ) : (
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  {result.reasons.map((r, i) => (
                    <li key={i} className="font-mono text-[11px]">
                      {r}
                    </li>
                  ))}
                </ul>
              )}
            </AlertDescription>
          </Alert>
        )}
      </div>
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline" size="sm" onClick={onClose}>
            Close
          </Button>
        </DialogClose>
        <Button size="sm" onClick={submit} disabled={evalM.isPending}>
          {evalM.isPending ? "Evaluating…" : "Evaluate"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}
