/**
 * Route: /secrets — page 5.1 of the console.
 *
 * Wiring plan reference: docs/web-console/UI.md row 5.1 and
 * docs/web-console/web-console-pages.md §5.1.
 *
 * "Secret references" == metadata rows that name a Vault URI holding
 * the actual credential. The control plane and this UI **never** see
 * the secret value; the runtime resolves it through the auth broker
 * at execution time (see libs/cf-auth/broker.py + the SecretRef model
 * in libs/cf-core/src/cf_core/config.py). This page therefore lists
 * `(id, tenant, alias, vault URI, created_at)` and offers a Create
 * dialog — nothing that could leak plaintext.
 *
 * Data comes from:
 *   - GET  /v1/secrets/refs   via useSecretRefs({ tenant_id })
 *   - POST /v1/secrets/refs   via useCreateSecretRef()
 *
 * Row 5.2 ("rotation status" drawer) is P3 and deferred until the
 * `/v1/secret-refs/{id}/rotation` endpoint lands (see
 * services/control-plane-api/src/control_plane_api/routers/
 * secret_rotation.py, currently 501). Until then, the SecretRef
 * schema only carries `created_at`; `age`, `next rotation`, and
 * `last verified` columns from docs/web-console/web-console-pages.md §5.1 are
 * intentionally omitted rather than mocked.
 *
 * This page also unblocks the wizard's secret-ref autocomplete in
 * /connections/new (A.2 backfill from batch C1). That swap belongs
 * with the wizard edit; here we just ship the reader/writer.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  Copy,
  KeyRound,
  Lock,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
} from "lucide-react";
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
import { getActiveTenant } from "@/lib/api/client";
import { useCreateSecretRef, useSecretRefs } from "@/lib/api/hooks";
import type { SecretRef } from "@/lib/api/schemas";
import { SecretRefCreateSchema } from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/secrets")({
  head: () => ({
    meta: [
      { title: "Secrets \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Vault-backed secret references \u2014 metadata only, values never leave Vault.",
      },
    ],
  }),
  component: SecretsPage,
});

// Same default as connections_.new.tsx; keeps the two pages in sync
// on which tenant they scope their queries to when the tenant
// switcher hasn't chosen one yet.
const DEFAULT_TENANT_ID = "dev";

function SecretsPage() {
  const tenantId = getActiveTenant() ?? DEFAULT_TENANT_ID;

  const refsQ = useSecretRefs({ tenant_id: tenantId });
  const [q, setQ] = useState("");
  const [createOpen, setCreateOpen] = useState(false);

  const rows = useMemo(() => {
    const all = refsQ.data ?? [];
    const needle = q.trim().toLowerCase();
    if (!needle) return all;
    return all.filter(
      (r) =>
        r.alias.toLowerCase().includes(needle) ||
        r.uri.toLowerCase().includes(needle) ||
        r.id.toLowerCase().includes(needle),
    );
  }, [refsQ.data, q]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Security"
        title="Secrets"
        description={
          <span className="inline-flex items-center gap-1.5">
            <Lock className="h-3.5 w-3.5 text-brand" />
            Vault-backed references only &mdash; plumbr never sees the secret value.
          </span>
        }
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => refsQ.refetch()}
              disabled={refsQ.isFetching}
            >
              <RefreshCw
                className={
                  refsQ.isFetching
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
                  New secret reference
                </Button>
              </DialogTrigger>
              <CreateSecretRefDialog
                tenantId={tenantId}
                onSuccess={() => setCreateOpen(false)}
              />
            </Dialog>
          </div>
        }
      />

      <Alert>
        <ShieldCheck className="h-4 w-4" />
        <AlertTitle>Metadata only</AlertTitle>
        <AlertDescription>
          Registering a reference records the Vault URI that the runtime
          resolves at execution time. Rotation status (age, next
          rotation, last verified) will appear here once the
          <code className="mx-1">/v1/secret-refs/&#123;id&#125;/rotation</code>
          endpoint is wired.
        </AlertDescription>
      </Alert>

      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <div className="relative min-w-0 flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              placeholder="Search by alias, URI, or id"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              className="pl-9"
            />
          </div>
          <div className="text-xs text-muted-foreground">
            Tenant <span className="font-mono">{tenantId}</span>
          </div>
        </div>

        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">Alias</th>
              <th className="px-4 py-2 text-left font-medium">Vault URI</th>
              <th className="px-4 py-2 text-left font-medium">Created</th>
              <th className="px-4 py-2 text-left font-medium">ID</th>
              <th className="w-10 px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((r) => (
              <SecretRefRow key={r.id} r={r} />
            ))}
          </tbody>
        </table>

        {refsQ.isLoading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading secret references&hellip;
          </div>
        ) : refsQ.isError ? (
          <div className="space-y-1 py-12 text-center text-sm">
            <div className="text-destructive">
              Failed to load secret references.
            </div>
            <div className="text-muted-foreground">
              {refsQ.error?.message ?? "Unknown error."}
            </div>
          </div>
        ) : rows.length === 0 ? (
          <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <KeyRound className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {q.trim()
                ? "No matches."
                : "No secret references yet. Click New secret reference to register one."}
            </div>
          </div>
        ) : null}
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Row — one Vault-backed reference. We render the URI as monospace with a
// copy button; the URI itself is not sensitive (it names where the value
// lives, not the value). Alias is the human-facing handle every connector
// config points at via `SecretRef.alias`.
// ---------------------------------------------------------------------------

function SecretRefRow({ r }: { r: SecretRef }) {
  const [copied, setCopied] = useState(false);

  const copyUri = async () => {
    try {
      await navigator.clipboard.writeText(r.uri);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // clipboard permission denied; swallow silently — the URI is
      // already selectable in-place.
    }
  };

  return (
    <tr className="hover:bg-muted/30">
      <td className="px-4 py-3">
        <div className="flex items-center gap-2">
          <KeyRound className="h-3.5 w-3.5 text-brand" />
          <span className="font-medium">{r.alias}</span>
        </div>
      </td>
      <td className="px-4 py-3">
        <div className="flex items-center gap-2">
          <code
            className="min-w-0 truncate rounded bg-muted px-2 py-0.5 font-mono text-xs"
            title={r.uri}
          >
            {r.uri}
          </code>
          <Button
            variant="ghost"
            size="icon"
            className="h-6 w-6 shrink-0"
            onClick={copyUri}
            title={copied ? "Copied" : "Copy URI"}
          >
            <Copy className="h-3.5 w-3.5" />
          </Button>
        </div>
      </td>
      <td className="px-4 py-3 text-muted-foreground">
        {formatRelative(r.created_at)}
      </td>
      <td className="px-4 py-3 font-mono text-xs text-muted-foreground">
        {r.id.slice(0, 12)}
      </td>
      <td className="px-4 py-3" />
    </tr>
  );
}

// ---------------------------------------------------------------------------
// Create dialog — mints a new (tenant, alias, vault URI) row. The tenant
// comes from the tenant switcher (or DEFAULT_TENANT_ID); alias + URI are
// user-supplied and validated with SecretRefCreateSchema so we surface the
// same regex the server enforces before we round-trip.
// ---------------------------------------------------------------------------

function CreateSecretRefDialog({
  tenantId,
  onSuccess,
}: {
  tenantId: string;
  onSuccess: () => void;
}) {
  const createM = useCreateSecretRef();
  const [alias, setAlias] = useState("");
  const [uri, setUri] = useState("");
  const [clientError, setClientError] = useState<string | null>(null);

  const submit = () => {
    setClientError(null);
    const parsed = SecretRefCreateSchema.safeParse({
      tenant_id: tenantId,
      alias: alias.trim(),
      uri: uri.trim(),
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
        setAlias("");
        setUri("");
        onSuccess();
      },
    });
  };

  return (
    <DialogContent className="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          <KeyRound className="h-4 w-4 text-brand" />
          New secret reference
        </DialogTitle>
        <DialogDescription>
          Register a Vault URI under a stable alias. Connector configs
          reference it by <code>alias</code>; the runtime resolves the
          actual value at execution time.
        </DialogDescription>
      </DialogHeader>

      <div className="space-y-4">
        <div className="space-y-1.5">
          <Label htmlFor="secret-tenant">Tenant</Label>
          <Input
            id="secret-tenant"
            value={tenantId}
            readOnly
            className="font-mono"
          />
          <p className="text-xs text-muted-foreground">
            Switch tenants from the top-right selector if you need a
            different scope.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="secret-alias">Alias</Label>
          <Input
            id="secret-alias"
            value={alias}
            onChange={(e) => setAlias(e.target.value)}
            placeholder="salesforce_prod_token"
            className="font-mono"
            autoFocus
          />
          <p className="text-xs text-muted-foreground">
            Lowercase, digits, dashes, underscores. 2&ndash;64 chars.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="secret-uri">Vault URI</Label>
          <Input
            id="secret-uri"
            value={uri}
            onChange={(e) => setUri(e.target.value)}
            placeholder="vault://kv/data/tenants/acme/salesforce#token"
            className="font-mono"
          />
          <p className="text-xs text-muted-foreground">
            Must start with <code>vault://</code>. The optional
            <code className="mx-1">#field</code> fragment names a specific
            key inside a KV-v2 secret.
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
            <AlertTitle>Failed to register reference</AlertTitle>
            <AlertDescription>
              {createM.error?.message ?? "Unknown error."}
            </AlertDescription>
          </Alert>
        )}

        <Alert>
          <Lock className="h-4 w-4" />
          <AlertDescription className="text-xs">
            The secret value never leaves Vault; plumbr only stores the
            URI. Rotating the value in Vault takes effect on the next run
            without any change here.
          </AlertDescription>
        </Alert>
      </div>

      <DialogFooter>
        <DialogClose asChild>
          <Button variant="ghost" disabled={createM.isPending}>
            Cancel
          </Button>
        </DialogClose>
        <Button onClick={submit} disabled={createM.isPending}>
          {createM.isPending ? "Registering\u2026" : "Register reference"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}
