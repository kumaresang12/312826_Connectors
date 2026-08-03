/**
 * Route: /waves — page 8.1 of the console (Batch C4).
 *
 * Wiring plan reference: docs/web-console/UI.md row 8.1 and Batch C4 plan
 * block ("C4.5 — 8.1 / 8.2 / 8.3 waves + graduation"). The
 * detail route (`/waves/$id`) and shared graduation dialogs
 * ship in the same commit.
 *
 * Server endpoints:
 *   - GET /v1/waves          → useWaves (aggregate list;
 *                              filters by package/capability)
 *
 * The wave list is intentionally read-only. Every action —
 * apply/reject/rollback — lives on the detail page so an
 * operator sees the full context (state, reasons, ring fan-out)
 * before firing a mutation.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import { Layers3, RefreshCw, Search } from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useWaves } from "@/lib/api/hooks";
import type { WaveSummary } from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/waves")({
  head: () => ({
    meta: [
      { title: "Waves · plumbr" },
      {
        name: "description",
        content:
          "Every graduation record with its ring fan-out — approve, reject, or roll back from the detail view.",
      },
    ],
  }),
  component: WavesPage,
});

function stateTone(v: string): string {
  switch (v.toUpperCase()) {
    case "APPROVED":
      return "border-success/40 bg-success/10 text-success";
    case "PROPOSED":
      return "border-brand/40 bg-brand-soft text-brand";
    case "REJECTED":
      return "border-destructive/40 bg-destructive/10 text-destructive";
    case "ROLLED_BACK":
      return "border-warning/40 bg-warning/10 text-warning";
    default:
      return "border-border bg-muted text-muted-foreground";
  }
}

function WavesPage() {
  const wavesQ = useWaves();
  const [q, setQ] = useState("");
  const [stateFilter, setStateFilter] = useState<string>("all");

  const rows = useMemo(() => {
    const all = wavesQ.data ?? [];
    const needle = q.trim().toLowerCase();
    return all.filter((w) => {
      if (stateFilter !== "all" && w.state !== stateFilter) return false;
      if (!needle) return true;
      return (
        w.package.toLowerCase().includes(needle) ||
        w.capability.toLowerCase().includes(needle) ||
        w.version.toLowerCase().includes(needle) ||
        w.target_wave.toLowerCase().includes(needle)
      );
    });
  }, [wavesQ.data, q, stateFilter]);

  const states = useMemo(() => {
    const acc = new Set<string>();
    for (const w of wavesQ.data ?? []) acc.add(w.state);
    return Array.from(acc).sort();
  }, [wavesQ.data]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Governance"
        title="Waves"
        description={
          <span className="inline-flex items-center gap-1.5">
            <Layers3 className="h-3.5 w-3.5 text-brand" />
            Every graduation record with its current state and the
            number of tenants pinned to its target wave. Click a row to
            open the detail view where you can approve, reject, or
            roll back.
          </span>
        }
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => wavesQ.refetch()}
            disabled={wavesQ.isFetching}
          >
            <RefreshCw
              className={
                wavesQ.isFetching
                  ? "mr-2 h-4 w-4 animate-spin"
                  : "mr-2 h-4 w-4"
              }
            />
            Refresh
          </Button>
        }
      />

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            placeholder="Search by package, capability, version, or wave"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            className="pl-9"
          />
        </div>
        <div className="flex items-center gap-1">
          <StateChip
            label="All"
            active={stateFilter === "all"}
            onClick={() => setStateFilter("all")}
          />
          {states.map((s) => (
            <StateChip
              key={s}
              label={s}
              active={stateFilter === s}
              onClick={() => setStateFilter(s)}
            />
          ))}
        </div>
        <div className="text-xs text-muted-foreground">
          {rows.length} of {wavesQ.data?.length ?? 0}
        </div>
      </div>

      {wavesQ.isError && (
        <Alert variant="destructive">
          <AlertTitle>Failed to load waves</AlertTitle>
          <AlertDescription>
            {wavesQ.error?.message ?? "Unknown error."}
          </AlertDescription>
        </Alert>
      )}

      <Card className="overflow-hidden">
        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">Package</th>
              <th className="px-4 py-2 text-left font-medium">Capability</th>
              <th className="px-4 py-2 text-left font-medium">Version</th>
              <th className="px-4 py-2 text-left font-medium">Wave</th>
              <th className="px-4 py-2 text-left font-medium">State</th>
              <th className="px-4 py-2 text-left font-medium">Tenants</th>
              <th className="px-4 py-2 text-left font-medium">Proposed</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((w) => (
              <WaveRow key={w.id} w={w} />
            ))}
          </tbody>
        </table>
        {wavesQ.isLoading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            Loading waves&hellip;
          </div>
        ) : rows.length === 0 ? (
          <div className="space-y-2 py-12 text-center text-sm text-muted-foreground">
            <Layers3 className="mx-auto h-6 w-6 text-muted-foreground/70" />
            <div>
              {q.trim() || stateFilter !== "all"
                ? "No matches."
                : "No graduation records yet."}
            </div>
          </div>
        ) : null}
      </Card>
    </div>
  );
}

function StateChip({
  label,
  active,
  onClick,
}: {
  label: string;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={
        "rounded-full border px-2.5 py-1 text-xs transition-colors " +
        (active
          ? "border-brand bg-brand-soft text-brand"
          : "border-border bg-background text-muted-foreground hover:text-foreground")
      }
    >
      {label}
    </button>
  );
}

function WaveRow({ w }: { w: WaveSummary }) {
  return (
    <tr className="hover:bg-muted/30">
      <td className="px-4 py-3">
        <Link
          to="/waves/$id"
          params={{ id: w.id }}
          className="font-medium text-brand hover:underline"
        >
          {w.package}
        </Link>
      </td>
      <td className="px-4 py-3 font-mono text-xs">{w.capability}</td>
      <td className="px-4 py-3 font-mono text-xs text-muted-foreground">
        {w.version}
      </td>
      <td className="px-4 py-3">
        <Badge variant="outline" className="font-mono">
          {w.target_wave}
        </Badge>
      </td>
      <td className="px-4 py-3">
        <Badge variant="outline" className={stateTone(w.state)}>
          {w.state}
        </Badge>
      </td>
      <td className="px-4 py-3 text-muted-foreground">{w.tenant_count}</td>
      <td className="px-4 py-3 text-muted-foreground">
        {formatRelative(w.proposed_at)}
      </td>
    </tr>
  );
}
