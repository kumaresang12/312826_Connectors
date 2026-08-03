/**
 * Route: /connections — page 2.4 of the console.
 *
 * Wiring plan reference: docs/web-console/web-console-api-plan.md §11.L2, row 2.4.
 * "Connections" in the console UI == connector *instances* in the
 * control-plane model. One instance is one configured, credential-
 * backed link to a downstream service; the underlying object is
 * `ConnectorInstanceOut` (see services/control-plane-api/schemas.py
 * and web-console/src/lib/api/schemas.ts::ConnectorInstanceSchema).
 *
 * Layout follows /connectors, /sinks, and /pipelines — hero, filter rail, card
 * grid — so the Build surface reads as one thing rather than four. The rail
 * groups by *package*, because "show me my S3 connections" is the question
 * operators actually arrive with; state is the one cross-cutting group at the
 * bottom, since a paused connection is what you go looking for when a pipeline
 * stops moving.
 *
 * Data comes from:
 *   - GET /v1/connectors      via useConnectorInstances()
 *   - GET /v1/packages        via useConnectorPackages() — used only
 *                             as a label cache so we can render the
 *                             vendor / display_name of the underlying
 *                             package without an N+1 call.
 *
 * What we do NOT render yet, because the real API doesn't expose it
 * on the list endpoint:
 *   - authType / credential kind      (per-instance, lives on the
 *                                      detail view — §2.5)
 *   - "tools" count / capability count(per-version manifest, lands
 *                                      with §2.5 spec browser)
 *   - "last used"                     (needs a runs join — §3.1)
 *
 * Card menu actions are intentionally inert (`disabled`) until their owning
 * slices land: rotate/test/audit belong to §2.5 and §7.x. Keeping the menu
 * visible preserves the shape from the Lovable mock so the design review
 * remains meaningful.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  Check,
  Copy,
  Key,
  MoreHorizontal,
  Plus,
  Search,
} from "lucide-react";
import { useMemo, useState } from "react";

import { ProviderIcon } from "@/components/provider-icon";
import { StatusBadge } from "@/components/status-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { useConnectorInstances, useConnectorPackages } from "@/lib/api/hooks";
import type { ConnectorInstance, ConnectorPackage } from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/connections")({
  head: () => ({
    meta: [
      { title: "Connections · plumbr" },
      {
        name: "description",
        content: "Every credential-backed connection to a downstream service.",
      },
    ],
  }),
  component: ConnectionsPage,
});

// ---------------------------------------------------------------------------
// Small helpers.
// ---------------------------------------------------------------------------

/** The pseudo-group at the bottom of the rail. Not a package name. */
const INACTIVE = "\u0000inactive";

/**
 * Compact identity for the package line on a card. We prefer the package
 * cache (from /v1/packages) for the vendor + display_name; if the cache
 * hasn't loaded yet we fall back to the dotted package_name so nothing
 * renders blank.
 */
function packageLabel(
  instance: ConnectorInstance,
  byName: Map<string, ConnectorPackage>,
): { primary: string; secondary: string } {
  const pkg = byName.get(instance.package_name);
  if (pkg) {
    return {
      primary: pkg.display_name,
      secondary: pkg.vendor,
    };
  }
  return {
    primary: instance.package_name,
    secondary: "",
  };
}

/**
 * Renders a Connection Handle (`cxn_…`, our "PCID") as a truncated
 * monospace chip with a copy-to-clipboard button. The handle is what an
 * agent passes to an MCP tool to select *which* connection/account a
 * capability runs against (docs/connectors/connector_discovery.md §2).
 */
