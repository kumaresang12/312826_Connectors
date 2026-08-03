/**
 * Route: /admin/settings — page 11.3 of the console (Batch C4).
 *
 * Wiring plan reference: docs/web-console/UI.md row 11.3 and Batch C4 plan
 * block ("C4.3 — 11.3 admin.settings.tsx"). Backfills the A.4
 * alerts-page CTA in the same commit — the "Configure alert
 * routing" button on `/alerts` now links here.
 *
 * Server endpoints (all shipped):
 *   - GET    /v1/settings                 → useSettings
 *   - GET    /v1/settings?scope=X         → useSettings({scope})
 *   - PUT    /v1/settings/{scope}/{key}   → useSetSetting
 *   - DELETE /v1/settings/{scope}/{key}   → useDeleteSetting
 *
 * The server treats settings as (scope, key) → value where value
 * is arbitrary JSON. Values whose key ends with `_password`,
 * `_token`, `_secret`, or `_key` are masked to `"***"` on read
 * (the router does this — the console just displays what comes
 * back). The scope is one of a fixed allow-list validated on
 * the server (smtp | oidc | vault | nats | ui | other); we
 * mirror it as a client-side Select so a typo can't reach the
 * network.
 *
 * Layout: PageHeader → grouped Cards, one per scope that has
 * any rows. Each row shows key + value + description + updated
 * time; row actions are Edit (opens a Dialog reusing the same
 * form the Create dialog uses, prefilled) and Delete (behind
 * an AlertDialog confirm — same shape as C3.3's DiscardDialog).
 *
 * The value editor is a Textarea that parses to JSON on submit:
 * this lets an operator set numbers, strings, booleans, and
 * objects with a single field, without forcing the console to
 * grow a typed-value builder before we know we need one.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  Plus,
  RefreshCw,
  Search,
  Settings2,
  SlidersHorizontal,
  Trash2,
  Pencil,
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import {
  useDeleteSetting,
  useSetSetting,
  useSettings,
} from "@/lib/api/hooks";
import type { Setting } from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/admin/settings")({
  head: () => ({
    meta: [
      { title: "Settings · plumbr" },
      {
        name: "description",
        content:
          "Platform-wide settings — SMTP, OIDC, Vault, NATS, and UI toggles for the control plane.",
      },
    ],
  }),
  component: AdminSettingsPage,
});

// Mirrors the server's allow-list (routers/settings.py::_SCOPE_PATTERN).
const SCOPES = ["smtp", "oidc", "vault", "nats", "ui", "other"] as const;
type Scope = (typeof SCOPES)[number];

const SCOPE_LABELS: Record<Scope, string> = {
  smtp: "SMTP",
  oidc: "OIDC",
  vault: "Vault",
  nats: "NATS",
  ui: "UI",
  other: "Other",
};

const KEY_PATTERN = /^[a-z][a-z0-9_.\-]{0,127}$/;

// ---------------------------------------------------------------------------
// Value rendering + parsing helpers
// ---------------------------------------------------------------------------

/** Pretty-print a setting value for the row display. */
function displayValue(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "string") return v;
  try {
    return JSON.stringify(v);
  } catch {
    return String(v);
  }
}

/** Parse a Textarea payload into a JSON value.
 *
 * Empty string → `null`. A bare token that isn't valid JSON is
 * kept as a string so operators don't need to quote simple
 * identifiers (`smtp.acme.com` etc.).
 */
function parseValue(raw: string): unknown {
  const trimmed = raw.trim();
  if (trimmed === "") return null;
  try {
    return JSON.parse(trimmed);
  } catch {
    return raw;
  }
}

