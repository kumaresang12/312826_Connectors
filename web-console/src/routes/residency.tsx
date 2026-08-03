/**
 * Route: /residency — page 6.3 of the console (Batch C5.10.3).
 *
 * Wiring plan reference: docs/web-console/UI.md row 6.3
 * ("Residency rules — NEW-HOOK, `residency.tsx` (new), P3") and the
 * C5.10.3 status block. Third slice of the C5.10 umbrella
 * (DLP + residency + quarantine).
 *
 * TanStack file routing: `residency.tsx` → `/residency`.
 *
 * Endpoints wired (see services/control-plane-api/src/
 * control_plane_api/routers/residency.py):
 *
 *   - GET    /v1/residency/rules              → useResidencyRules
 *   - POST   /v1/residency/rules              → useCreateResidencyRule
 *   - GET    /v1/residency/rules/{id}         → useResidencyRule
 *   - PUT    /v1/residency/rules/{id}         → useUpsertResidencyRule
 *   - DELETE /v1/residency/rules/{id}         → useDeleteResidencyRule
 *
 * What a residency rule is.
 *   A runtime *override* the scheduler consults before dispatch. The
 *   base residency is declared at publish time on
 *   `ConnectorPackage.residency`; Phase D adds this overlay so ops
 *   can narrow the allowed regions without republishing.
 *
 *   Rule = (tenant, package?, capability?) → allowed_regions[]
 *
 *   Matching is most-specific-first at dispatch:
 *     (tenant, package, capability) > (tenant, package) > (tenant,)
 *
 *   The scheduler intersects `allowed_regions` with the package's
 *   declared residency, so an empty `allowed_regions` means
 *   "deny-all for this scope" and forces the scheduler to reject
 *   dispatch with `deny_reason` (server default: none — the operator
 *   supplies the string).
 *
 * Scope rules (mirrored client-side to catch before the 400):
 *   - `tenant` is required.
 *   - `package` is optional.
 *   - `capability` is optional but REQUIRES a package (a capability
 *     rule without a package would match nothing at dispatch;
 *     residency.py:_validate_scope 400s on it).
 *
 * UI shape (mirrors dlp.policies.tsx — same full-CRUD template):
 *   - PageHeader with Refresh + "Create rule" pair.
 *   - Card containing a search field over tenant/package/capability
 *     and a table one row per rule (scope, allowed regions, active
 *     toggle preview, updated time).
 *   - Row click opens a Sheet drawer showing the full record.
 *   - Row actions: Edit (Dialog reusing the Create form, id locked)
 *     and Delete (AlertDialog confirm).
 *
 * Region editor.
 *   Chip-input pattern: an `Input` with a submit-on-Enter that
 *   validates the token against the server's region regex before
 *   appending it as a Badge. Duplicates are silently ignored. The
 *   editor shows a hint listing common examples (`us-east-1`,
 *   `eu-west-2`).
 *
 * Empty regions.
 *   The UI accepts an empty region list — the server treats it as
 *   "deny-all for this scope". We surface that as an inline info
 *   note under the region editor when the list is empty AND the
 *   `deny_reason` field is filled in, so the operator sees the two
 *   fields are working together.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  Globe,
  MapPin,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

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
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "@/components/ui/sheet";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import {
  useCreateResidencyRule,
  useDeleteResidencyRule,
  useResidencyRules,
  useUpsertResidencyRule,
} from "@/lib/api/hooks";
import {
  ResidencyRuleUpsertSchema,
  type ResidencyRule,
  type ResidencyRuleUpsert,
} from "@/lib/api/schemas";
import { formatAbsolute, formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/residency")({
  head: () => ({
    meta: [
      { title: "Residency rules · plumbr" },
      {
        name: "description",
        content:
          "Per-tenant residency overrides — narrow the allowed regions for a package or capability without republishing.",
      },
    ],
  }),
  component: ResidencyPage,
});

// Region regex mirrors the server's residency.py:56 exactly so the
// chip-input validates before appending — bad tokens never reach the
// wire.
const REGION_PATTERN = /^[a-z]{2}(-[a-z0-9]+){1,3}$/;

function scopeLabel(r: ResidencyRule): string {
  const parts = [r.tenant];
  if (r.package) parts.push(r.package);
  if (r.capability) parts.push(r.capability);
  return parts.join(" / ");
}


// ---------------------------------------------------------------------------
// Page component
// ---------------------------------------------------------------------------

function ResidencyPage() {
  const [search, setSearch] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<ResidencyRule | null>(null);
  const [deleting, setDeleting] = useState<ResidencyRule | null>(null);
  const [viewing, setViewing] = useState<ResidencyRule | null>(null);

  const rules = useResidencyRules();

  const filtered = useMemo(() => {
    const rows = rules.data ?? [];
    if (!search.trim()) return rows;
    const needle = search.trim().toLowerCase();
    return rows.filter((r) => {
      return (
        r.tenant.toLowerCase().includes(needle) ||
        (r.package ?? "").toLowerCase().includes(needle) ||
        (r.capability ?? "").toLowerCase().includes(needle) ||
        r.allowed_regions.some((rg) => rg.toLowerCase().includes(needle))
      );
    });
  }, [rules.data, search]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Security"
        title="Residency rules"
        description="Per-tenant runtime overrides — narrow the allowed regions for a package or capability without republishing."
        actions={
          <>
            <Button
              variant="outline"
              size="sm"
              onClick={() => rules.refetch()}
              disabled={rules.isFetching}
            >
              <RefreshCw
                className={cn(
                  "mr-2 h-4 w-4",
                  rules.isFetching && "animate-spin",
                )}
              />
              Refresh
            </Button>
            <Button size="sm" onClick={() => setCreateOpen(true)}>
              <Plus className="mr-2 h-4 w-4" />
              Create rule
            </Button>
          </>
        }
      />

      {rules.isError ? (
        <Alert variant="destructive">
          <AlertTitle>Could not load residency rules</AlertTitle>
          <AlertDescription>
            {rules.error?.detail ?? rules.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      ) : null}

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between gap-4">
            <div className="space-y-1">
              <CardTitle className="text-base">Rules</CardTitle>
              <CardDescription>
                {rules.data
                  ? `${rules.data.length} rule${rules.data.length === 1 ? "" : "s"} configured. Most-specific first.`
                  : "Loading…"}
              </CardDescription>
            </div>
            <div className="relative w-72">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
              <Input
                placeholder="Search tenant, package, capability, region…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="pl-8"
              />
            </div>
          </div>
        </CardHeader>
        <CardContent className="pt-0">
          {rules.isLoading ? (
            <div className="py-12 text-center text-sm text-muted-foreground">
              Loading rules…
            </div>
          ) : filtered.length === 0 ? (
            <div className="py-12 text-center">
              <Globe className="mx-auto mb-3 h-8 w-8 text-muted-foreground/40" />
              <div className="text-sm font-medium">
                {rules.data && rules.data.length === 0
                  ? "No residency rules yet"
                  : "No rules match your search"}
              </div>
              <div className="mt-1 text-xs text-muted-foreground">
                {rules.data && rules.data.length === 0
                  ? "Create your first rule to override where a tenant, package, or capability can dispatch."
                  : "Try a different search term."}
              </div>
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Scope</TableHead>
                  <TableHead>Allowed regions</TableHead>
                  <TableHead>Active</TableHead>
                  <TableHead>Updated</TableHead>
                  <TableHead className="w-24 text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filtered.map((rule) => (
                  <TableRow
                    key={rule.id}
                    className="cursor-pointer"
                    onClick={() => setViewing(rule)}
                  >
                    <TableCell className="font-mono text-xs">
                      {scopeLabel(rule)}
                    </TableCell>
                    <TableCell>
                      {rule.allowed_regions.length === 0 ? (
                        <Badge
                          variant="outline"
                          className="border-destructive/20 bg-destructive/10 text-destructive font-mono text-[10px]"
                        >
                          deny-all
                        </Badge>
                      ) : (
                        <div className="flex flex-wrap gap-1">
                          {rule.allowed_regions.slice(0, 4).map((rg) => (
                            <Badge
                              key={rg}
                              variant="outline"
                              className="font-mono text-[10px]"
                            >
                              {rg}
                            </Badge>
                          ))}
                          {rule.allowed_regions.length > 4 ? (
                            <span className="text-xs text-muted-foreground">
                              +{rule.allowed_regions.length - 4}
                            </span>
                          ) : null}
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant="outline"
                        className={cn(
                          "text-xs",
                          rule.active
                            ? "border-success/20 bg-success/10 text-success"
                            : "border-muted-foreground/20 bg-muted/30 text-muted-foreground",
                        )}
                      >
                        {rule.active ? "active" : "paused"}
                      </Badge>
                    </TableCell>
                    <TableCell
                      className="text-xs text-muted-foreground"
                      title={formatAbsolute(rule.updated_at)}
                    >
                      {formatRelative(rule.updated_at)}
                    </TableCell>
                    <TableCell
                      className="text-right"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setEditing(rule)}
                        aria-label={`Edit ${scopeLabel(rule)}`}
                      >
                        <Pencil className="h-4 w-4" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setDeleting(rule)}
                        aria-label={`Delete ${scopeLabel(rule)}`}
                      >
                        <Trash2 className="h-4 w-4 text-destructive" />
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <CreateOrEditDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        mode="create"
      />
      <CreateOrEditDialog
        open={editing !== null}
        onOpenChange={(o) => !o && setEditing(null)}
        mode="edit"
        rule={editing ?? undefined}
      />
      <DeleteDialog
        rule={deleting}
        onOpenChange={(o) => !o && setDeleting(null)}
      />
      <RuleDrawer
        rule={viewing}
        onOpenChange={(o) => !o && setViewing(null)}
      />
    </div>
  );
}


// ---------------------------------------------------------------------------
// Create / Edit dialog (shared form)
// ---------------------------------------------------------------------------

interface CreateOrEditDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mode: "create" | "edit";
  rule?: ResidencyRule;
}

function CreateOrEditDialog({
  open,
  onOpenChange,
  mode,
  rule,
}: CreateOrEditDialogProps) {
  const isEdit = mode === "edit" && rule !== undefined;

  const [tenant, setTenant] = useState(isEdit ? rule.tenant : "");
  const [pkg, setPkg] = useState(isEdit ? (rule.package ?? "") : "");
  const [capability, setCapability] = useState(
    isEdit ? (rule.capability ?? "") : "",
  );
  const [regions, setRegions] = useState<string[]>(
    isEdit ? [...rule.allowed_regions] : [],
  );
  const [regionDraft, setRegionDraft] = useState("");
  const [denyReason, setDenyReason] = useState(
    isEdit ? (rule.deny_reason ?? "") : "",
  );
  const [active, setActive] = useState(isEdit ? rule.active : true);
  const [fieldError, setFieldError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setTenant(isEdit ? rule.tenant : "");
    setPkg(isEdit ? (rule.package ?? "") : "");
    setCapability(isEdit ? (rule.capability ?? "") : "");
    setRegions(isEdit ? [...rule.allowed_regions] : []);
    setRegionDraft("");
    setDenyReason(isEdit ? (rule.deny_reason ?? "") : "");
    setActive(isEdit ? rule.active : true);
    setFieldError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, rule?.id]);

  const create = useCreateResidencyRule();
  const upsert = useUpsertResidencyRule();
  const pending = create.isPending || upsert.isPending;
  const submitError = isEdit ? upsert.error : create.error;

  const commitRegionDraft = () => {
    const token = regionDraft.trim().toLowerCase();
    if (!token) return;
    if (!REGION_PATTERN.test(token)) {
      setFieldError(
        `"${token}" is not a valid region. Use forms like us-east-1, eu-west-2, ap-south-1.`,
      );
      return;
    }
    if (regions.includes(token)) {
      // Silent dedupe — clear the input but don't fire an error.
      setRegionDraft("");
      return;
    }
    setRegions((r) => [...r, token]);
    setRegionDraft("");
    setFieldError(null);
  };

  const removeRegion = (rg: string) =>
    setRegions((r) => r.filter((x) => x !== rg));

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setFieldError(null);

    // Auto-commit any pending region draft on submit so the operator
    // doesn't lose a token they forgot to Enter.
    let effectiveRegions = regions;
    const pendingToken = regionDraft.trim().toLowerCase();
    if (pendingToken) {
      if (!REGION_PATTERN.test(pendingToken)) {
        setFieldError(
          `"${pendingToken}" in the region input is not a valid region.`,
        );
        return;
      }
      if (!regions.includes(pendingToken)) {
        effectiveRegions = [...regions, pendingToken];
      }
    }

    // Client-side scope validation matches residency.py:_validate_scope
    // — capability requires package.
    if (capability.trim() && !pkg.trim()) {
      setFieldError(
        "Capability requires a package. A capability rule without a package would match nothing at dispatch.",
      );
      return;
    }

    const parsed = ResidencyRuleUpsertSchema.safeParse({
      tenant: tenant.trim(),
      package: pkg.trim() ? pkg.trim() : null,
      capability: capability.trim() ? capability.trim() : null,
      allowed_regions: effectiveRegions,
      deny_reason: denyReason.trim() ? denyReason.trim() : null,
      active,
    } satisfies ResidencyRuleUpsert);

    if (!parsed.success) {
      setFieldError(parsed.error.issues[0]?.message ?? "Invalid input.");
      return;
    }

    if (isEdit && rule) {
      upsert.mutate(
        { id: rule.id, body: parsed.data },
        { onSuccess: () => onOpenChange(false) },
      );
    } else {
      create.mutate(parsed.data, {
        onSuccess: () => onOpenChange(false),
      });
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <MapPin className="h-5 w-5 text-brand" />
            {isEdit ? "Edit residency rule" : "Create residency rule"}
          </DialogTitle>
          <DialogDescription>
            {isEdit
              ? "Update the scope, allowed regions, or the deny reason. Scope tuple identity is what the server matches on at dispatch."
              : "Scope a set of allowed regions to a tenant, optionally narrowed to a package or capability."}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            <div className="space-y-2">
              <Label htmlFor="res-tenant">Tenant</Label>
              <Input
                id="res-tenant"
                value={tenant}
                onChange={(e) => setTenant(e.target.value)}
                placeholder="e.g. acme"
                required
                className="font-mono text-xs"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="res-package">
                Package <span className="text-muted-foreground">(optional)</span>
              </Label>
              <Input
                id="res-package"
                value={pkg}
                onChange={(e) => setPkg(e.target.value)}
                placeholder="e.g. cf-connector-salesforce"
                className="font-mono text-xs"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="res-capability">
                Capability{" "}
                <span className="text-muted-foreground">(optional)</span>
              </Label>
              <Input
                id="res-capability"
                value={capability}
                onChange={(e) => setCapability(e.target.value)}
                placeholder="e.g. discover"
                className="font-mono text-xs"
              />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            Matching is most-specific-first at dispatch: (tenant, package,
            capability) beats (tenant, package) beats (tenant). Capability
            requires a package.
          </p>

          <div className="space-y-2">
            <Label>Allowed regions</Label>
            <div className="flex gap-2">
              <Input
                value={regionDraft}
                onChange={(e) => setRegionDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    commitRegionDraft();
                  }
                }}
                placeholder="us-east-1, eu-west-2, ap-south-1 …"
                className="font-mono text-xs"
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={commitRegionDraft}
                disabled={!regionDraft.trim()}
              >
                <Plus className="mr-1 h-3.5 w-3.5" />
                Add
              </Button>
            </div>
            {regions.length === 0 ? (
              <p className="rounded-md border border-dashed py-3 text-center text-xs text-muted-foreground">
                Empty list = deny-all for this scope. Set a deny reason below to
                explain why at dispatch time.
              </p>
            ) : (
              <div className="flex flex-wrap gap-1.5 rounded-md border p-2">
                {regions.map((rg) => (
                  <Badge
                    key={rg}
                    variant="outline"
                    className="gap-1 font-mono text-xs"
                  >
                    {rg}
                    <button
                      type="button"
                      onClick={() => removeRegion(rg)}
                      className="ml-0.5 rounded-sm hover:bg-muted"
                      aria-label={`Remove ${rg}`}
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </Badge>
                ))}
              </div>
            )}
          </div>

          <div className="space-y-2">
            <Label htmlFor="res-deny-reason">
              Deny reason{" "}
              <span className="text-muted-foreground">(optional)</span>
            </Label>
            <Textarea
              id="res-deny-reason"
              value={denyReason}
              onChange={(e) => setDenyReason(e.target.value)}
              placeholder="Human-readable reason surfaced to the operator when dispatch is refused."
              rows={2}
              maxLength={512}
            />
          </div>

          <div className="flex items-center justify-between rounded-md border px-3 py-2">
            <div>
              <Label htmlFor="res-active" className="text-sm">
                Active
              </Label>
              <p className="text-xs text-muted-foreground">
                Paused rules are kept in the store but ignored at dispatch.
              </p>
            </div>
            <Switch
              id="res-active"
              checked={active}
              onCheckedChange={setActive}
            />
          </div>

          {fieldError ? (
            <Alert variant="destructive">
              <AlertDescription>{fieldError}</AlertDescription>
            </Alert>
          ) : null}
          {submitError ? (
            <Alert variant="destructive">
              <AlertTitle>Server rejected the request</AlertTitle>
              <AlertDescription>
                {submitError.detail ?? submitError.message}
              </AlertDescription>
            </Alert>
          ) : null}

          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline" disabled={pending}>
                Cancel
              </Button>
            </DialogClose>
            <Button type="submit" disabled={pending}>
              {pending ? "Saving…" : isEdit ? "Save" : "Create"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}


// ---------------------------------------------------------------------------
// Delete dialog
// ---------------------------------------------------------------------------

interface DeleteDialogProps {
  rule: ResidencyRule | null;
  onOpenChange: (open: boolean) => void;
}

function DeleteDialog({ rule, onOpenChange }: DeleteDialogProps) {
  const del = useDeleteResidencyRule();
  const handleConfirm = () => {
    if (!rule) return;
    del.mutate(rule.id, {
      onSuccess: () => onOpenChange(false),
    });
  };

  return (
    <AlertDialog open={rule !== null} onOpenChange={onOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Delete this residency rule?</AlertDialogTitle>
          <AlertDialogDescription>
            The rule for{" "}
            <span className="font-mono">{rule ? scopeLabel(rule) : ""}</span>{" "}
            will be removed. Future dispatches for this scope fall back to the
            package's declared residency (no override). There is no undo.
          </AlertDialogDescription>
        </AlertDialogHeader>
        {del.error ? (
          <Alert variant="destructive">
            <AlertDescription>
              {del.error.detail ?? del.error.message}
            </AlertDescription>
          </Alert>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={del.isPending}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            onClick={handleConfirm}
            disabled={del.isPending}
            className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
          >
            {del.isPending ? "Deleting…" : "Delete"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

// ---------------------------------------------------------------------------
// Detail drawer (Sheet)
// ---------------------------------------------------------------------------

interface RuleDrawerProps {
  rule: ResidencyRule | null;
  onOpenChange: (open: boolean) => void;
}

function RuleDrawer({ rule, onOpenChange }: RuleDrawerProps) {
  if (!rule) return null;

  return (
    <Sheet open={rule !== null} onOpenChange={onOpenChange}>
      <SheetContent className="w-full sm:max-w-lg">
        <SheetTitle className="flex items-center gap-2">
          <MapPin className="h-5 w-5 text-brand" />
          <span className="font-mono text-sm">{scopeLabel(rule)}</span>
        </SheetTitle>
        <SheetDescription>
          <span className="font-mono text-xs">{rule.id}</span>
        </SheetDescription>

        <div className="mt-6 space-y-4 text-sm">
          <div className="grid grid-cols-2 gap-3 text-xs">
            <div>
              <div className="text-muted-foreground">Tenant</div>
              <div className="font-mono">{rule.tenant}</div>
            </div>
            <div>
              <div className="text-muted-foreground">Status</div>
              <Badge
                variant="outline"
                className={cn(
                  "text-xs",
                  rule.active
                    ? "border-success/20 bg-success/10 text-success"
                    : "border-muted-foreground/20 bg-muted/30 text-muted-foreground",
                )}
              >
                {rule.active ? "active" : "paused"}
              </Badge>
            </div>
            <div>
              <div className="text-muted-foreground">Package</div>
              <div className="font-mono">
                {rule.package ?? (
                  <span className="italic text-muted-foreground">—</span>
                )}
              </div>
            </div>
            <div>
              <div className="text-muted-foreground">Capability</div>
              <div className="font-mono">
                {rule.capability ?? (
                  <span className="italic text-muted-foreground">—</span>
                )}
              </div>
            </div>
          </div>

          <div>
            <div className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Allowed regions ({rule.allowed_regions.length})
            </div>
            {rule.allowed_regions.length === 0 ? (
              <Alert variant="destructive" className="py-2">
                <AlertDescription className="text-xs">
                  Deny-all: dispatch is refused for this scope.
                  {rule.deny_reason ? (
                    <>
                      {" "}
                      Reason:{" "}
                      <span className="italic">{rule.deny_reason}</span>
                    </>
                  ) : null}
                </AlertDescription>
              </Alert>
            ) : (
              <div className="flex flex-wrap gap-1">
                {rule.allowed_regions.map((rg) => (
                  <Badge
                    key={rg}
                    variant="outline"
                    className="font-mono text-xs"
                  >
                    {rg}
                  </Badge>
                ))}
              </div>
            )}
          </div>

          {rule.deny_reason && rule.allowed_regions.length > 0 ? (
            <div>
              <div className="mb-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">
                Deny reason
              </div>
              <p className="rounded-md border bg-muted/30 px-3 py-2 text-xs italic">
                {rule.deny_reason}
              </p>
              <p className="mt-1 text-[10px] text-muted-foreground">
                Note: this rule has allowed regions, so this reason will not be
                surfaced by the scheduler unless intersection with the package's
                declared residency yields an empty set.
              </p>
            </div>
          ) : null}

          <div className="grid grid-cols-2 gap-3 text-xs">
            <div>
              <div className="text-muted-foreground">Created</div>
              <div title={formatAbsolute(rule.created_at)}>
                {formatRelative(rule.created_at)}
              </div>
            </div>
            <div>
              <div className="text-muted-foreground">Updated</div>
              <div title={formatAbsolute(rule.updated_at)}>
                {formatRelative(rule.updated_at)}
              </div>
            </div>
          </div>
        </div>
      </SheetContent>
    </Sheet>
  );
}
