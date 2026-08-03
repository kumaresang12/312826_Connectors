/**
 * Route: /admin/quotas — page 11.2 of the console (Batch C5).
 *
 * Wiring plan reference: docs/web-console/UI.md row 11.2 and Batch C5 status block
 * ("C5.2 — 11.2 admin.quotas.tsx").
 *
 * TanStack file routing maps `admin.quotas.tsx` → `/admin/quotas`.
 * Slots into the existing "Admin" sidebar group next to Tenants,
 * Packages, Policies, Settings, System (see app-sidebar.tsx).
 *
 * Server endpoints (all shipped in Phase 5.2 — see
 * services/control-plane-api/src/control_plane_api/routers/quotas.py
 * and services/scheduler/src/scheduler/redis_buckets.py):
 *
 *   - GET    /v1/tenants/{tenant_id}/quota                 → useTenantQuota
 *   - PUT    /v1/tenants/{tenant_id}/quota                 → useSetTenantDefaultQuota
 *   - DELETE /v1/tenants/{tenant_id}/quota                 → useDeleteTenantDefaultQuota
 *   - PUT    /v1/tenants/{tenant_id}/quota/{connector}     → useSetConnectorQuotaOverride
 *   - DELETE /v1/tenants/{tenant_id}/quota/{connector}     → useDeleteConnectorQuotaOverride
 *
 * What "quota" means here.
 *   A per-tenant token bucket: `capacity` is the max burst the
 *   scheduler will admit before backpressuring, and `refill_rate` is
 *   how many tokens per second flow back in. There is at most one
 *   tenant-wide default row (`connector = null`) and any number of
 *   per-connector overrides that win over the default for the named
 *   connector. Both are floats; both must be strictly positive
 *   (server enforces `> 0`).
 *
 * Tenant scoping.
 *   Quotas are per-tenant so this page reads `getActiveTenant()` and
 *   falls back to DEFAULT_TENANT_ID ("dev") — same C2 convention as
 *   secrets.tsx / audit.tsx / settings.tsx. To edit a different
 *   tenant's quotas, switch tenants via the topbar switcher; the
 *   whole page re-queries automatically because the switcher calls
 *   `queryClient.clear()` on switch.
 *
 * Connector-override dropdown.
 *   The Add-override dialog seeds its connector <Select> from
 *   `useConnectorPackages()` so operators pick from packages the
 *   control plane actually knows about. The server does not require
 *   the name to match a registered package (any string is accepted),
 *   so we also allow free-text entry via a fallback Input — mirrors
 *   the "known list + escape hatch" pattern from the wizard.
 *
 * Delete is a two-step AlertDialog confirm (parity with the delete
 * flows in admin.settings and admin.policies). Setting a quota to
 * `{0.0, 0.0}` is not a valid substitute for deletion — the server
 * rejects non-positive values with 422 — so operators must delete
 * explicitly. That aligns with the server's audit-log semantics
 * (`quota.set` vs `quota.delete` are two distinct actions).
 *
 * A note on cache invalidation. Every mutation invalidates
 * `qk.tenantQuota(tenant_id)` — the whole snapshot — rather than a
 * granular per-row key. The router atomically re-derives the
 * snapshot from the registry on every GET; there's no per-row cache
 * entry to update, so a single re-fetch is both correct and cheap.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  Building2,
  Gauge,
  MoreHorizontal,
  Pencil,
  Plus,
  RefreshCw,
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
import { Card } from "@/components/ui/card";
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
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { getActiveTenant } from "@/lib/api/client";
import {
  useConnectorPackages,
  useDeleteConnectorQuotaOverride,
  useDeleteTenantDefaultQuota,
  useSetConnectorQuotaOverride,
  useSetTenantDefaultQuota,
  useTenantQuota,
} from "@/lib/api/hooks";
import type { Quota, TenantQuotaSnapshot } from "@/lib/api/schemas";
import { QuotaUpsertSchema } from "@/lib/api/schemas";

// Same fallback used by every C2 tenant-scoped page. Kept as a
// local const rather than a shared symbol so a future move to a
// tenant router param is a one-file change.
const DEFAULT_TENANT_ID = "dev";

export const Route = createFileRoute("/admin/quotas")({
  head: () => ({
    meta: [
      { title: "Quotas · plumbr" },
      {
        name: "description",
        content:
          "Per-tenant token-bucket quotas that gate the scheduler's admission control.",
      },
    ],
  }),
  component: AdminQuotasPage,
});


// ---------------------------------------------------------------------------
// Small pure helpers.
// ---------------------------------------------------------------------------

/** Compute the effective steady-state max in-flight per hour, purely for humans. */
function formatBurst(quota: Quota): string {
  return `burst ${quota.capacity}, refill ${quota.refill_rate}/s`;
}

