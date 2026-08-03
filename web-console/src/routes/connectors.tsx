/**
 * Route: /connectors — page 2.1 (MVP) of the console.
 *
 * Wiring plan reference: docs/web-console/web-console-api-plan.md §11.L2, row 2.1.
 * Data comes from:
 *   - GET /v1/packages           via useConnectorPackages()
 *   - GET /v1/connectors         via useConnectorInstances() (for the
 *                                  per-package "N installed" badge)
 *
 * What we intentionally do *not* render (yet), because the real API's
 * list endpoint doesn't expose it — these belong on the type-detail
 * page (slice 2.2) which fans out to /v1/packages/{name}/versions:
 *   - lifecycle pill (draft|published|deprecated) — per-version, not per-package
 *   - capability chips — per-version
 *   - long-form description — not modelled server-side yet
 *
 * The catalog *is* grouped into category sections, but the category is
 * derived client-side (see `lib/connector-catalog`) because
 * `ConnectorPackage` carries no `category` field yet. When the server
 * grows one we swap `categoryFor` to read it and keep the rest. That module
 * is shared with step 1 of the create-connection wizard, which renders the
 * same catalog and must not disagree with this page about it.
 *
 * When those land on the server we'll grow them here without breaking
 * the current shape.
 *
 * ## Templates tab (page 11.5, Batch C5 slice C5.3)
 *
 * docs/web-console/UI.md row 11.5 says "tab on 2.1", so the starter-template
 * catalogue lives here rather than under `/admin/*`. Reads
 * `GET /v1/templates` through `useTemplates()`. Read-only: each row
 * shows the template name, description, and its variables (from
 * `cf_cli.templates.iter_templates()` — same source the CLI's
 * `cf new --list-templates` consults). A "Copy cf new command"
 * button emits the exact CLI invocation with variable defaults
 * pre-filled, so an operator can jump from the console to a local
 * scaffold in one paste.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  Search,
  AlertTriangle,
  Copy,
  FileCode,
  Plus,
  ArrowRight,
  BookOpen,
} from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { PackageIcon } from "@/components/package-icon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import {
  useConnectorInstances,
  useConnectorPackages,
  useTemplates,
} from "@/lib/api/hooks";
import type { ConnectorPackage, Template } from "@/lib/api/schemas";
import { CATEGORY_ORDER, categoryFor } from "@/lib/connector-catalog";

export const Route = createFileRoute("/connectors")({
  head: () => ({
    meta: [
      { title: "Connectors · plumbr" },
      {
        name: "description",
        content:
          "Every published connector package, browse-able before you install.",
      },
    ],
  }),
  component: ConnectorsCatalog,
});

function ConnectorsCatalog() {
  const [q, setQ] = useState("");
  const [cat, setCat] = useState<string>("all");

  const packages = useConnectorPackages();
  // Instances feed the per-package "installed" dot. We keep the query's
  // default shape (ConnectorInstance[]) so other routes hit the same cache
  // entry, and derive the counts locally.
  const instances = useConnectorInstances();
  const installedByPackage = useMemo(() => {
    const counts = new Map<string, number>();
    for (const r of instances.data ?? []) {
      counts.set(r.package_name, (counts.get(r.package_name) ?? 0) + 1);
    }
    return counts;
  }, [instances.data]);

  // Per-category counts for the left rail (only categories with ≥1 package
  // are shown; "Other" folds in anything unmapped).
  const categories = useMemo(() => {
    const counts = new Map<string, number>();
    for (const p of packages.data ?? []) {
      const c = categoryFor(p.name);
      counts.set(c, (counts.get(c) ?? 0) + 1);
    }
    return CATEGORY_ORDER.filter((c) => counts.has(c)).map((c) => ({
      key: c,
      count: counts.get(c) as number,
    }));
  }, [packages.data]);

  // A non-empty query searches the whole catalogue (Pinkfish-style); with no
  // query we filter by the selected category rail.
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (packages.data ?? []).filter((p) => {
      if (needle) {
        return (
          p.display_name.toLowerCase().includes(needle) ||
          p.name.toLowerCase().includes(needle) ||
          p.vendor.toLowerCase().includes(needle) ||
          categoryFor(p.name).toLowerCase().includes(needle)
        );
      }
      return cat === "all" || categoryFor(p.name) === cat;
    });
  }, [packages.data, q, cat]);

  const total = packages.data?.length ?? 0;

  return (
    <div className="mx-auto max-w-7xl space-y-10 p-6 lg:p-8">
      {/* Hero */}
      <section className="space-y-5">
        <div className="max-w-2xl space-y-3">
          <h1 className="font-display text-4xl font-semibold leading-tight md:text-5xl">
            Connect with hundreds of applications
          </h1>
          <p className="text-lg text-muted-foreground">
            Hundreds of connectors, thousands of MCP tools, and secure custom
            tools in minutes.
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
            <Link to="/docs">
              <BookOpen className="mr-1.5 h-4 w-4" /> API explorer
            </Link>
          </Button>
        </div>
        <p className="text-sm text-muted-foreground">
          Check the{" "}
          <Link to="/docs" className="text-brand underline underline-offset-2">
            docs
          </Link>{" "}
          for the latest list. New connectors roll in regularly.
        </p>
      </section>

      {packages.isError && (
        <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
          <div>
            <div className="font-medium text-destructive">
              Couldn’t load the connector catalog
            </div>
            <div className="text-muted-foreground">{packages.error.message}</div>
          </div>
        </div>
      )}

      <Tabs defaultValue="apps" className="space-y-6">
        <TabsList>
          <TabsTrigger value="apps">Applications</TabsTrigger>
          <TabsTrigger value="templates">Templates</TabsTrigger>
        </TabsList>

        <TabsContent value="apps">
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-[220px_1fr]">
            {/* Left rail: search + categories */}
            <aside className="space-y-4">
              <div className="relative">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                <Input
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                  placeholder="Search…"
                  className="pl-9"
                />
              </div>
              <nav className="space-y-0.5">
                <RailItem
                  label="All"
                  count={total}
                  active={cat === "all" && !q}
                  onClick={() => {
                    setCat("all");
                    setQ("");
                  }}
                />
                {categories.map((c) => (
                  <RailItem
                    key={c.key}
                    label={c.key}
                    count={c.count}
                    active={cat === c.key && !q}
                    onClick={() => {
                      setCat(c.key);
                      setQ("");
                    }}
                  />
                ))}
              </nav>
            </aside>

            {/* Grid of application tiles */}
            <div>
              {packages.isPending ? (
                <TileSkeleton />
              ) : (
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
                  <CustomTile />
                  {rows.map((p) => (
                    <ConnectorTile
                      key={p.name}
                      pkg={p}
                      installed={installedByPackage.get(p.name) ?? 0}
                    />
                  ))}
                </div>
              )}

              {!packages.isPending && rows.length === 0 && (
                <div className="mt-3 rounded-lg border border-dashed border-border/60 py-12 text-center text-sm text-muted-foreground">
                  {total === 0
                    ? "No connector packages have been published yet."
                    : "No connectors match that search."}
                </div>
              )}
            </div>
          </div>
        </TabsContent>

        <TabsContent value="templates">
          <TemplatesTab />
        </TabsContent>
      </Tabs>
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

