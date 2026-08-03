/**
 * Route: /connections/$id/edit — page 2.6 of the console (Batch C2.6).
 *
 * Wiring plan reference: docs/web-console/UI.md §"Batch C2" row 2.6 and
 * docs/web-console/web-console-api-plan.md §11.L2 row 2.6.
 *
 * File is named `connections_.$id.edit.tsx` (underscore-before-dot
 * escape) so TanStack file routing maps it to
 * `/connections/$id/edit` as a top-level route rather than nesting
 * it under `connections.tsx`. Same convention as
 * `connections_.$id.tsx` (C2.2) and `connections_.new.tsx` (C1).
 *
 * This slice ships the edit + upgrade surface the detail hub's
 * "Edit" header button links to. Two side-by-side cards:
 *
 *   1. Edit config → PATCH /v1/connectors/{id}
 *      Fields: display_name, default_capability, state (dropdown),
 *      config (JSON textarea, client-side JSON.parse validation
 *      mirroring the wizard's `configText` handling in
 *      connections_.new.tsx). Only *changed* fields are sent — a
 *      no-op submit produces an empty body.
 *
 *   2. Upgrade version → POST /v1/connectors/{id}:upgrade?target_version=…
 *      Populated from `useConnectorVersions(package_name)` filtered
 *      to `lifecycle === "published"` (same filter the wizard uses).
 *      Current version is disabled in the dropdown. Confirming an
 *      upgrade opens an AlertDialog because the runtime plane may
 *      restart the instance — this matches the destructive-confirm
 *      idiom introduced by TeardownButton (C2.3).
 *
 * On any successful mutation we `toast.success(...)` and
 * `navigate({ to: "/connections/$id" })` so the operator lands on
 * the detail hub with the newly-updated values already visible
 * (the hooks invalidate `qk.instance(id)` on success).
 */

import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { ArrowLeft, ArrowUpCircle, Cog, Save, Shield } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { ErrorCard, PageSkeleton } from "@/components/page-skeleton";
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
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api/client";
import {
  useConnectorInstance,
  useConnectorVersions,
  usePatchConnectorInstance,
  useUpgradeConnectorInstance,
} from "@/lib/api/hooks";
import type {
  ConnectorInstance,
  ConnectorInstanceUpdate,
  ConnectorVersion,
} from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/connections_/$id/edit")({
  head: ({ params }) => ({
    meta: [{ title: `Edit ${params.id} · plumbr` }],
  }),
  component: EditConnection,
});


// ---------------------------------------------------------------------------
// Small helpers (kept local; mirror C2.2 / C2.3 / C2.4 / C2.5 conventions).
// ---------------------------------------------------------------------------

/** Human-readable summary of an ApiError for inline banners. */
function errorLine(err: ApiError | null): string {
  if (!err) return "";
  const upstream = err.extra?.upstream as { detail?: string } | undefined;
  if (upstream?.detail) return `${err.status}: ${upstream.detail}`;
  return `${err.status} ${err.title}: ${err.detail}`;
}

/** Stable JSON.stringify(…, 2) that never throws on scalar/object values. */
function prettyJson(v: unknown): string {
  try {
    return JSON.stringify(v, null, 2);
  } catch {
    return "{}";
  }
}

const STATE_OPTIONS = ["active", "paused", "disabled"] as const;
type StateValue = (typeof STATE_OPTIONS)[number];

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function EditConnection() {
  const { id } = Route.useParams();

  const instanceQuery = useConnectorInstance(id);

  if (instanceQuery.isLoading) {
    return <PageSkeleton rows={4} label="Loading connection…" />;
  }

  if (instanceQuery.isError) {
    return (
      <div className="mx-auto max-w-5xl space-y-6 p-6 lg:p-8">
        <BackLink id={id} />
        <ErrorCard
          error={instanceQuery.error}
          title="Failed to load connection."
          onRetry={() => instanceQuery.refetch()}
        />
      </div>
    );
  }

  const instance = instanceQuery.data;
  if (!instance) {
    return (
      <div className="mx-auto max-w-5xl space-y-6 p-6 lg:p-8">
        <BackLink id={id} />
        <Card>
          <CardContent className="py-8 text-center text-sm text-muted-foreground">
            Connection not found.
          </CardContent>
        </Card>
      </div>
    );
  }

  return <EditConnectionLoaded instance={instance} />;
}

