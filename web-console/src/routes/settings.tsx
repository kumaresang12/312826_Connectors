/**
 * Route: /settings — the operator's workspace preferences page.
 *
 * Wiring plan reference: docs/web-console/UI.md rows 1.5 (PAT tab) and Batch
 * C4 plan block ("C4.7 — 1.5 PAT tab on settings.tsx"). Batch C4
 * turns the previous "Coming soon" stub into a real page with a
 * Tabs shell.
 *
 * Today's tabs:
 *   - Personal access tokens (C4.7): list/create/revoke PATs.
 *   - General: placeholder for workspace-level toggles (dark
 *     mode is provided by the OS media query; nothing here yet).
 *
 * The tenant scope comes from the tenant switcher via
 * `getActiveTenant()` — same pattern as `secrets.tsx`. The
 * server's PAT endpoints accept an optional `tenant_id` filter
 * on list and a required `tenant_id` on create.
 *
 * Security posture: the plaintext token is returned exactly
 * once, in the response to POST /v1/pats. The console renders
 * it in an inline banner with a Copy button and no persistence
 * — closing the banner (or navigating away) removes the last
 * copy from the DOM. Every subsequent row shows a masked
 * "cfp_…" label instead.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  Copy,
  KeyRound,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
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
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { getActiveTenant } from "@/lib/api/client";
import { useCreatePAT, usePATs, useRevokePAT } from "@/lib/api/hooks";
import type { PAT, PATIssued } from "@/lib/api/schemas";
import { PATCreateSchema } from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/settings")({
  head: () => ({
    meta: [
      { title: "Settings · plumbr" },
      {
        name: "description",
        content:
          "Workspace preferences — personal access tokens and general options.",
      },
    ],
  }),
  component: SettingsPage,
});

const DEFAULT_TENANT_ID = "dev";

function SettingsPage() {
  return (
    <div className="mx-auto max-w-5xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Workspace"
        title="Settings"
        description="Personal access tokens and other workspace-scoped preferences."
      />

      <Tabs defaultValue="pats" className="space-y-4">
        <TabsList>
          <TabsTrigger value="pats">Personal access tokens</TabsTrigger>
          <TabsTrigger value="general">General</TabsTrigger>
        </TabsList>

        <TabsContent value="pats">
          <PatsTab />
        </TabsContent>
        <TabsContent value="general">
          <GeneralTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}

// ---------------------------------------------------------------------------
// General tab — placeholder. Kept explicit rather than deleting the
// second tab so the shell is obviously extensible.
// ---------------------------------------------------------------------------

function GeneralTab() {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">General</CardTitle>
        <CardDescription>
          Workspace-level preferences will appear here (theme, default
          filters, etc.). Nothing tunable today.
        </CardDescription>
      </CardHeader>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// PAT tab
// ---------------------------------------------------------------------------

function PatsTab() {
  const tenantId = getActiveTenant() ?? DEFAULT_TENANT_ID;
  const patsQ = usePATs({ tenant_id: tenantId });
  const [q, setQ] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  // The plaintext of the last-issued PAT. Rendered in a one-time
  // banner so the operator can copy it before it disappears on tab
  // switch or navigation.
  const [issued, setIssued] = useState<PATIssued | null>(null);

  const rows = useMemo(() => {
    const all = patsQ.data ?? [];
    const needle = q.trim().toLowerCase();
    if (!needle) return all;
    return all.filter(
      (p) =>
        p.name.toLowerCase().includes(needle) ||
        p.subject.toLowerCase().includes(needle) ||
        p.id.toLowerCase().includes(needle),
    );
  }, [patsQ.data, q]);

  return (
    <div className="space-y-4">
      {issued && (
        <IssuedTokenBanner
          pat={issued}
          onDismiss={() => setIssued(null)}
        />
      )}

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            placeholder="Search by name, subject, or id"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            className="pl-9"
          />
        </div>
        <div className="text-xs text-muted-foreground">
          Tenant <code className="font-mono">{tenantId}</code>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => patsQ.refetch()}
          disabled={patsQ.isFetching}
        >
          <RefreshCw
            className={
              patsQ.isFetching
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
              New token
            </Button>
          </DialogTrigger>
          <CreatePATDialog
            tenantId={tenantId}
            onIssued={(pat) => {
              setIssued(pat);
              setCreateOpen(false);
            }}
          />
        </Dialog>
      </div>

      <Card className="overflow-hidden">
        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">Name</th>
              <th className="px-4 py-2 text-left font-medium">Subject</th>
              <th className="px-4 py-2 text-left font-medium">Scopes</th>
              <th className="px-4 py-2 text-left font-medium">Created</th>
              <th className="px-4 py-2 text-left font-medium">Status</th>
              <th className="w-16 px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((p) => (
              <PatRow key={p.id} p={p} />
            ))}
          </tbody>
        </table>

        {patsQ.isLoading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading tokens&hellip;
          </div>
        ) : patsQ.isError ? (
          <div className="space-y-1 py-12 text-center text-sm">
            <div className="text-destructive">Failed to load tokens.</div>
            <div className="text-muted-foreground">
              {patsQ.error?.message ?? "Unknown error."}
            </div>
          </div>
        ) : rows.length === 0 ? (
          <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <KeyRound className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {q.trim()
                ? "No matches."
                : "No personal access tokens."}
            </div>
          </div>
        ) : null}
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// One-time issued-token banner
// ---------------------------------------------------------------------------

function IssuedTokenBanner({
  pat,
  onDismiss,
}: {
  pat: PATIssued;
  onDismiss: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(pat.plaintext);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // clipboard blocked; the token is still selectable inline
    }
  };
  return (
    <Alert>
      <ShieldAlert className="h-4 w-4" />
      <AlertTitle>Copy this token now</AlertTitle>
      <AlertDescription asChild>
        <div className="space-y-2">
          <p className="text-xs">
            This is the only time the plaintext appears. Store it in a
            secret manager; a lost token must be revoked and reissued.
          </p>
          <div className="flex items-center gap-2">
            <code className="min-w-0 flex-1 truncate rounded bg-muted px-2 py-1 font-mono text-xs">
              {pat.plaintext}
            </code>
            <Button variant="outline" size="sm" onClick={copy}>
              <Copy className="mr-1.5 h-3.5 w-3.5" />
              {copied ? "Copied" : "Copy"}
            </Button>
            <Button variant="ghost" size="sm" onClick={onDismiss}>
              Dismiss
            </Button>
          </div>
        </div>
      </AlertDescription>
    </Alert>
  );
}

// ---------------------------------------------------------------------------
// Row + Revoke
// ---------------------------------------------------------------------------

function PatRow({ p }: { p: PAT }) {
  const [open, setOpen] = useState(false);
  const revokeM = useRevokePAT();
  const revoked = !!p.revoked_at;
  const expired =
    !!p.expires_at && new Date(p.expires_at).getTime() < Date.now();

  return (
    <tr className="hover:bg-muted/30">
      <td className="px-4 py-3 font-medium">{p.name}</td>
      <td className="px-4 py-3 font-mono text-xs text-muted-foreground">
        {p.subject}
      </td>
      <td className="px-4 py-3">
        <div className="flex flex-wrap gap-1">
          {p.scopes.length === 0 ? (
            <span className="text-muted-foreground">—</span>
          ) : (
            p.scopes.map((s) => (
              <Badge key={s} variant="outline" className="font-mono text-[10px]">
                {s}
              </Badge>
            ))
          )}
        </div>
      </td>
      <td className="px-4 py-3 text-muted-foreground">
        {formatRelative(p.created_at)}
      </td>
      <td className="px-4 py-3">
        {revoked ? (
          <Badge
            variant="outline"
            className="border-destructive/40 bg-destructive/10 text-destructive"
          >
            Revoked
          </Badge>
        ) : expired ? (
          <Badge
            variant="outline"
            className="border-warning/40 bg-warning/10 text-warning"
          >
            Expired
          </Badge>
        ) : (
          <Badge
            variant="outline"
            className="border-success/40 bg-success/10 text-success"
          >
            Active
          </Badge>
        )}
      </td>
      <td className="px-4 py-3 text-right">
        {!revoked && (
          <AlertDialog open={open} onOpenChange={setOpen}>
            <Button
              variant="ghost"
              size="icon"
              className="h-7 w-7 text-destructive hover:text-destructive"
              title="Revoke"
              onClick={() => setOpen(true)}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>Revoke this token?</AlertDialogTitle>
                <AlertDialogDescription>
                  Revocation is immediate and idempotent. Any process
                  still holding this token starts getting 401s on the
                  next call. This action can't be undone — reissue a
                  new token if the process still needs one.
                </AlertDialogDescription>
              </AlertDialogHeader>
              {revokeM.isError && (
                <Alert variant="destructive">
                  <AlertTitle>Revoke failed</AlertTitle>
                  <AlertDescription>
                    {revokeM.error?.message ?? "Unknown error."}
                  </AlertDescription>
                </Alert>
              )}
              <AlertDialogFooter>
                <AlertDialogCancel disabled={revokeM.isPending}>
                  Cancel
                </AlertDialogCancel>
                <AlertDialogAction
                  className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
                  disabled={revokeM.isPending}
                  onClick={(e) => {
                    e.preventDefault();
                    revokeM.mutate(p.id, {
                      onSuccess: () => setOpen(false),
                    });
                  }}
                >
                  {revokeM.isPending ? "Revoking…" : "Revoke"}
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        )}
      </td>
    </tr>
  );
}

// ---------------------------------------------------------------------------
// Create dialog
// ---------------------------------------------------------------------------

function CreatePATDialog({
  tenantId,
  onIssued,
}: {
  tenantId: string;
  onIssued: (pat: PATIssued) => void;
}) {
  const createM = useCreatePAT();
  const [name, setName] = useState("");
  const [subject, setSubject] = useState("");
  const [scopesRaw, setScopesRaw] = useState("");
  const [ttlDays, setTtlDays] = useState<string>("90");
  const [clientError, setClientError] = useState<string | null>(null);

  const submit = () => {
    setClientError(null);
    const scopes = scopesRaw
      .split(/[\s,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const ttl = ttlDays.trim() === "" ? null : Number(ttlDays);
    const parsed = PATCreateSchema.safeParse({
      tenant_id: tenantId,
      subject: subject.trim(),
      name: name.trim(),
      scopes,
      ttl_seconds: ttl == null ? null : ttl * 86400,
    });
    if (!parsed.success) {
      const first = parsed.error.issues[0];
      setClientError(
        first ? `${first.path.join(".")}: ${first.message}` : "Invalid input.",
      );
      return;
    }
    createM.mutate(parsed.data, {
      onSuccess: (issued) => {
        setName("");
        setSubject("");
        setScopesRaw("");
        setTtlDays("90");
        onIssued(issued);
      },
    });
  };

  return (
    <DialogContent className="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          <KeyRound className="h-4 w-4 text-brand" />
          New personal access token
        </DialogTitle>
        <DialogDescription>
          Mint a bearer token for a service account or a script.
          The plaintext is shown exactly once after issuance and
          cannot be recovered.
        </DialogDescription>
      </DialogHeader>

      <div className="space-y-4">
        <div className="space-y-1.5">
          <Label htmlFor="pat-tenant">Tenant</Label>
          <Input id="pat-tenant" value={tenantId} readOnly className="font-mono" />
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="pat-name">Name</Label>
          <Input
            id="pat-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="ci-publisher"
            autoFocus
          />
          <p className="text-xs text-muted-foreground">
            Human-facing label. Shown in this list and in the audit log.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="pat-subject">Subject</Label>
          <Input
            id="pat-subject"
            value={subject}
            onChange={(e) => setSubject(e.target.value)}
            placeholder="urn:cf:sa:acme:ci-publisher"
            className="font-mono"
          />
          <p className="text-xs text-muted-foreground">
            Identity the token authenticates as. Usually a service
            account URN; free-form up to 512 characters.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="pat-scopes">Scopes</Label>
          <Input
            id="pat-scopes"
            value={scopesRaw}
            onChange={(e) => setScopesRaw(e.target.value)}
            placeholder="mcp:call:acme__list_accounts, packages:publish"
            className="font-mono text-xs"
          />
          <p className="text-xs text-muted-foreground">
            Comma- or whitespace-separated. See the cf-auth scope
            grammar in <code>libs/cf-auth</code>.
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="pat-ttl">TTL (days)</Label>
          <Input
            id="pat-ttl"
            type="number"
            min={1}
            max={365}
            value={ttlDays}
            onChange={(e) => setTtlDays(e.target.value)}
            className="w-32 font-mono"
          />
          <p className="text-xs text-muted-foreground">
            Blank = no expiry (not recommended). Max 365 days.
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
            <AlertTitle>Failed to issue token</AlertTitle>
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
          {createM.isPending ? "Issuing…" : "Issue token"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}