function CustomTile() {
  return (
    <Link to="/connections/new" className="group">
      <Card className="flex h-full min-h-[128px] items-center justify-center border-dashed border-brand/40 bg-transparent transition hover:border-brand hover:bg-brand-soft/20">
        <CardContent className="flex flex-col items-center justify-center gap-2 p-4 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-brand/40 text-brand transition group-hover:bg-brand-soft/40">
            <Plus className="h-5 w-5" />
          </div>
          <div className="text-sm font-medium">Custom…</div>
        </CardContent>
      </Card>
    </Link>
  );
}

function ConnectorTile({
  pkg,
  installed,
}: {
  pkg: ConnectorPackage;
  installed: number;
}) {
  return (
    <Link
      to="/connectors/$slug"
      // The type-detail route looks the package up by name against
      // /v1/packages/{name}/versions; the param is still called `slug`.
      params={{ slug: pkg.name }}
      className="group"
    >
      <Card className="relative flex h-full min-h-[128px] items-center justify-center border-border/60 transition hover:border-brand/40 hover:shadow-[var(--shadow-glow)]">
        {installed > 0 && (
          <span
            className="absolute right-2.5 top-2.5 h-2 w-2 rounded-full bg-success"
            title={`${installed} connection${installed > 1 ? "s" : ""}`}
          />
        )}
        <CardContent className="flex flex-col items-center justify-center gap-3 p-4 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-border/60 bg-brand-soft/30 text-brand">
            <PackageIcon
              packageName={pkg.name}
              vendor={pkg.vendor}
              className="h-6 w-6"
            />
          </div>
          <div className="line-clamp-2 text-sm font-medium leading-tight">
            {pkg.display_name}
          </div>
        </CardContent>
      </Card>
    </Link>
  );
}