/** Format a value for the Textarea editor. */
function stringifyValue(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "string") return v;
  return JSON.stringify(v, null, 2);
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function AdminSettingsPage() {
  const settingsQ = useSettings();
  const [q, setQ] = useState("");
  const [createOpen, setCreateOpen] = useState(false);

  const rows = useMemo(() => {
    const all = settingsQ.data ?? [];
    const needle = q.trim().toLowerCase();
    if (!needle) return all;
    return all.filter(
      (s) =>
        s.key.toLowerCase().includes(needle) ||
        s.scope.toLowerCase().includes(needle) ||
        (s.description ?? "").toLowerCase().includes(needle),
    );
  }, [settingsQ.data, q]);

  // Group by scope for card-per-scope rendering.
  const byScope = useMemo(() => {
    const acc = new Map<string, Setting[]>();
    for (const s of rows) {
      const list = acc.get(s.scope) ?? [];
      list.push(s);
      acc.set(s.scope, list);
    }
    return acc;
  }, [rows]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Admin"
        title="Settings"
        description={
          <>
            <SlidersHorizontal className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-brand" />
            Platform-wide settings the control plane reads at runtime —
            SMTP, OIDC issuer, Vault URL, NATS bootstrap, UI toggles.
            Secret-shaped keys ({" "}
            <code className="rounded bg-muted px-1 font-mono text-[11px]">
              *_password / *_token / *_secret / *_key
            </code>
            ) are masked to{" "}
            <code className="rounded bg-muted px-1 font-mono text-[11px]">
              &quot;***&quot;
            </code>{" "}
            on read.
          </>
        }
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => settingsQ.refetch()}
              disabled={settingsQ.isFetching}
            >
              <RefreshCw
                className={
                  settingsQ.isFetching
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
                  New setting
                </Button>
              </DialogTrigger>
              <SettingDialog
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
            placeholder="Search by key, scope, or description"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            className="pl-9"
          />
        </div>
        <div className="text-xs text-muted-foreground">
          {rows.length} of {settingsQ.data?.length ?? 0}
        </div>
      </div>

      {settingsQ.isError && (
        <Alert variant="destructive">
          <AlertTitle>Failed to load settings</AlertTitle>
          <AlertDescription>
            {settingsQ.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      )}

      {settingsQ.isLoading ? (
        <div className="py-12 text-center text-sm text-muted-foreground">
          Loading settings&hellip;
        </div>
      ) : rows.length === 0 ? (
        <Card>
          <CardContent className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <Settings2 className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {q.trim()
                ? "No matches."
                : "No settings yet. Click New setting to create one."}
            </div>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-4">
          {SCOPES.filter((s) => byScope.has(s)).map((scope) => (
            <ScopeCard
              key={scope}
              scope={scope}
              rows={byScope.get(scope) ?? []}
            />
          ))}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// One card per scope
// ---------------------------------------------------------------------------

function ScopeCard({ scope, rows }: { scope: Scope; rows: Setting[] }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <SlidersHorizontal className="h-4 w-4 text-brand" />
          {SCOPE_LABELS[scope]}
          <span className="text-xs font-normal text-muted-foreground">
            ({rows.length})
          </span>
        </CardTitle>
        <CardDescription>
          Scope <code className="text-[11px]">{scope}</code>
        </CardDescription>
      </CardHeader>
      <CardContent className="p-0">
        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">Key</th>
              <th className="px-4 py-2 text-left font-medium">Value</th>
              <th className="px-4 py-2 text-left font-medium">Description</th>
              <th className="px-4 py-2 text-left font-medium">Updated</th>
              <th className="w-24 px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((s) => (
              <SettingRow key={`${s.scope}/${s.key}`} s={s} />
            ))}
          </tbody>
        </table>
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Row (Edit / Delete)
// ---------------------------------------------------------------------------

function SettingRow({ s }: { s: Setting }) {
  const [editOpen, setEditOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);

  return (
    <tr className="hover:bg-muted/30">
      <td className="px-4 py-3">
        <code className="font-mono text-xs">{s.key}</code>
      </td>
      <td className="px-4 py-3">
        <code className="min-w-0 truncate rounded bg-muted px-2 py-0.5 font-mono text-xs">
          {displayValue(s.value)}
        </code>
      </td>
      <td className="px-4 py-3 text-muted-foreground">
        {s.description || "—"}
      </td>
      <td className="px-4 py-3 text-muted-foreground">
        {formatRelative(s.updated_at)}
      </td>
      <td className="px-4 py-3">
        <div className="flex items-center justify-end gap-1">
          <Dialog open={editOpen} onOpenChange={setEditOpen}>
            <DialogTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                className="h-7 w-7"
                title="Edit"
              >
                <Pencil className="h-3.5 w-3.5" />
              </Button>
            </DialogTrigger>
            <SettingDialog
              mode="edit"
              initial={s}
              onSuccess={() => setEditOpen(false)}
            />
          </Dialog>
          <AlertDialog open={deleteOpen} onOpenChange={setDeleteOpen}>
            <Button
              variant="ghost"
              size="icon"
              className="h-7 w-7 text-destructive hover:text-destructive"
              title="Delete"
              onClick={() => setDeleteOpen(true)}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
            <DeleteSettingDialog
              s={s}
              onSuccess={() => setDeleteOpen(false)}
            />
          </AlertDialog>
        </div>
      </td>
    </tr>
  );
}

// ---------------------------------------------------------------------------
// Create / Edit dialog — one component for both flows. In edit mode
// the scope + key inputs are read-only (the server keys a setting on
// the tuple), so an operator who wants to rename must Delete + Create.
// ---------------------------------------------------------------------------

function SettingDialog({
  mode,
  initial,
  onSuccess,
}: {
  mode: "create" | "edit";
  initial?: Setting;
  onSuccess: () => void;
}) {
  const setM = useSetSetting();
  const [scope, setScope] = useState<Scope>((initial?.scope as Scope) ?? "smtp");
  const [key, setKey] = useState<string>(initial?.key ?? "");
  const [description, setDescription] = useState<string>(
    initial?.description ?? "",
  );
  const [valueText, setValueText] = useState<string>(
    stringifyValue(initial?.value),
  );
  const [clientError, setClientError] = useState<string | null>(null);

  const readOnlyKey = mode === "edit";

  const submit = () => {
    setClientError(null);
    if (!readOnlyKey && !KEY_PATTERN.test(key.trim())) {
      setClientError(
        "Key must start with a-z and use lowercase letters, digits, underscore, dot, or dash (2–128 chars).",
      );
      return;
    }
    const value = parseValue(valueText);
    setM.mutate(
      {
        scope,
        key: key.trim(),
        body: { value, description: description.trim() },
      },
      {
        onSuccess: () => {
          onSuccess();
        },
      },
    );
  };

  return (
    <DialogContent className="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          <Settings2 className="h-4 w-4 text-brand" />
          {mode === "create" ? "New setting" : "Edit setting"}
        </DialogTitle>
        <DialogDescription>
          {mode === "create"
            ? "Add or overwrite a (scope, key) row. Values are arbitrary JSON."
            : "Update this setting's value or description. To rename, delete and recreate."}
        </DialogDescription>
      </DialogHeader>

      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <Label htmlFor="setting-scope">Scope</Label>
            {readOnlyKey ? (
              <Input
                id="setting-scope"
                value={scope}
                readOnly
                className="font-mono"
              />
            ) : (
              <Select
                value={scope}
                onValueChange={(v) => setScope(v as Scope)}
              >
                <SelectTrigger id="setting-scope">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {SCOPES.map((s) => (
                    <SelectItem key={s} value={s}>
                      {SCOPE_LABELS[s]} ({s})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="setting-key">Key</Label>
            <Input
              id="setting-key"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder="host"
              className="font-mono"
              readOnly={readOnlyKey}
              autoFocus={!readOnlyKey}
            />
          </div>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="setting-value">Value (JSON)</Label>
          <Textarea
            id="setting-value"
            value={valueText}
            onChange={(e) => setValueText(e.target.value)}
            placeholder='"smtp.acme.internal"'
            className="min-h-[120px] font-mono text-xs"
          />
          <p className="text-xs text-muted-foreground">
            Parsed as JSON when possible; a bare identifier is kept as
            a string. Leave empty to store <code>null</code>.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="setting-description">Description</Label>
          <Input
            id="setting-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Optional — who reads this and why."
          />
        </div>

        {clientError && (
          <Alert variant="destructive">
            <AlertTitle>Check the input</AlertTitle>
            <AlertDescription>{clientError}</AlertDescription>
          </Alert>
        )}

        {setM.isError && (
          <Alert variant="destructive">
            <AlertTitle>Failed to save setting</AlertTitle>
            <AlertDescription>
              {setM.error?.message ?? "Unknown error."}
            </AlertDescription>
          </Alert>
        )}
      </div>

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

// ---------------------------------------------------------------------------
// Delete confirm — AlertDialog because the row can't be undone
// without keeping the exact previous value (which isn't returned on
// delete). Same shape as C3.3's DiscardDialog minus the typed reason
// (settings don't audit a discard reason).
// ---------------------------------------------------------------------------

function DeleteSettingDialog({
  s,
  onSuccess,
}: {
  s: Setting;
  onSuccess: () => void;
}) {
  const deleteM = useDeleteSetting();

  return (
    <AlertDialogContent>
      <AlertDialogHeader>
        <AlertDialogTitle>Delete this setting?</AlertDialogTitle>
        <AlertDialogDescription asChild>
          <div className="space-y-2">
            <div>
              This removes the row{" "}
              <code className="rounded bg-muted px-1 text-xs">
                {s.scope}/{s.key}
              </code>{" "}
              from the platform's settings store.
            </div>
            <div className="text-muted-foreground">
              Services that read this setting fall back to their env-var
              or code default until you recreate the row.
            </div>
          </div>
        </AlertDialogDescription>
      </AlertDialogHeader>

      {deleteM.isError && (
        <Alert variant="destructive">
          <AlertTitle>Delete failed</AlertTitle>
          <AlertDescription>
            {deleteM.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      )}

      <AlertDialogFooter>
        <AlertDialogCancel disabled={deleteM.isPending}>
          Cancel
        </AlertDialogCancel>
        <AlertDialogAction
          className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
          disabled={deleteM.isPending}
          onClick={(e) => {
            e.preventDefault();
            deleteM.mutate(
              { scope: s.scope, key: s.key },
              { onSuccess: () => onSuccess() },
            );
          }}
        >
          {deleteM.isPending ? "Deleting…" : "Delete"}
        </AlertDialogAction>
      </AlertDialogFooter>
    </AlertDialogContent>
  );
}