function HandleChip({ handle }: { handle: string | null | undefined }) {
  const [copied, setCopied] = useState(false);
  if (!handle) {
    return null;
  }
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(handle);
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch {
      // Clipboard API can be unavailable (insecure origin); ignore —
      // the handle is still visible for manual selection.
    }
  };
  return (
    <button
      type="button"
      onClick={copy}
      title={`Copy ${handle}`}
      className="relative z-10 inline-flex max-w-full items-center gap-1.5 rounded-md bg-muted px-2 py-0.5 font-mono text-[11px] hover:bg-muted/70 focus:outline-none focus-visible:ring-2 focus-visible:ring-brand/60"
    >
      <span className="truncate">{handle}</span>
      {copied ? (
        <Check className="h-3 w-3 shrink-0 text-emerald-500" />
      ) : (
        <Copy className="h-3 w-3 shrink-0 text-muted-foreground" />
      )}
    </button>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function ConnectionsPage() {
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState<string>("all");

  const instancesQuery = useConnectorInstances();
  const packagesQuery = useConnectorPackages();

  // Index packages by their (dotted) name so the card renderer is O(1).
  const packagesByName = useMemo(() => {
    const map = new Map<string, ConnectorPackage>();
    for (const p of packagesQuery.data ?? []) {
      map.set(p.name, p);
    }
    return map;
  }, [packagesQuery.data]);

  const all = useMemo(() => instancesQuery.data ?? [], [instancesQuery.data]);

  // Rail entries are derived from the data, not hardcoded: a tenant that has
  // no ServiceNow connection should not be offered a ServiceNow filter.
  const rail = useMemo(() => {
    const counts = new Map<string, number>();
    for (const c of all) {
      counts.set(c.package_name, (counts.get(c.package_name) ?? 0) + 1);
    }
    const packages = [...counts.entries()]
      .map(([name, count]) => ({
        id: name,
        label: packagesByName.get(name)?.display_name ?? name,
        count,
      }))
      .sort((a, b) => a.label.localeCompare(b.label));
    return [
      { id: "all", label: "All", count: all.length },
      ...packages,
      {
        id: INACTIVE,
        label: "Paused or disabled",
        count: all.filter((c) => c.state !== "active").length,
      },
    ];
  }, [all, packagesByName]);

  // Client-side filter over the visible fields. The list endpoint supports
  // `package_name` / `state` server-side, but not a free-text query — and
  // typical tenants have O(dozens) of instances, so a client-side substring
  // filter is the right knob for now. A non-empty query searches everything
  // and ignores the rail, matching /connectors and /sinks.
  const rows = useMemo<ConnectorInstance[]>(() => {
    const needle = query.trim().toLowerCase();
    return all.filter((c) => {
      if (needle) {
        const pkg = packagesByName.get(c.package_name);
        return (
          c.display_name.toLowerCase().includes(needle) ||
          c.name.toLowerCase().includes(needle) ||
          c.package_name.toLowerCase().includes(needle) ||
          (c.handle?.toLowerCase().includes(needle) ?? false) ||
          (pkg?.vendor.toLowerCase().includes(needle) ?? false) ||
          (pkg?.display_name.toLowerCase().includes(needle) ?? false)
        );
      }
      if (group === "all") return true;
      if (group === INACTIVE) return c.state !== "active";
      return c.package_name === group;
    });
  }, [all, packagesByName, query, group]);

  return (
    <div className="mx-auto max-w-7xl space-y-10 p-6 lg:p-8">
      {/* Hero */}
      <section className="space-y-5">
        <div className="max-w-2xl space-y-3">
          <h1 className="font-display text-4xl font-semibold leading-tight md:text-5xl">
            One authenticated link per service
          </h1>
          <p className="text-lg text-muted-foreground">
            A connection pairs a connector package with credentials for one
            account, bucket, or instance. Secrets live in Vault — the console
            only ever holds a{" "}
            <code className="font-mono text-base">vault://</code> reference —
            and capabilities are inherited from the package.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            asChild
            className="bg-brand-gradient text-brand-foreground shadow-[var(--shadow-glow)] hover:opacity-90"
          >
            <Link to="/connections/new">
              New connection
              <ArrowRight className="ml-1 h-4 w-4" />
            </Link>
          </Button>
          <Button asChild variant="outline">
            <Link to="/connectors">
              <BookOpen className="mr-1.5 h-4 w-4" /> Browse connectors
            </Link>
          </Button>
        </div>
        <p className="text-sm text-muted-foreground">
          The <span className="font-mono">cxn_…</span> handle is what an agent
          passes to an MCP tool to pick which account a capability runs against.
          Click one to copy it.
        </p>
      </section>

      {instancesQuery.isError && (
        <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
          <div>
            <div className="font-medium text-destructive">
              Couldn’t load connections
            </div>
            <div className="text-muted-foreground">
              {instancesQuery.error?.message ?? "Unknown error."}
            </div>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[220px_1fr]">
        {/* Left rail: search + packages */}
        <aside className="space-y-4">
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search…"
              className="pl-9"
            />
          </div>
          <nav className="space-y-0.5">
            {rail.map((item) => (
              <RailItem
                key={item.id}
                label={item.label}
                count={item.count}
                active={group === item.id && !query}
                onClick={() => {
                  setGroup(item.id);
                  setQuery("");
                }}
              />
            ))}
          </nav>
        </aside>

        {/* Grid of connection cards */}
        <div>
          {instancesQuery.isPending ? (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton key={i} className="h-[164px] rounded-xl" />
              ))}
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
              <NewConnectionTile />
              {rows.map((c) => (
                <ConnectionTile
                  key={c.id}
                  connection={c}
                  label={packageLabel(c, packagesByName)}
                />
              ))}
            </div>
          )}

          {!instancesQuery.isPending && rows.length === 0 && (
            <div className="mt-3 rounded-lg border border-dashed border-border/60 py-12 text-center text-sm text-muted-foreground">
              {all.length === 0
                ? "No connections yet. Create one to give a connector credentials for an account."
                : "No connections match that search."}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function RailItem({
  label,
  count,
  active,
  onClick,
}: {
  label: string;
  count: number;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "flex w-full items-center justify-between rounded-md px-3 py-1.5 text-left text-sm transition-colors",
        active
          ? "bg-brand-soft/50 font-medium text-brand"
          : "text-muted-foreground hover:bg-muted/50 hover:text-foreground",
      )}
    >
      <span className="truncate">{label}</span>
      <span className="ml-2 shrink-0 text-xs tabular-nums opacity-70">
        {count}
      </span>
    </button>
  );
}

function NewConnectionTile() {
  return (
    <Link to="/connections/new" className="group">
      <Card className="flex h-full min-h-[164px] items-center justify-center border-dashed border-brand/40 bg-transparent transition hover:border-brand hover:bg-brand-soft/20">
        <CardContent className="flex flex-col items-center justify-center gap-2 p-4 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-brand/40 text-brand transition group-hover:bg-brand-soft/40">
            <Plus className="h-5 w-5" />
          </div>
          <div className="text-sm font-medium">New connection</div>
        </CardContent>
      </Card>
    </Link>
  );
}

/**
 * One connection as a card.
 *
 * The whole card navigates, but it also hosts two controls of its own (copy
 * the handle, the actions menu). Nesting a `<button>` inside an `<a>` is
 * invalid HTML and traps the click, so instead of wrapping the card in a Link
 * the link is a transparent overlay pinned to the card's bounds, and the real
 * controls sit above it on `z-10`.
 */
function ConnectionTile({
  connection,
  label,
}: {
  connection: ConnectorInstance;
  label: { primary: string; secondary: string };
}) {
  const inactive = connection.state !== "active";

  return (
    <Card
      className={cn(
        "group relative h-full min-h-[164px] border-border/60 transition hover:border-brand/40 hover:shadow-[var(--shadow-glow)]",
        inactive && "opacity-70",
      )}
    >
      <Link
        to="/connections/$id"
        params={{ id: connection.id }}
        aria-label={`Open ${connection.display_name}`}
        className="absolute inset-0 rounded-xl focus:outline-none focus-visible:ring-2 focus-visible:ring-brand/60"
      />

      <CardContent className="flex h-full flex-col gap-3 p-4">
        <div className="flex items-start gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-border/60 bg-brand-soft/30 text-brand">
            <ProviderIcon
              provider={label.secondary || connection.package_name}
              className="h-[18px] w-[18px]"
            />
          </div>
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm font-medium leading-tight">
              {connection.display_name}
            </div>
            <div className="truncate font-mono text-[11px] text-muted-foreground">
              {connection.name}
            </div>
          </div>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                aria-label="Connection actions"
                className="relative z-10 -mr-1 -mt-1 h-7 w-7 shrink-0 opacity-0 transition-opacity focus-visible:opacity-100 group-hover:opacity-100"
              >
                <MoreHorizontal className="h-4 w-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem disabled>Test connection</DropdownMenuItem>
              <DropdownMenuItem disabled>Rotate credentials</DropdownMenuItem>
              <DropdownMenuItem disabled>View audit log</DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem disabled className="text-destructive">
                Disconnect
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="outline" className="text-[10px]">
            {label.primary}
          </Badge>
          <Badge variant="outline" className="gap-1 font-mono text-[10px]">
            <Key className="h-3 w-3" />
            {connection.package_version}
          </Badge>
          <StatusBadge status={connection.state} />
        </div>

        <div className="mt-auto space-y-2">
          <div className="flex min-w-0">
            <HandleChip handle={connection.handle} />
          </div>
          <div className="text-[11px] text-muted-foreground">
            Updated {formatRelative(connection.updated_at)}
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