function TileSkeleton() {
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
      {Array.from({ length: 12 }).map((_, i) => (
        <Card key={i} className="min-h-[128px] border-border/60">
          <CardContent className="flex h-full flex-col items-center justify-center gap-3 p-4">
            <div className="h-11 w-11 animate-pulse rounded-xl bg-muted/60" />
            <div className="h-3 w-20 animate-pulse rounded bg-muted/50" />
          </CardContent>
        </Card>
      ))}
    </div>
  );
}

function TemplatesTab() {
  const templates = useTemplates();

  if (templates.isPending) {
    return (
      <div className="grid gap-4 md:grid-cols-2">
        {Array.from({ length: 4 }).map((_, i) => (
          <Card key={i} className="border-border/60">
            <CardContent className="p-5 space-y-3">
              <div className="h-4 w-40 animate-pulse rounded bg-muted/60" />
              <div className="h-3 w-full animate-pulse rounded bg-muted/40" />
              <div className="h-3 w-3/4 animate-pulse rounded bg-muted/40" />
            </CardContent>
          </Card>
        ))}
      </div>
    );
  }

  if (templates.isError) {
    return (
      <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
        <div>
          <div className="font-medium text-destructive">
            Couldn’t load templates
          </div>
          <div className="text-muted-foreground">
            {templates.error.message}
          </div>
        </div>
      </div>
    );
  }

  const rows = templates.data ?? [];

  if (rows.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-border/60 py-12 text-center text-sm text-muted-foreground">
        No starter templates are registered.
      </div>
    );
  }

  return (
    <div className="grid gap-4 md:grid-cols-2">
      {rows.map((tpl) => (
        <TemplateCard key={tpl.name} tpl={tpl} />
      ))}
    </div>
  );
}

function TemplateCard({ tpl }: { tpl: Template }) {
  const command = useMemo(() => {
    // Emit the same invocation `cf new --list-templates` documents:
    //   cf new <template> --var key=default --var key2=default2
    // If a variable has no default, leave it as `key=` so the user
    // sees exactly which slots they must fill in before running.
    const parts = ["cf new", tpl.name];
    for (const v of tpl.variables) {
      const value = v.default ?? "";
      parts.push(`--var ${v.name}=${value}`);
    }
    return parts.join(" ");
  }, [tpl]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command);
      toast.success("Copied cf new command");
    } catch {
      toast.error("Couldn’t copy to clipboard");
    }
  };

  return (
    <Card className="border-border/60">
      <CardContent className="p-5 space-y-4">
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-start gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-md border border-border/60 bg-brand-soft/40 text-brand">
              <FileCode className="h-5 w-5" />
            </div>
            <div>
              <div className="font-medium">{tpl.name}</div>
              {tpl.description && (
                <div className="text-xs text-muted-foreground">
                  {tpl.description}
                </div>
              )}
            </div>
          </div>
        </div>

        {tpl.variables.length > 0 && (
          <div className="space-y-2">
            <div className="text-[11px] uppercase tracking-wide text-muted-foreground">
              Variables
            </div>
            <div className="flex flex-wrap gap-1.5">
              {tpl.variables.map((v) => (
                <Badge
                  key={v.name}
                  variant="outline"
                  className="font-mono text-[11px]"
                >
                  {v.name}
                  {v.default !== undefined && v.default !== null && (
                    <span className="ml-1 text-muted-foreground">
                      ={v.default}
                    </span>
                  )}
                </Badge>
              ))}
            </div>
          </div>
        )}

        <div className="border-t border-border/60 pt-3">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={copy}
            className="w-full"
          >
            <Copy className="mr-1.5 h-3.5 w-3.5" /> Copy cf new command
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}