/**
 * Parse a form value ("3" or "3.5") into a number, tolerating leading
 * / trailing whitespace. Returns `NaN` on empty or malformed input so
 * downstream Zod validation runs uniformly.
 */
function parseNumeric(s: string): number {
  const trimmed = s.trim();
  if (!trimmed) return Number.NaN;
  const n = Number(trimmed);
  return Number.isFinite(n) ? n : Number.NaN;
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function AdminQuotasPage() {
  const tenantId = getActiveTenant() ?? DEFAULT_TENANT_ID;
  const quotaQ = useTenantQuota(tenantId);
  const packagesQ = useConnectorPackages();

  // Sorted view of the (connector -> quota) override map. Server
  // returns an unordered dict; alphabetise so re-renders don't
  // reshuffle rows.
  const overrideRows = useMemo(() => {
    const conns = quotaQ.data?.connectors ?? {};
    return Object.entries(conns).sort(([a], [b]) => a.localeCompare(b));
  }, [quotaQ.data]);

  const [editDefaultOpen, setEditDefaultOpen] = useState(false);
  const [addOverrideOpen, setAddOverrideOpen] = useState(false);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Admin"
        title="Quotas"
        description={
          <>
            <Gauge className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-brand" />
            Token-bucket quotas the scheduler checks before admitting a
            run. Set a tenant-wide default and, optionally, per-connector
            overrides. Switch the active tenant from the topbar to edit
            a different tenant&rsquo;s quotas.
          </>
        }
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => quotaQ.refetch()}
              disabled={quotaQ.isFetching}
            >
              <RefreshCw
                className={
                  quotaQ.isFetching
                    ? "mr-2 h-4 w-4 animate-spin"
                    : "mr-2 h-4 w-4"
                }
              />
              Refresh
            </Button>
          </div>
        }
      />

      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        <Building2 className="h-3.5 w-3.5" />
        <span>Tenant</span>
        <code className="rounded bg-muted px-2 py-0.5 font-mono">
          {tenantId}
        </code>
      </div>

      {quotaQ.isError ? (
        <Alert variant="destructive">
          <AlertTitle>Failed to load quotas.</AlertTitle>
          <AlertDescription>
            {quotaQ.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      ) : null}

      {/* Default row ------------------------------------------------- */}
      <Card className="p-6">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h2 className="font-display text-lg font-semibold">
                Tenant default
              </h2>
              {quotaQ.data?.default ? (
                <Badge
                  variant="outline"
                  className="border-brand/40 bg-brand-soft text-brand"
                >
                  Set
                </Badge>
              ) : (
                <Badge variant="outline" className="text-muted-foreground">
                  Unset
                </Badge>
              )}
            </div>
            <p className="mt-1 max-w-2xl text-sm text-muted-foreground">
              Applies to every connector unless a per-connector
              override below wins. Leaving this unset lets the
              scheduler&rsquo;s process-wide defaults apply.
            </p>
            {quotaQ.data?.default ? (
              <div className="mt-4 flex items-center gap-6 text-sm">
                <QuotaStat
                  label="Capacity"
                  value={quotaQ.data.default.capacity}
                  suffix="tokens"
                />
                <QuotaStat
                  label="Refill rate"
                  value={quotaQ.data.default.refill_rate}
                  suffix="tokens/s"
                />
                <div className="text-xs text-muted-foreground">
                  {formatBurst(quotaQ.data.default)}
                </div>
              </div>
            ) : null}
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <Dialog
              open={editDefaultOpen}
              onOpenChange={setEditDefaultOpen}
            >
              <DialogTrigger asChild>
                <Button size="sm" variant="outline">
                  <Pencil className="mr-2 h-4 w-4" />
                  {quotaQ.data?.default ? "Edit" : "Set default"}
                </Button>
              </DialogTrigger>
              <EditDefaultDialog
                tenantId={tenantId}
                initial={quotaQ.data?.default ?? null}
                onSuccess={() => setEditDefaultOpen(false)}
              />
            </Dialog>
            {quotaQ.data?.default ? (
              <DeleteDefaultButton tenantId={tenantId} />
            ) : null}
          </div>
        </div>
      </Card>

      {/* Overrides table ------------------------------------------- */}
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <div className="min-w-0 flex-1">
            <div className="font-display text-sm font-semibold">
              Per-connector overrides
            </div>
            <div className="text-xs text-muted-foreground">
              Win over the tenant default for the named connector only.
            </div>
          </div>
          <div className="text-xs text-muted-foreground">
            {overrideRows.length} override{overrideRows.length === 1 ? "" : "s"}
          </div>
          <Dialog open={addOverrideOpen} onOpenChange={setAddOverrideOpen}>
            <DialogTrigger asChild>
              <Button size="sm">
                <Plus className="mr-2 h-4 w-4" />
                Add override
              </Button>
            </DialogTrigger>
            <AddOverrideDialog
              tenantId={tenantId}
              existing={new Set(overrideRows.map(([c]) => c))}
              packageNames={(packagesQ.data ?? []).map((p) => p.name)}
              onSuccess={() => setAddOverrideOpen(false)}
            />
          </Dialog>
        </div>

        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">Connector</th>
              <th className="px-4 py-2 text-right font-medium">Capacity</th>
              <th className="px-4 py-2 text-right font-medium">
                Refill rate (/s)
              </th>
              <th className="w-10 px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {overrideRows.map(([connector, quota]) => (
              <OverrideRow
                key={connector}
                tenantId={tenantId}
                connector={connector}
                quota={quota}
              />
            ))}
          </tbody>
        </table>

        {quotaQ.isLoading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading quotas&hellip;
          </div>
        ) : overrideRows.length === 0 && !quotaQ.isError ? (
          <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <Gauge className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              No per-connector overrides. The tenant default applies to
              every connector.
            </div>
          </div>
        ) : null}
      </Card>
    </div>
  );
}


