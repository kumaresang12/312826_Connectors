/**
 * Route: /admin/tenants — page 11.1 of the console (Batch C4).
 *
 * Wiring plan reference: docs/web-console/UI.md row 11.1 and docs/web-console/UI.md Batch C4
 * plan block ("C4.2 — 11.1 admin.tenants.tsx").
 *
 * TanStack file routing maps `admin.tenants.tsx` → `/admin/tenants`.
 * Slots into the existing "Admin" sidebar group added by C2.11.4
 * (`admin.system`); this slice extends the group's route list.
 *
 * Data + mutations (both shipped in C4.1):
 *   - GET  /v1/tenants        → useTenants
 *   - POST /v1/tenants        → useCreateTenant (invalidates qk.tenants)
 *
 * There is no destructive action in this router today (no DELETE on
 * the server), so the row action set is intentionally read-only:
 * every row surfaces the tenant id, its display name, and the
 * `created_at` timestamp. A Create dialog opens above the table for
 * the one supported mutation. Layout / loading / error slots mirror
 * `secrets.tsx` verbatim to keep the two admin surfaces uniform.
 *
 * The tenant switcher (top-right) reads the same query the list
 * below reads via `useTenants`, so creating a tenant here refreshes
 * the switcher on the next tick with no extra wiring.
 */

import { createFileRoute } from "@tanstack/react-router";
import { Building2, Plus, RefreshCw, Search } from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useCreateTenant, useTenants } from "@/lib/api/hooks";
import type { Tenant } from "@/lib/api/schemas";
import { TenantCreateSchema } from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/admin/tenants")({
  head: () => ({
    meta: [
      { title: "Tenants · plumbr" },
      {
        name: "description",
        content:
          "Platform tenants — list and create isolation boundaries for connectors, runs, and secrets.",
      },
    ],
  }),
  component: AdminTenantsPage,
});

function AdminTenantsPage() {
  const tenantsQ = useTenants();
  const [q, setQ] = useState("");
  const [createOpen, setCreateOpen] = useState(false);

  const rows = useMemo(() => {
    const all = tenantsQ.data ?? [];
    const needle = q.trim().toLowerCase();
    if (!needle) return all;
    return all.filter(
      (t) =>
        t.id.toLowerCase().includes(needle) ||
        t.display_name.toLowerCase().includes(needle),
    );
  }, [tenantsQ.data, q]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Admin"
        title="Tenants"
        description={
          <>
            <Building2 className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-brand" />
            Every connector, run, secret reference, and audit row is
            scoped to a tenant. Create one per business unit or
            environment you want isolated.
          </>
        }
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => tenantsQ.refetch()}
              disabled={tenantsQ.isFetching}
            >
              <RefreshCw
                className={
                  tenantsQ.isFetching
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
                  New tenant
                </Button>
              </DialogTrigger>
              <CreateTenantDialog onSuccess={() => setCreateOpen(false)} />
            </Dialog>
          </div>
        }
      />

      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <div className="relative min-w-0 flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              placeholder="Search by id or display name"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              className="pl-9"
            />
          </div>
          <div className="text-xs text-muted-foreground">
            {tenantsQ.data?.length ?? 0} total
          </div>
        </div>

        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">ID</th>
              <th className="px-4 py-2 text-left font-medium">Display name</th>
              <th className="px-4 py-2 text-left font-medium">Created</th>
              <th className="w-10 px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((t) => (
              <TenantRow key={t.id} t={t} />
            ))}
          </tbody>
        </table>

        {tenantsQ.isLoading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading tenants&hellip;
          </div>
        ) : tenantsQ.isError ? (
          <div className="space-y-1 py-12 text-center text-sm">
            <div className="text-destructive">Failed to load tenants.</div>
            <div className="text-muted-foreground">
              {tenantsQ.error?.message ?? "Unknown error."}
            </div>
          </div>
        ) : rows.length === 0 ? (
          <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <Building2 className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {q.trim()
                ? "No matches."
                : "No tenants yet. Click New tenant to create one."}
            </div>
          </div>
        ) : null}
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Row
// ---------------------------------------------------------------------------

function TenantRow({ t }: { t: Tenant }) {
  return (
    <tr className="hover:bg-muted/30">
      <td className="px-4 py-3">
        <code className="rounded bg-muted px-2 py-0.5 font-mono text-xs">
          {t.id}
        </code>
      </td>
      <td className="px-4 py-3 font-medium">{t.display_name}</td>
      <td className="px-4 py-3 text-muted-foreground">
        {formatRelative(t.created_at)}
      </td>
      <td className="px-4 py-3" />
    </tr>
  );
}

// ---------------------------------------------------------------------------
// Create dialog — mints a new (id, display_name) tenant. Both fields
// are validated client-side against TenantCreateSchema so the user
// gets the same regex error the server would return, before we
// round-trip. Duplicate ids raise a 409 which surfaces via
// `createM.error.message`.
// ---------------------------------------------------------------------------

function CreateTenantDialog({ onSuccess }: { onSuccess: () => void }) {
  const createM = useCreateTenant();
  const [id, setId] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [clientError, setClientError] = useState<string | null>(null);

  const submit = () => {
    setClientError(null);
    const parsed = TenantCreateSchema.safeParse({
      id: id.trim(),
      display_name: displayName.trim(),
    });
    if (!parsed.success) {
      const first = parsed.error.issues[0];
      setClientError(
        first ? `${first.path.join(".")}: ${first.message}` : "Invalid input.",
      );
      return;
    }
    createM.mutate(parsed.data, {
      onSuccess: () => {
        setId("");
        setDisplayName("");
        onSuccess();
      },
    });
  };

  return (
    <DialogContent className="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          <Building2 className="h-4 w-4 text-brand" />
          New tenant
        </DialogTitle>
        <DialogDescription>
          Create an isolation boundary. Every connector instance, run,
          secret reference, and audit row belongs to exactly one tenant.
          The id is permanent — pick a lowercase slug you can live with.
        </DialogDescription>
      </DialogHeader>

      <div className="space-y-4">
        <div className="space-y-1.5">
          <Label htmlFor="tenant-id">ID</Label>
          <Input
            id="tenant-id"
            value={id}
            onChange={(e) => setId(e.target.value)}
            placeholder="acme-prod"
            className="font-mono"
            autoFocus
          />
          <p className="text-xs text-muted-foreground">
            Lowercase, digits, dashes. 2&ndash;64 characters. Must
            start and end with an alphanumeric character.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="tenant-display">Display name</Label>
          <Input
            id="tenant-display"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            placeholder="Acme (production)"
          />
          <p className="text-xs text-muted-foreground">
            Human-facing label. Shown in the tenant switcher and audit
            log; free-form up to 200 characters.
          </p>
        </div>

        {clientError && (
          <Alert variant="destructive">
            <AlertTitle>Check the input</AlertTitle>
            <AlertDescription>{clientError}</AlertDescription>
          </Alert>
        )}

        {createM.isError && (
          <Alert variant="destructive">
            <AlertTitle>Failed to create tenant</AlertTitle>
            <AlertDescription>
              {createM.error?.message ?? "Unknown error."}
            </AlertDescription>
          </Alert>
        )}
      </div>

      <DialogFooter>
        <DialogClose asChild>
          <Button variant="ghost" disabled={createM.isPending}>
            Cancel
          </Button>
        </DialogClose>
        <Button onClick={submit} disabled={createM.isPending}>
          {createM.isPending ? "Creating…" : "Create tenant"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}
