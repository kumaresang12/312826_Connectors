/**
 * Route: /dlp/policies — page 6.1 of the console (Batch C5.10.1).
 *
 * Wiring plan reference: docs/web-console/UI.md row 6.1
 * ("DLP policies — NEW-HOOK, `dlp.policies.tsx` (new), P3") and the
 * C5.10.1 status block. Sibling row 6.2 ships DLP findings as its
 * own route `dlp.findings.tsx` in the next slice.
 *
 * TanStack file routing: `dlp.policies.tsx` (dot-nested) →
 * `/dlp/policies`. That matches the URL tree the Web_page.md § 6
 * shape describes and leaves room for `dlp.findings.tsx` (row 6.2)
 * to slot in as a sibling.
 *
 * Endpoints wired (see services/control-plane-api/src/
 * control_plane_api/routers/dlp_admin.py):
 *
 *   - GET    /v1/dlp/policies              → useDlpProfiles
 *   - POST   /v1/dlp/policies              → useCreateDlpProfile
 *   - GET    /v1/dlp/policies/{name}       → useDlpProfile (edit prefetch)
 *   - PUT    /v1/dlp/policies/{name}       → useUpsertDlpProfile
 *   - DELETE /v1/dlp/policies/{name}       → useDeleteDlpProfile
 *
 * What a DLP profile is.
 *   A named policy that maps DLP `DataClass` (e.g. `email`, `iban`,
 *   `credit_card`) → one of three verdicts:
 *     • `allow`  — pass the hit through unchanged.
 *     • `redact` — replace the hit in-place before dispatch.
 *     • `refuse` — reject the record entirely; run fails or the row
 *                  gets pushed to quarantine (Phase D §6.4).
 *   `default_action` is what happens for hits whose data class isn't
 *   named in the `actions` map. The default of `redact` is the
 *   conservative one — "if in doubt, mask it".
 *
 * UI shape (mirrors admin.settings.tsx — same full-CRUD template):
 *   - PageHeader with Refresh + "Create profile" pair.
 *   - Card containing a search field over name/description and a
 *     table one row per profile (name, default_action badge, rules
 *     count, description, updated time).
 *   - Row click opens a Sheet drawer showing the full `actions` map
 *     as a pretty two-column list.
 *   - Row actions: Edit (Dialog reusing the Create form, name field
 *     locked because it's the identity key) and Delete (AlertDialog
 *     confirm matching admin.settings' DeleteSettingDialog).
 *
 * Actions-map editor.
 *   Rendered as a dynamic list of (dataclass, action) rows with
 *   Add/Remove buttons. No free-text on the action side — the
 *   Select is bound to the three server-valid verbs. Dataclass keys
 *   are Input with client-side regex `^[a-z][a-z0-9_]{0,63}$`; a
 *   bad key surfaces as an inline field error before submit.
 *
 * Validation.
 *   Submit runs `DlpProfileUpsertSchema.safeParse()` (mirrors the
 *   server's Pydantic patterns exactly — see schemas.ts) so shape
 *   errors never leave the browser. Semantic errors (duplicate name
 *   on Create, malformed action after the second-pass validator on
 *   the server) surface as inline `ApiError.detail` under the form
 *   footer.
 *
 * Cache invalidation is handled by the mutation hooks themselves —
 * see hooks.ts C5.10.1 block.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  FileText,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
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
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "@/components/ui/sheet";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  useCreateDlpProfile,
  useDeleteDlpProfile,
  useDlpProfiles,
  useUpsertDlpProfile,
} from "@/lib/api/hooks";
import {
  DLP_ACTIONS,
  DlpProfileUpsertSchema,
  type DlpAction,
  type DlpProfile,
  type DlpProfileUpsert,
} from "@/lib/api/schemas";
import { formatAbsolute, formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/dlp/policies")({
  head: () => ({
    meta: [
      { title: "DLP policies · plumbr" },
      {
        name: "description",
        content:
          "Data-loss-prevention profiles — map data classes (email, IBAN, credit card, …) to allow / redact / refuse verdicts.",
      },
    ],
  }),
  component: DlpPoliciesPage,
});

// Badge tone for each verdict — matches the semantic-colour convention
// used elsewhere (success = allow, warning = redact, destructive = refuse).
const ACTION_TONE: Record<DlpAction, string> = {
  allow: "bg-success/10 text-success border-success/20",
  redact: "bg-warning/10 text-warning border-warning/20",
  refuse: "bg-destructive/10 text-destructive border-destructive/20",
};


// ---------------------------------------------------------------------------
// Page component
// ---------------------------------------------------------------------------

function DlpPoliciesPage() {
  const [search, setSearch] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<DlpProfile | null>(null);
  const [deleting, setDeleting] = useState<DlpProfile | null>(null);
  const [viewing, setViewing] = useState<DlpProfile | null>(null);

  const profiles = useDlpProfiles();

  const filtered = useMemo(() => {
    const rows = profiles.data ?? [];
    if (!search.trim()) return rows;
    const needle = search.trim().toLowerCase();
    return rows.filter(
      (p) =>
        p.name.toLowerCase().includes(needle) ||
        p.description.toLowerCase().includes(needle),
    );
  }, [profiles.data, search]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Security"
        title="DLP policies"
        description="Named profiles that decide what happens when the scanner spots a data class — allow, redact, or refuse."
        actions={
          <>
            <Button
              variant="outline"
              size="sm"
              onClick={() => profiles.refetch()}
              disabled={profiles.isFetching}
            >
              <RefreshCw
                className={cn(
                  "mr-2 h-4 w-4",
                  profiles.isFetching && "animate-spin",
                )}
              />
              Refresh
            </Button>
            <Button size="sm" onClick={() => setCreateOpen(true)}>
              <Plus className="mr-2 h-4 w-4" />
              Create profile
            </Button>
          </>
        }
      />

      {profiles.isError ? (
        <Alert variant="destructive">
          <AlertTitle>Could not load DLP profiles</AlertTitle>
          <AlertDescription>
            {profiles.error?.detail ?? profiles.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      ) : null}

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between gap-4">
            <div className="space-y-1">
              <CardTitle className="text-base">Profiles</CardTitle>
              <CardDescription>
                {profiles.data
                  ? `${profiles.data.length} profile${profiles.data.length === 1 ? "" : "s"} registered.`
                  : "Loading…"}
              </CardDescription>
            </div>
            <div className="relative w-64">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
              <Input
                placeholder="Search name or description…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="pl-8"
              />
            </div>
          </div>
        </CardHeader>
        <CardContent className="pt-0">
          {profiles.isLoading ? (
            <div className="py-12 text-center text-sm text-muted-foreground">
              Loading profiles…
            </div>
          ) : filtered.length === 0 ? (
            <div className="py-12 text-center">
              <ShieldCheck className="mx-auto mb-3 h-8 w-8 text-muted-foreground/40" />
              <div className="text-sm font-medium">
                {profiles.data && profiles.data.length === 0
                  ? "No DLP profiles yet"
                  : "No profiles match your search"}
              </div>
              <div className="mt-1 text-xs text-muted-foreground">
                {profiles.data && profiles.data.length === 0
                  ? "Create your first profile to define how the scanner handles data-class hits."
                  : "Try a different search term."}
              </div>
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Default</TableHead>
                  <TableHead className="text-right">Rules</TableHead>
                  <TableHead>Description</TableHead>
                  <TableHead>Updated</TableHead>
                  <TableHead className="w-24 text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filtered.map((profile) => (
                  <TableRow
                    key={profile.name}
                    className="cursor-pointer"
                    onClick={() => setViewing(profile)}
                  >
                    <TableCell className="font-mono text-xs">
                      {profile.name}
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant="outline"
                        className={cn(
                          "font-mono text-xs",
                          ACTION_TONE[profile.default_action as DlpAction] ??
                            "",
                        )}
                      >
                        {profile.default_action}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {Object.keys(profile.actions).length}
                    </TableCell>
                    <TableCell className="max-w-md truncate text-sm text-muted-foreground">
                      {profile.description || (
                        <span className="italic">(no description)</span>
                      )}
                    </TableCell>
                    <TableCell
                      className="text-xs text-muted-foreground"
                      title={formatAbsolute(profile.updated_at)}
                    >
                      {formatRelative(profile.updated_at)}
                    </TableCell>
                    <TableCell
                      className="text-right"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setEditing(profile)}
                        aria-label={`Edit ${profile.name}`}
                      >
                        <Pencil className="h-4 w-4" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setDeleting(profile)}
                        aria-label={`Delete ${profile.name}`}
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
        profile={editing ?? undefined}
      />
      <DeleteDialog
        profile={deleting}
        onOpenChange={(o) => !o && setDeleting(null)}
      />
      <ProfileDrawer
        profile={viewing}
        onOpenChange={(o) => !o && setViewing(null)}
      />
    </div>
  );
}


// ---------------------------------------------------------------------------
// Create / Edit dialog (shared form)
// ---------------------------------------------------------------------------

// Data class name pattern must match the server's dlp_admin.py:58
// exactly so an operator gets the same error client-side.
const DATA_CLASS_PATTERN = /^[a-z][a-z0-9_]{0,63}$/;

interface ActionRow {
  key: string;
  action: DlpAction;
}

interface CreateOrEditDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mode: "create" | "edit";
  profile?: DlpProfile;
}

function CreateOrEditDialog({
  open,
  onOpenChange,
  mode,
  profile,
}: CreateOrEditDialogProps) {
  const isEdit = mode === "edit" && profile !== undefined;

  // Seed state from the profile on open (edit) or from defaults (create).
  // We recompute the seed on every prop change rather than snapshotting
  // once — that way editing profile A, closing, editing profile B still
  // shows B's rows without a manual reset.
  const seedName = isEdit ? profile.name : "";
  const seedDescription = isEdit ? profile.description : "";
  const seedDefaultAction: DlpAction = isEdit
    ? ((profile.default_action as DlpAction) ?? "redact")
    : "redact";
  const seedRows: ActionRow[] = isEdit
    ? Object.entries(profile.actions).map(([key, action]) => ({
        key,
        action: (action as DlpAction) ?? "redact",
      }))
    : [];

  const [name, setName] = useState(seedName);
  const [description, setDescription] = useState(seedDescription);
  const [defaultAction, setDefaultAction] =
    useState<DlpAction>(seedDefaultAction);
  const [rows, setRows] = useState<ActionRow[]>(seedRows);
  const [fieldError, setFieldError] = useState<string | null>(null);

  // Re-seed when the dialog re-opens against a different profile.
  useEffect(() => {
    if (!open) return;
    setName(seedName);
    setDescription(seedDescription);
    setDefaultAction(seedDefaultAction);
    setRows(seedRows);
    setFieldError(null);
    // We intentionally include only `open` + the identity keys — the
    // seed values are derived from `profile` which is captured via
    // closure above.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, profile?.name]);

  const create = useCreateDlpProfile();
  const upsert = useUpsertDlpProfile();
  const pending = create.isPending || upsert.isPending;
  const submitError = isEdit ? upsert.error : create.error;

  const addRow = () => setRows((r) => [...r, { key: "", action: "redact" }]);
  const removeRow = (i: number) =>
    setRows((r) => r.filter((_, idx) => idx !== i));
  const updateRow = (i: number, patch: Partial<ActionRow>) =>
    setRows((r) => r.map((row, idx) => (idx === i ? { ...row, ...patch } : row)));

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setFieldError(null);

    // Build the actions map from rows, checking for duplicate keys
    // (Object.fromEntries would silently overwrite) and shape errors
    // before the schema parse — the shape error message is more useful
    // than Zod's generic "invalid input" one.
    const seen = new Set<string>();
    const actionsMap: Record<string, DlpAction> = {};
    for (const [i, row] of rows.entries()) {
      const key = row.key.trim();
      if (!key) {
        setFieldError(`Row ${i + 1}: data class name is empty.`);
        return;
      }
      if (!DATA_CLASS_PATTERN.test(key)) {
        setFieldError(
          `Row ${i + 1}: "${key}" must start with a lowercase letter and contain only lowercase letters, digits, or underscore (1–64 chars).`,
        );
        return;
      }
      if (seen.has(key)) {
        setFieldError(`Row ${i + 1}: duplicate data class "${key}".`);
        return;
      }
      seen.add(key);
      actionsMap[key] = row.action;
    }

    const parsed = DlpProfileUpsertSchema.safeParse({
      name: name.trim(),
      description,
      actions: actionsMap,
      default_action: defaultAction,
    } satisfies DlpProfileUpsert);

    if (!parsed.success) {
      setFieldError(parsed.error.issues[0]?.message ?? "Invalid input.");
      return;
    }

    if (isEdit && profile) {
      upsert.mutate(
        { name: profile.name, body: parsed.data },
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
      <DialogContent className="max-h-[85vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-brand" />
            {isEdit ? `Edit ${profile.name}` : "Create DLP profile"}
          </DialogTitle>
          <DialogDescription>
            {isEdit
              ? "Update the actions map or default verdict. The name is the identity key and cannot change."
              : "Give the profile a name, then map each data class to a verdict. Hits not listed fall back to the default action."}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="dlp-name">Name</Label>
            <Input
              id="dlp-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              disabled={isEdit}
              placeholder="e.g. pii-redact"
              required
            />
            <p className="text-xs text-muted-foreground">
              3–64 chars, lowercase letters, digits, underscore, or hyphen. Must
              start with a letter.
            </p>
          </div>

          <div className="space-y-2">
            <Label htmlFor="dlp-description">Description</Label>
            <Input
              id="dlp-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Optional — human-readable purpose."
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="dlp-default">Default action</Label>
            <Select
              value={defaultAction}
              onValueChange={(v) => setDefaultAction(v as DlpAction)}
            >
              <SelectTrigger id="dlp-default">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {DLP_ACTIONS.map((a) => (
                  <SelectItem key={a} value={a}>
                    <span className="font-mono text-xs">{a}</span>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p className="text-xs text-muted-foreground">
              Verdict for hits whose data class isn't in the actions map below.
            </p>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <Label>Actions map</Label>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={addRow}
              >
                <Plus className="mr-1 h-3.5 w-3.5" />
                Add rule
              </Button>
            </div>
            {rows.length === 0 ? (
              <p className="rounded-md border border-dashed py-4 text-center text-xs text-muted-foreground">
                No per-class rules — every hit will use the default action above.
              </p>
            ) : (
              <div className="space-y-2">
                {rows.map((row, i) => (
                  <div key={i} className="flex items-center gap-2">
                    <Input
                      value={row.key}
                      onChange={(e) => updateRow(i, { key: e.target.value })}
                      placeholder="data_class"
                      className="font-mono text-xs"
                    />
                    <Select
                      value={row.action}
                      onValueChange={(v) =>
                        updateRow(i, { action: v as DlpAction })
                      }
                    >
                      <SelectTrigger className="w-32">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {DLP_ACTIONS.map((a) => (
                          <SelectItem key={a} value={a}>
                            <span className="font-mono text-xs">{a}</span>
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => removeRow(i)}
                      aria-label={`Remove row ${i + 1}`}
                    >
                      <Trash2 className="h-4 w-4 text-destructive" />
                    </Button>
                  </div>
                ))}
              </div>
            )}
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
  profile: DlpProfile | null;
  onOpenChange: (open: boolean) => void;
}

function DeleteDialog({ profile, onOpenChange }: DeleteDialogProps) {
  const del = useDeleteDlpProfile();
  const handleConfirm = () => {
    if (!profile) return;
    del.mutate(profile.name, {
      onSuccess: () => onOpenChange(false),
    });
  };

  return (
    <AlertDialog open={profile !== null} onOpenChange={onOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Delete this DLP profile?</AlertDialogTitle>
          <AlertDialogDescription>
            <span className="font-mono">{profile?.name}</span> will be
            removed from the gateway. Any scanner still referencing it by
            name will fall back to whatever its client-side default is —
            typically <span className="font-mono">refuse</span>. There is no
            undo.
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
// Profile detail drawer (Sheet)
// ---------------------------------------------------------------------------

interface ProfileDrawerProps {
  profile: DlpProfile | null;
  onOpenChange: (open: boolean) => void;
}

function ProfileDrawer({ profile, onOpenChange }: ProfileDrawerProps) {
  if (!profile) return null;
  const rows = Object.entries(profile.actions).sort(([a], [b]) =>
    a.localeCompare(b),
  );

  return (
    <Sheet open={profile !== null} onOpenChange={onOpenChange}>
      <SheetContent className="w-full sm:max-w-lg">
        <SheetTitle className="flex items-center gap-2">
          <FileText className="h-5 w-5 text-brand" />
          <span className="font-mono">{profile.name}</span>
        </SheetTitle>
        <SheetDescription>
          {profile.description || (
            <span className="italic">No description.</span>
          )}
        </SheetDescription>

        <div className="mt-6 space-y-4 text-sm">
          <div className="flex items-center justify-between rounded-md border bg-muted/30 px-3 py-2">
            <span className="text-xs text-muted-foreground">Default action</span>
            <Badge
              variant="outline"
              className={cn(
                "font-mono text-xs",
                ACTION_TONE[profile.default_action as DlpAction] ?? "",
              )}
            >
              {profile.default_action}
            </Badge>
          </div>

          <div>
            <div className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Actions map ({rows.length})
            </div>
            {rows.length === 0 ? (
              <p className="rounded-md border border-dashed py-4 text-center text-xs text-muted-foreground">
                No per-class rules — every hit uses the default action above.
              </p>
            ) : (
              <div className="divide-y rounded-md border">
                {rows.map(([key, action]) => (
                  <div
                    key={key}
                    className="flex items-center justify-between px-3 py-2"
                  >
                    <span className="font-mono text-xs">{key}</span>
                    <Badge
                      variant="outline"
                      className={cn(
                        "font-mono text-xs",
                        ACTION_TONE[action as DlpAction] ?? "",
                      )}
                    >
                      {action}
                    </Badge>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="grid grid-cols-2 gap-3 text-xs">
            <div>
              <div className="text-muted-foreground">Created</div>
              <div title={formatAbsolute(profile.created_at)}>
                {formatRelative(profile.created_at)}
              </div>
            </div>
            <div>
              <div className="text-muted-foreground">Updated</div>
              <div title={formatAbsolute(profile.updated_at)}>
                {formatRelative(profile.updated_at)}
              </div>
            </div>
          </div>
        </div>
      </SheetContent>
    </Sheet>
  );
}