// ---------------------------------------------------------------------------
// Building blocks
// ---------------------------------------------------------------------------

function QuotaStat(props: {
  label: string;
  value: number;
  suffix: string;
}) {
  return (
    <div className="flex flex-col gap-0.5">
      <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
        {props.label}
      </div>
      <div className="font-mono text-base">
        {props.value}
        <span className="ml-1 text-xs text-muted-foreground">
          {props.suffix}
        </span>
      </div>
    </div>
  );
}

function OverrideRow(props: {
  tenantId: string;
  connector: string;
  quota: Quota;
}) {
  const { tenantId, connector, quota } = props;
  const [editOpen, setEditOpen] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const deleteM = useDeleteConnectorQuotaOverride();

  return (
    <tr className="hover:bg-muted/30">
      <td className="px-4 py-3">
        <code className="rounded bg-muted px-2 py-0.5 font-mono text-xs">
          {connector}
        </code>
      </td>
      <td className="px-4 py-3 text-right font-mono">{quota.capacity}</td>
      <td className="px-4 py-3 text-right font-mono">{quota.refill_rate}</td>
      <td className="px-4 py-3">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="sm" className="h-8 w-8 p-0">
              <MoreHorizontal className="h-4 w-4" />
              <span className="sr-only">Row actions</span>
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={() => setEditOpen(true)}>
              <Pencil className="mr-2 h-4 w-4" />
              Edit
            </DropdownMenuItem>
            <DropdownMenuItem
              onSelect={() => setConfirmOpen(true)}
              className="text-destructive focus:text-destructive"
            >
              <Trash2 className="mr-2 h-4 w-4" />
              Delete
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>

        <Dialog open={editOpen} onOpenChange={setEditOpen}>
          <EditOverrideDialog
            tenantId={tenantId}
            connector={connector}
            initial={quota}
            onSuccess={() => setEditOpen(false)}
          />
        </Dialog>

        <AlertDialog open={confirmOpen} onOpenChange={setConfirmOpen}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>Delete override?</AlertDialogTitle>
              <AlertDialogDescription>
                Removes the per-connector override for{" "}
                <code className="rounded bg-muted px-1 font-mono text-xs">
                  {connector}
                </code>
                . The tenant default (if set) will apply again for this
                connector. The scheduler picks up the change on its next
                admission loop.
              </AlertDialogDescription>
            </AlertDialogHeader>
            {deleteM.error ? (
              <div className="text-sm text-destructive">
                {deleteM.error.message}
              </div>
            ) : null}
            <AlertDialogFooter>
              <AlertDialogCancel disabled={deleteM.isPending}>
                Cancel
              </AlertDialogCancel>
              <AlertDialogAction
                disabled={deleteM.isPending}
                onClick={(e) => {
                  e.preventDefault();
                  deleteM.mutate(
                    { tenant_id: tenantId, connector },
                    { onSuccess: () => setConfirmOpen(false) },
                  );
                }}
              >
                {deleteM.isPending ? "Deleting…" : "Delete override"}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </td>
    </tr>
  );
}

