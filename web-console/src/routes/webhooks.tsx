/**
 * Route: /webhooks -- page 12.2 of the console (Batch C7.4).
 *
 * Webhook subscriptions. Manages outbound event subscriptions for run
 * / DLQ / alert events. Reads and writes through the console-gateway
 * alias `/v1/subscriptions/*` which the control-plane proxies to
 * `northbound-webhooks` (`/v1/webhooks/subscriptions/*`).
 *
 * Endpoints wired (via the C7.1 plumbing):
 *
 *   - GET    /v1/subscriptions        -> useSubscriptions
 *   - POST   /v1/subscriptions        -> useCreateSubscription
 *   - DELETE /v1/subscriptions/{id}   -> useDeleteSubscription
 *
 * Secret handling
 * ---------------
 * The POST response is the *only* time the server surfaces the raw
 * HMAC secret. There is no rotation endpoint. This page renders the
 * secret in a "reveal-once" card immediately after creation and
 * forces the operator to acknowledge before dismissing.
 *
 * UI shape
 * --------
 *   - PageHeader with Refresh + "New subscription" primary button.
 *   - Card with a table of subscriptions (id / tenant / url /
 *     capability / active) and a per-row Delete AlertDialog.
 *   - Create dialog validates client-side against the same regexes
 *     the server enforces (tenant slug, connector slug, https url).
 *   - Reveal-once secret card shown once after successful create.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  AlertTriangle,
  Copy,
  Eye,
  Plus,
  RefreshCw,
  Trash2,
  Webhook,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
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
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  useCreateSubscription,
  useDeleteSubscription,
  useSubscriptions,
} from "@/lib/api/hooks";
import type {
  Subscription,
  SubscriptionCreate,
  SubscriptionCreated,
} from "@/lib/api/schemas";
import { toast } from "sonner";

// Regexes lifted verbatim from northbound_webhooks.app SubscriptionCreate.
const TENANT_RE = /^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$/;
const CONNECTOR_RE = /^[a-z][a-z0-9_-]{1,62}[a-z0-9]$/;

export const Route = createFileRoute("/webhooks")({
  head: () => ({
    meta: [
      { title: "Webhook subscriptions \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Outbound webhooks for run, DLQ, and alert events. HMAC-signed by northbound-webhooks.",
      },
    ],
  }),
  component: WebhooksPage,
});


function WebhooksPage() {
  const subsQ = useSubscriptions();
  const [createOpen, setCreateOpen] = useState(false);
  const [revealed, setRevealed] = useState<SubscriptionCreated | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<Subscription | null>(null);

  const rows = subsQ.data ?? [];

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Integrations"
        title="Webhook subscriptions"
        description="Outbound HTTPS callbacks for run, DLQ, and alert events. HMAC-signed with a per-subscription secret."
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => subsQ.refetch()}
              disabled={subsQ.isFetching}
            >
              <RefreshCw
                className={
                  subsQ.isFetching
                    ? "mr-1.5 h-3.5 w-3.5 animate-spin"
                    : "mr-1.5 h-3.5 w-3.5"
                }
              />
              Refresh
            </Button>
            <Button size="sm" onClick={() => setCreateOpen(true)}>
              <Plus className="mr-1.5 h-3.5 w-3.5" />
              New subscription
            </Button>
          </div>
        }
      />

      {revealed ? (
        <RevealSecretCard
          created={revealed}
          onDismiss={() => setRevealed(null)}
        />
      ) : null}

      {subsQ.isError ? (
        <Alert variant="destructive">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>Could not load subscriptions</AlertTitle>
          <AlertDescription>{subsQ.error?.message}</AlertDescription>
        </Alert>
      ) : null}

      <SubscriptionsTable
        rows={rows}
        isLoading={subsQ.isLoading}
        onDelete={setConfirmDelete}
      />

      {createOpen ? (
        <CreateSubscriptionDialog
          open={createOpen}
          onOpenChange={setCreateOpen}
          onCreated={(row) => {
            setRevealed(row);
            setCreateOpen(false);
          }}
        />
      ) : null}

      {confirmDelete ? (
        <ConfirmDeleteDialog
          subscription={confirmDelete}
          onOpenChange={(next) => {
            if (!next) setConfirmDelete(null);
          }}
        />
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Reveal-once secret card
// ---------------------------------------------------------------------------

function RevealSecretCard(props: {
  created: SubscriptionCreated;
  onDismiss: () => void;
}) {
  const { created, onDismiss } = props;
  const copy = async () => {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard) {
        await navigator.clipboard.writeText(created.secret);
        toast.success("Secret copied to clipboard");
      } else {
        toast.info("Clipboard access is restricted; copy manually.");
      }
    } catch (cause) {
      toast.error("Could not copy", {
        description: cause instanceof Error ? cause.message : String(cause),
      });
    }
  };
  return (
    <Alert>
      <Eye className="h-4 w-4" />
      <AlertTitle>Copy the secret now &mdash; it will not be shown again</AlertTitle>
      <AlertDescription className="space-y-2">
        <p className="text-xs">
          Subscription <span className="font-mono">{created.id}</span> was
          created for <span className="font-mono">{created.url}</span>. Store
          the secret below in a safe place; the server does not expose it a
          second time and there is no rotation endpoint.
        </p>
        <pre className="overflow-auto rounded-md border border-border bg-muted/40 p-2 font-mono text-xs">
          {created.secret}
        </pre>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" onClick={copy}>
            <Copy className="mr-1.5 h-3.5 w-3.5" />
            Copy secret
          </Button>
          <Button variant="default" size="sm" onClick={onDismiss}>
            I have saved the secret
          </Button>
        </div>
      </AlertDescription>
    </Alert>
  );
}


// ---------------------------------------------------------------------------
// Subscriptions table
// ---------------------------------------------------------------------------

function SubscriptionsTable(props: {
  rows: Subscription[];
  isLoading: boolean;
  onDelete: (row: Subscription) => void;
}) {
  const { rows, isLoading, onDelete } = props;
  return (
    <Card className="overflow-hidden">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>ID</TableHead>
            <TableHead>Tenant</TableHead>
            <TableHead>URL</TableHead>
            <TableHead>Connector</TableHead>
            <TableHead>Capability</TableHead>
            <TableHead className="w-[6rem]">State</TableHead>
            <TableHead className="w-[6rem] text-right">Actions</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {isLoading ? (
            <TableRow>
              <TableCell colSpan={7} className="text-muted-foreground">
                Loading subscriptions&hellip;
              </TableCell>
            </TableRow>
          ) : rows.length === 0 ? (
            <TableRow>
              <TableCell colSpan={7} className="text-muted-foreground">
                <div className="flex items-center gap-2">
                  <Webhook className="h-4 w-4" />
                  No subscriptions yet. Use "New subscription" to add
                  the first HTTPS callback.
                </div>
              </TableCell>
            </TableRow>
          ) : (
            rows.map((row) => (
              <TableRow key={row.id}>
                <TableCell className="font-mono text-xs">{row.id}</TableCell>
                <TableCell className="font-mono text-xs">
                  {row.tenant_id}
                </TableCell>
                <TableCell className="max-w-[24rem] truncate font-mono text-xs" title={row.url}>
                  {row.url}
                </TableCell>
                <TableCell className="font-mono text-xs">
                  {row.connector ?? "\u2014"}
                </TableCell>
                <TableCell className="font-mono text-xs">
                  {row.capability ?? "\u2014"}
                </TableCell>
                <TableCell>
                  {row.active ? (
                    <Badge variant="secondary">active</Badge>
                  ) : (
                    <Badge variant="outline">paused</Badge>
                  )}
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => onDelete(row)}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </Button>
                </TableCell>
              </TableRow>
            ))
          )}
        </TableBody>
      </Table>
    </Card>
  );
}


// ---------------------------------------------------------------------------
// Create dialog -- mirrors the server's SubscriptionCreate contract.
// ---------------------------------------------------------------------------

function CreateSubscriptionDialog(props: {
  open: boolean;
  onOpenChange: (next: boolean) => void;
  onCreated: (row: SubscriptionCreated) => void;
}) {
  const { open, onOpenChange, onCreated } = props;
  const createM = useCreateSubscription();

  const [tenantId, setTenantId] = useState("");
  const [url, setUrl] = useState("https://");
  const [connector, setConnector] = useState("");
  const [capability, setCapability] = useState("");
  const [customSecret, setCustomSecret] = useState("");

  const validation = useMemo(() => {
    if (!TENANT_RE.test(tenantId)) {
      return "Tenant id must be a lowercase DNS label (a-z, 0-9, -).";
    }
    if (!url.startsWith("http://") && !url.startsWith("https://")) {
      return "URL must be an http(s) URL.";
    }
    try {
      new URL(url);
    } catch {
      return "URL is not well-formed.";
    }
    if (connector.length > 0 && !CONNECTOR_RE.test(connector)) {
      return "Connector slug must match [a-z][a-z0-9_-]*[a-z0-9] (2..64 chars).";
    }
    if (capability.length > 64) {
      return "Capability must be at most 64 characters.";
    }
    if (customSecret.length > 0 && (customSecret.length < 32 || customSecret.length > 256)) {
      return "Custom secret must be 32..256 characters (leave blank to auto-generate).";
    }
    return null;
  }, [tenantId, url, connector, capability, customSecret]);

  const canSubmit = validation === null && !createM.isPending;

  const onSubmit = () => {
    if (!canSubmit) return;
    const body: SubscriptionCreate = {
      tenant_id: tenantId,
      url,
      connector: connector.length > 0 ? connector : null,
      capability: capability.length > 0 ? capability : null,
      secret: customSecret.length > 0 ? customSecret : undefined,
    };
    createM.mutate(body, {
      onSuccess: (row) => onCreated(row),
    });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>New webhook subscription</DialogTitle>
          <DialogDescription>
            The server signs each delivery with an HMAC over the secret.
            Save the secret returned on success &mdash; it is not shown a
            second time.
          </DialogDescription>
        </DialogHeader>

        <div className="grid gap-3">
          <div className="grid gap-1">
            <Label htmlFor="whk-tenant">Tenant id</Label>
            <Input
              id="whk-tenant"
              value={tenantId}
              onChange={(e) => setTenantId(e.target.value)}
              placeholder="acme"
              autoComplete="off"
              maxLength={63}
            />
          </div>
          <div className="grid gap-1">
            <Label htmlFor="whk-url">Callback URL</Label>
            <Input
              id="whk-url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://hooks.example.com/plumbr"
              autoComplete="off"
              inputMode="url"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="grid gap-1">
              <Label htmlFor="whk-conn">Connector (optional)</Label>
              <Input
                id="whk-conn"
                value={connector}
                onChange={(e) => setConnector(e.target.value)}
                placeholder="salesforce-orders"
                maxLength={64}
              />
            </div>
            <div className="grid gap-1">
              <Label htmlFor="whk-cap">Capability (optional)</Label>
              <Input
                id="whk-cap"
                value={capability}
                onChange={(e) => setCapability(e.target.value)}
                placeholder="run.succeeded"
                maxLength={64}
              />
            </div>
          </div>
          <div className="grid gap-1">
            <Label htmlFor="whk-secret">Custom secret (optional)</Label>
            <Input
              id="whk-secret"
              value={customSecret}
              onChange={(e) => setCustomSecret(e.target.value)}
              placeholder="Leave blank to auto-generate a 256-bit token"
              autoComplete="off"
              maxLength={256}
            />
          </div>

          {validation ? (
            <p className="text-xs text-destructive">{validation}</p>
          ) : null}

          {createM.isError ? (
            <Alert variant="destructive">
              <AlertTriangle className="h-4 w-4" />
              <AlertTitle>Could not create subscription</AlertTitle>
              <AlertDescription>{createM.error?.message}</AlertDescription>
            </Alert>
          ) : null}
        </div>

        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline">Cancel</Button>
          </DialogClose>
          <Button onClick={onSubmit} disabled={!canSubmit}>
            {createM.isPending ? "Creating\u2026" : "Create subscription"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Delete confirmation
// ---------------------------------------------------------------------------

function ConfirmDeleteDialog(props: {
  subscription: Subscription;
  onOpenChange: (next: boolean) => void;
}) {
  const { subscription, onOpenChange } = props;
  const deleteM = useDeleteSubscription();

  const onConfirm = () => {
    deleteM.mutate(subscription.id, {
      onSuccess: () => {
        toast.success("Subscription deleted");
        onOpenChange(false);
      },
      onError: (err) => {
        toast.error("Could not delete", { description: err.message });
      },
    });
  };

  return (
    <AlertDialog open onOpenChange={onOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Delete subscription?</AlertDialogTitle>
          <AlertDialogDescription>
            The webhook at{" "}
            <span className="font-mono">{subscription.url}</span> will stop
            receiving events immediately. There is no undo, and the HMAC
            secret cannot be recovered &mdash; recreate the subscription if you
            need it back.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction
            onClick={onConfirm}
            disabled={deleteM.isPending}
          >
            {deleteM.isPending ? "Deleting\u2026" : "Delete"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