function EditConnectionLoaded({ instance }: { instance: ConnectorInstance }) {
  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6 lg:p-8">
      <BackLink id={instance.id} />

      <PageHeader
        eyebrow="Edit connection"
        title={instance.display_name}
        description={
          <span className="font-mono text-xs">{instance.name}</span>
        }
      />

      <div className="grid gap-4 lg:grid-cols-2">
        <EditConfigCard instance={instance} />
        <UpgradeCard instance={instance} />
      </div>
    </div>
  );
}


// ---------------------------------------------------------------------------
// Edit-config card → PATCH /v1/connectors/{id}
// ---------------------------------------------------------------------------

function EditConfigCard({ instance }: { instance: ConnectorInstance }) {
  const nav = useNavigate();

  // Local form state, seeded from the loaded instance. We keep the
  // config as text so JSON edits round-trip verbatim; a schema-driven
  // form is on the roadmap (same note as connections_.new.tsx).
  const [displayName, setDisplayName] = useState<string>(instance.display_name);
  const [defaultCapability, setDefaultCapability] = useState<string>(
    instance.default_capability ?? "",
  );
  const [state, setState] = useState<StateValue>(
    (STATE_OPTIONS as readonly string[]).includes(instance.state)
      ? (instance.state as StateValue)
      : "active",
  );
  const [configText, setConfigText] = useState<string>(
    prettyJson(instance.config),
  );
  const [configError, setConfigError] = useState<string | null>(null);

  const patch = usePatchConnectorInstance(instance.id);

  // Build a minimal `ConnectorInstanceUpdate` — only send fields the
  // operator actually changed. Keeps the audit log tight and avoids
  // clobbering fields another admin edited from another tab.
  function buildPatchBody(): ConnectorInstanceUpdate | null {
    let parsedConfig: Record<string, unknown> | null = null;
    try {
      parsedConfig = JSON.parse(configText || "{}") as Record<string, unknown>;
      setConfigError(null);
    } catch (err) {
      setConfigError(err instanceof Error ? err.message : String(err));
      return null;
    }

    const body: ConnectorInstanceUpdate = {};

    if (displayName !== instance.display_name) {
      body.display_name = displayName;
    }
    const originalCap = instance.default_capability ?? "";
    const nextCap = defaultCapability.trim();
    if (nextCap !== originalCap) {
      body.default_capability = nextCap === "" ? null : nextCap;
    }
    if (state !== instance.state) {
      body.state = state;
    }
    // Structural diff: compare re-stringified JSON at the same indent
    // as the seed so purely-cosmetic whitespace edits don't count.
    if (prettyJson(parsedConfig) !== prettyJson(instance.config)) {
      body.config = parsedConfig ?? {};
    }
    return body;
  }

  function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    const body = buildPatchBody();
    if (!body) return;
    if (Object.keys(body).length === 0) {
      toast.message("No changes to save.");
      return;
    }
    patch.mutate(body, {
      onSuccess: (updated) => {
        toast.success(`Saved changes to ${updated.display_name}.`);
        nav({ to: "/connections/$id", params: { id: instance.id } });
      },
    });
  }

  const errText = errorLine(patch.error ?? null);
  const busy = patch.isPending;

  return (
    <Card>
      <CardContent className="space-y-5 p-6">
        <div className="flex items-center gap-2">
          <Cog className="h-4 w-4 text-brand" />
          <h2 className="text-sm font-semibold uppercase tracking-wider text-muted-foreground">
            Edit config
          </h2>
        </div>

        <form onSubmit={onSubmit} className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="display_name">Display name</Label>
            <Input
              id="display_name"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              placeholder="Salesforce — Orders (prod)"
              disabled={busy}
            />
            <p className="text-xs text-muted-foreground">
              Human-friendly label shown in the console. The stable id{" "}
              <code className="rounded bg-muted px-1 font-mono">
                {instance.name}
              </code>{" "}
              can’t be changed.
            </p>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="default_capability">Default capability</Label>
              <Input
                id="default_capability"
                value={defaultCapability}
                onChange={(e) => setDefaultCapability(e.target.value)}
                placeholder="orders.fetch"
                disabled={busy}
              />
              <p className="text-xs text-muted-foreground">
                Optional. Used when a plan/run doesn’t specify one.
              </p>
            </div>

            <div className="space-y-2">
              <Label htmlFor="state">Lifecycle state</Label>
              <select
                id="state"
                value={state}
                onChange={(e) => setState(e.target.value as StateValue)}
                disabled={busy}
                className={cn(
                  "flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm",
                  "shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                  "disabled:cursor-not-allowed disabled:opacity-50",
                )}
              >
                {STATE_OPTIONS.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
              <p className="text-xs text-muted-foreground">
                <em>paused</em> stops scheduled runs but keeps checkpoints.{" "}
                <em>disabled</em> also blocks manual triggers.
              </p>
            </div>
          </div>

          <div className="space-y-2">
            <Label htmlFor="config">Config (JSON)</Label>
            <Textarea
              id="config"
              value={configText}
              onChange={(e) => setConfigText(e.target.value)}
              className="font-mono text-xs"
              rows={12}
              spellCheck={false}
              disabled={busy}
            />
            {configError ? (
              <p className="text-xs text-destructive">
                JSON error: {configError}
              </p>
            ) : (
              <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <Shield className="h-3 w-3 text-brand" />
                Raw config. The runtime validates on save; a schema-driven
                form is on the roadmap.
              </p>
            )}
          </div>

          {patch.isError ? (
            <Alert variant="destructive">
              <AlertDescription>{errText}</AlertDescription>
            </Alert>
          ) : null}

          <div className="flex items-center justify-between pt-2">
            <Button asChild variant="ghost" disabled={busy}>
              <Link to="/connections/$id" params={{ id: instance.id }}>
                Cancel
              </Link>
            </Button>
            <Button
              type="submit"
              disabled={busy}
              className="bg-brand text-brand-foreground hover:bg-brand/90"
            >
              <Save className="mr-1.5 h-4 w-4" />
              {busy ? "Saving…" : "Save changes"}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}


// ---------------------------------------------------------------------------
// Upgrade card → POST /v1/connectors/{id}:upgrade?target_version=…
// ---------------------------------------------------------------------------

function UpgradeCard({ instance }: { instance: ConnectorInstance }) {
  const nav = useNavigate();

  const versionsQ = useConnectorVersions(instance.package_name);
  const publishedVersions = useMemo<ConnectorVersion[]>(
    () =>
      (versionsQ.data ?? []).filter((v) => v.lifecycle === "published"),
    [versionsQ.data],
  );

  // Default the picker to the newest version that isn't the current
  // one. `created_at` order comes from the server (DESC by default in
  // the router). Falls through to "" if nothing else is available,
  // which disables the confirm button.
  const suggested = useMemo(() => {
    const other = publishedVersions.find(
      (v) => v.version !== instance.package_version,
    );
    return other?.version ?? "";
  }, [publishedVersions, instance.package_version]);

  const [target, setTarget] = useState<string>("");
  const [confirmOpen, setConfirmOpen] = useState(false);

  // Use the operator's explicit pick if any, else the suggestion.
  const effectiveTarget = target || suggested;

  const upgrade = useUpgradeConnectorInstance(instance.id);

  function onConfirmUpgrade() {
    if (!effectiveTarget) return;
    upgrade.mutate(
      { target_version: effectiveTarget },
      {
        onSuccess: (updated) => {
          toast.success(
            `Upgraded ${updated.display_name} to ${updated.package_version}.`,
          );
          setConfirmOpen(false);
          nav({ to: "/connections/$id", params: { id: instance.id } });
        },
      },
    );
  }

  const busy = upgrade.isPending;
  const errText = errorLine(upgrade.error ?? null);
  const noOtherVersion =
    publishedVersions.length === 0 ||
    (publishedVersions.length === 1 &&
      publishedVersions[0]!.version === instance.package_version);

  return (
    <Card>
      <CardContent className="space-y-5 p-6">
        <div className="flex items-center gap-2">
          <ArrowUpCircle className="h-4 w-4 text-brand" />
          <h2 className="text-sm font-semibold uppercase tracking-wider text-muted-foreground">
            Upgrade version
          </h2>
        </div>

        <div className="space-y-2 text-sm">
          <div className="text-xs uppercase tracking-wider text-muted-foreground">
            Currently running
          </div>
          <div className="flex items-center gap-2">
            <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs">
              {instance.package_name}
            </code>
            <span className="text-muted-foreground">@</span>
            <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs">
              {instance.package_version}
            </code>
          </div>
        </div>

        <div className="space-y-2">
          <Label htmlFor="target_version">Target version</Label>
          {versionsQ.isLoading ? (
            <div className="text-sm text-muted-foreground">
              Loading versions…
            </div>
          ) : versionsQ.isError ? (
            <Alert variant="destructive">
              <AlertDescription>
                Couldn’t list versions for{" "}
                <code className="font-mono">{instance.package_name}</code>.
              </AlertDescription>
            </Alert>
          ) : noOtherVersion ? (
            <div className="text-sm text-muted-foreground">
              No other <em>published</em> version available. Publish one via{" "}
              <code className="rounded bg-muted px-1 font-mono">
                POST /v1/packages/{instance.package_name}/versions/&lt;v&gt;/lifecycle
              </code>
              .
            </div>
          ) : (
            <select
              id="target_version"
              value={effectiveTarget}
              onChange={(e) => setTarget(e.target.value)}
              disabled={busy}
              className={cn(
                "flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm",
                "shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                "disabled:cursor-not-allowed disabled:opacity-50",
              )}
            >
              {publishedVersions.map((v) => {
                const isCurrent = v.version === instance.package_version;
                return (
                  <option
                    key={v.version}
                    value={v.version}
                    disabled={isCurrent}
                  >
                    {v.version}
                    {isCurrent ? " (current)" : ""}
                  </option>
                );
              })}
            </select>
          )}
          <p className="text-xs text-muted-foreground">
            Only <Badge variant="secondary">published</Badge> versions can be
            selected. Deprecated / draft builds are hidden.
          </p>
        </div>

        {upgrade.isError ? (
          <Alert variant="destructive">
            <AlertDescription>{errText}</AlertDescription>
          </Alert>
        ) : null}

        <div className="flex items-center justify-end pt-2">
          <Button
            type="button"
            disabled={
              busy ||
              noOtherVersion ||
              !effectiveTarget ||
              effectiveTarget === instance.package_version
            }
            onClick={() => setConfirmOpen(true)}
            className="bg-brand text-brand-foreground hover:bg-brand/90"
          >
            <ArrowUpCircle className="mr-1.5 h-4 w-4" />
            {busy ? "Upgrading…" : "Upgrade"}
          </Button>
        </div>

        <AlertDialog
          open={confirmOpen}
          onOpenChange={(open) => {
            if (!busy) setConfirmOpen(open);
            if (!open) upgrade.reset();
          }}
        >
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>
                Upgrade to {effectiveTarget}?
              </AlertDialogTitle>
              <AlertDialogDescription>
                This asks the runtime plane to swap{" "}
                <span className="font-mono">{instance.display_name}</span>{" "}
                from{" "}
                <span className="font-mono">{instance.package_version}</span>{" "}
                to <span className="font-mono">{effectiveTarget}</span>. The
                connection may briefly restart; in-flight runs finish under
                the previous version, subsequent runs use the new one.
              </AlertDialogDescription>
            </AlertDialogHeader>
            {upgrade.isError ? (
              <Alert variant="destructive">
                <AlertDescription>{errText}</AlertDescription>
              </Alert>
            ) : null}
            <AlertDialogFooter>
              <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
              <AlertDialogAction
                onClick={(e) => {
                  e.preventDefault();
                  onConfirmUpgrade();
                }}
                disabled={busy || !effectiveTarget}
                className="bg-brand text-brand-foreground hover:bg-brand/90"
              >
                {busy ? "Upgrading…" : "Upgrade"}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </CardContent>
    </Card>
  );
}


// ---------------------------------------------------------------------------
// Presentational bits (kept local)
// ---------------------------------------------------------------------------

function BackLink({ id }: { id: string }) {
  return (
    <Link
      to="/connections/$id"
      params={{ id }}
      className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft className="h-3.5 w-3.5" />
      Back to connection
    </Link>
  );
}