function DeleteDefaultButton({ tenantId }: { tenantId: string }) {
  const [open, setOpen] = useState(false);
  const deleteM = useDeleteTenantDefaultQuota();
  return (
    <AlertDialog open={open} onOpenChange={setOpen}>
      <Button
        size="sm"
        variant="ghost"
        className="text-destructive hover:text-destructive"
        onClick={() => setOpen(true)}
      >
        <Trash2 className="mr-2 h-4 w-4" />
        Clear default
      </Button>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Clear tenant default?</AlertDialogTitle>
          <AlertDialogDescription>
            Removes the tenant-wide token bucket. The scheduler falls
            back to its process-wide defaults for any connector that
            doesn&rsquo;t have a per-connector override.
          </AlertDialogDescription>
        </AlertDialogHeader>
        {deleteM.error ? (
          <div className="text-sm text-destructive">
            {deleteM.error.message}
          </div>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={deleteM.isPending}>
            Cancel
          </AlertDialogCancel>
          <AlertDialogAction
            disabled={deleteM.isPending}
            onClick={(e) => {
              e.preventDefault();
              deleteM.mutate(
                { tenant_id: tenantId },
                { onSuccess: () => setOpen(false) },
              );
            }}
          >
            {deleteM.isPending ? "Clearing…" : "Clear default"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}


// ---------------------------------------------------------------------------
// Dialogs — the three write paths.
//
// The three forms share the same two numeric fields validated against
// `QuotaUpsertSchema`. They diverge only on:
//   - initial values (existing row vs blank),
//   - which mutation to call,
//   - whether a connector selector is present.
// A shared `QuotaFields` component keeps the labels + inline-error
// UX identical across all three flows.
// ---------------------------------------------------------------------------

function QuotaFields(props: {
  capacity: string;
  refillRate: string;
  onCapacity: (v: string) => void;
  onRefillRate: (v: string) => void;
  errors: { capacity?: string; refill_rate?: string };
  disabled?: boolean;
}) {
  const { capacity, refillRate, onCapacity, onRefillRate, errors, disabled } =
    props;
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
      <div className="space-y-1.5">
        <Label htmlFor="q-capacity">Capacity</Label>
        <Input
          id="q-capacity"
          type="number"
          step="any"
          min="0"
          inputMode="decimal"
          placeholder="e.g. 100"
          value={capacity}
          onChange={(e) => onCapacity(e.target.value)}
          disabled={disabled}
          aria-invalid={!!errors.capacity}
        />
        <div className="text-xs text-muted-foreground">
          Max burst the scheduler admits before backpressuring.
        </div>
        {errors.capacity ? (
          <div className="text-xs text-destructive">{errors.capacity}</div>
        ) : null}
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="q-refill">Refill rate (/s)</Label>
        <Input
          id="q-refill"
          type="number"
          step="any"
          min="0"
          inputMode="decimal"
          placeholder="e.g. 10"
          value={refillRate}
          onChange={(e) => onRefillRate(e.target.value)}
          disabled={disabled}
          aria-invalid={!!errors.refill_rate}
        />
        <div className="text-xs text-muted-foreground">
          Tokens per second returning to the bucket.
        </div>
        {errors.refill_rate ? (
          <div className="text-xs text-destructive">{errors.refill_rate}</div>
        ) : null}
      </div>
    </div>
  );
}

/**
 * Client-side validation returning zod's flattened field errors so we
 * can attach messages next to the offending input. Falls back to a
 * form-level string if the server round-trip fails.
 */
function validateUpsert(
  capacity: string,
  refill: string,
): {
  ok: true;
  value: { capacity: number; refill_rate: number };
  errors: Record<string, never>;
} | {
  ok: false;
  errors: { capacity?: string; refill_rate?: string };
} {
  const parsed = QuotaUpsertSchema.safeParse({
    capacity: parseNumeric(capacity),
    refill_rate: parseNumeric(refill),
  });
  if (parsed.success) {
    return { ok: true, value: parsed.data, errors: {} };
  }
  const flat = parsed.error.flatten().fieldErrors;
  return {
    ok: false,
    errors: {
      capacity: flat.capacity?.[0],
      refill_rate: flat.refill_rate?.[0],
    },
  };
}

// -- Edit tenant default ----------------------------------------------------

function EditDefaultDialog(props: {
  tenantId: string;
  initial: Quota | null;
  onSuccess: () => void;
}) {
  const setM = useSetTenantDefaultQuota();
  const [capacity, setCapacity] = useState(
    props.initial ? String(props.initial.capacity) : "",
  );
  const [refill, setRefill] = useState(
    props.initial ? String(props.initial.refill_rate) : "",
  );
  const [errors, setErrors] = useState<{
    capacity?: string;
    refill_rate?: string;
  }>({});

  const submit = () => {
    const v = validateUpsert(capacity, refill);
    if (!v.ok) {
      setErrors(v.errors);
      return;
    }
    setErrors({});
    setM.mutate(
      { tenant_id: props.tenantId, body: v.value },
      { onSuccess: () => props.onSuccess() },
    );
  };

  return (
    <DialogContent className="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>
          {props.initial ? "Edit tenant default" : "Set tenant default"}
        </DialogTitle>
        <DialogDescription>
          Tenant-wide token bucket. Applies to every connector unless
          a per-connector override wins.
        </DialogDescription>
      </DialogHeader>
      <QuotaFields
        capacity={capacity}
        refillRate={refill}
        onCapacity={setCapacity}
        onRefillRate={setRefill}
        errors={errors}
        disabled={setM.isPending}
      />
      {setM.error ? (
        <Alert variant="destructive">
          <AlertTitle>Server rejected the update.</AlertTitle>
          <AlertDescription>{setM.error.message}</AlertDescription>
        </Alert>
      ) : null}
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="ghost" disabled={setM.isPending}>
            Cancel
          </Button>
        </DialogClose>
        <Button onClick={submit} disabled={setM.isPending}>
          {setM.isPending ? "Saving…" : "Save"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}

// -- Edit one connector override --------------------------------------------

function EditOverrideDialog(props: {
  tenantId: string;
  connector: string;
  initial: Quota;
  onSuccess: () => void;
}) {
  const setM = useSetConnectorQuotaOverride();
  const [capacity, setCapacity] = useState(String(props.initial.capacity));
  const [refill, setRefill] = useState(String(props.initial.refill_rate));
  const [errors, setErrors] = useState<{
    capacity?: string;
    refill_rate?: string;
  }>({});

  const submit = () => {
    const v = validateUpsert(capacity, refill);
    if (!v.ok) {
      setErrors(v.errors);
      return;
    }
    setErrors({});
    setM.mutate(
      {
        tenant_id: props.tenantId,
        connector: props.connector,
        body: v.value,
      },
      { onSuccess: () => props.onSuccess() },
    );
  };

  return (
    <DialogContent className="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>Edit override</DialogTitle>
        <DialogDescription>
          Overrides the tenant default for{" "}
          <code className="rounded bg-muted px-1 font-mono text-xs">
            {props.connector}
          </code>{" "}
          only.
        </DialogDescription>
      </DialogHeader>
      <QuotaFields
        capacity={capacity}
        refillRate={refill}
        onCapacity={setCapacity}
        onRefillRate={setRefill}
        errors={errors}
        disabled={setM.isPending}
      />
      {setM.error ? (
        <Alert variant="destructive">
          <AlertTitle>Server rejected the update.</AlertTitle>
          <AlertDescription>{setM.error.message}</AlertDescription>
        </Alert>
      ) : null}
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="ghost" disabled={setM.isPending}>
            Cancel
          </Button>
        </DialogClose>
        <Button onClick={submit} disabled={setM.isPending}>
          {setM.isPending ? "Saving…" : "Save"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}


// -- Add new connector override ---------------------------------------------

function AddOverrideDialog(props: {
  tenantId: string;
  existing: Set<string>;
  packageNames: string[];
  onSuccess: () => void;
}) {
  const setM = useSetConnectorQuotaOverride();
  const [mode, setMode] = useState<"known" | "custom">(
    props.packageNames.length > 0 ? "known" : "custom",
  );
  const [known, setKnown] = useState<string>("");
  const [custom, setCustom] = useState<string>("");
  const [capacity, setCapacity] = useState("");
  const [refill, setRefill] = useState("");
  const [errors, setErrors] = useState<{
    connector?: string;
    capacity?: string;
    refill_rate?: string;
  }>({});

  const connector = (mode === "known" ? known : custom).trim();

  const availableKnown = useMemo(
    () => props.packageNames.filter((n) => !props.existing.has(n)),
    [props.packageNames, props.existing],
  );

  const submit = () => {
    const rowErrors: {
      connector?: string;
      capacity?: string;
      refill_rate?: string;
    } = {};
    if (!connector) {
      rowErrors.connector = "Pick or type a connector name.";
    } else if (props.existing.has(connector)) {
      rowErrors.connector =
        "An override for this connector already exists. Edit it instead.";
    }
    const v = validateUpsert(capacity, refill);
    if (!v.ok) {
      Object.assign(rowErrors, v.errors);
    }
    if (rowErrors.connector || rowErrors.capacity || rowErrors.refill_rate) {
      setErrors(rowErrors);
      return;
    }
    setErrors({});
    // v.ok is true here (checked above via rowErrors), but narrow again
    // for TypeScript.
    if (!v.ok) return;
    setM.mutate(
      {
        tenant_id: props.tenantId,
        connector,
        body: v.value,
      },
      { onSuccess: () => props.onSuccess() },
    );
  };

  return (
    <DialogContent className="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>Add per-connector override</DialogTitle>
        <DialogDescription>
          Overrides the tenant default for one connector only. The
          server accepts any string; the dropdown lists connectors the
          control plane already knows about.
        </DialogDescription>
      </DialogHeader>

      <div className="space-y-4">
        <div className="space-y-1.5">
          <Label>Connector</Label>
          {availableKnown.length > 0 && mode === "known" ? (
            <>
              <Select value={known} onValueChange={setKnown}>
                <SelectTrigger aria-invalid={!!errors.connector}>
                  <SelectValue placeholder="Pick a connector" />
                </SelectTrigger>
                <SelectContent>
                  {availableKnown.map((n) => (
                    <SelectItem key={n} value={n}>
                      {n}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <button
                type="button"
                className="text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
                onClick={() => setMode("custom")}
              >
                Type a name instead
              </button>
            </>
          ) : (
            <>
              <Input
                placeholder="e.g. salesforce-orders"
                value={custom}
                onChange={(e) => setCustom(e.target.value)}
                aria-invalid={!!errors.connector}
              />
              {availableKnown.length > 0 ? (
                <button
                  type="button"
                  className="text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
                  onClick={() => setMode("known")}
                >
                  Pick from known connectors
                </button>
              ) : null}
            </>
          )}
          {errors.connector ? (
            <div className="text-xs text-destructive">{errors.connector}</div>
          ) : null}
        </div>

        <QuotaFields
          capacity={capacity}
          refillRate={refill}
          onCapacity={setCapacity}
          onRefillRate={setRefill}
          errors={{
            capacity: errors.capacity,
            refill_rate: errors.refill_rate,
          }}
          disabled={setM.isPending}
        />
      </div>

      {setM.error ? (
        <Alert variant="destructive">
          <AlertTitle>Server rejected the override.</AlertTitle>
          <AlertDescription>{setM.error.message}</AlertDescription>
        </Alert>
      ) : null}

      <DialogFooter>
        <DialogClose asChild>
          <Button variant="ghost" disabled={setM.isPending}>
            Cancel
          </Button>
        </DialogClose>
        <Button onClick={submit} disabled={setM.isPending}>
          {setM.isPending ? "Adding…" : "Add override"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}

// Belt-and-braces: keep `TenantQuotaSnapshot` alive for a future
// consumer that wants to precompute per-tenant summaries at the
// sidebar level. Not currently referenced — the page reads
// `quotaQ.data` directly — but the type import lands here so a
// downstream refactor doesn't have to re-thread it.
export type _TenantQuotaSnapshot = TenantQuotaSnapshot;
