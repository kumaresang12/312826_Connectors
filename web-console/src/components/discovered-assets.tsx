/**
 * Shared discovered-catalog renderer.
 *
 * Extracted from `routes/connections_.new.tsx` (originally Batch C1,
 * A.2) as part of Batch C2.7 so both surfaces can render the same
 * shape:
 *
 *   - The create-connection wizard's step 4 "Discover catalog" row
 *     (`routes/connections_.new.tsx`).
 *   - The discover drawer on the instance detail page 2.5
 *     (`routes/connections_.$id.tsx`, Sheet from the header).
 *
 * `discover()` returns a connector-specific `dict[str, Any]`. In
 * practice every plugin we ship today uses one of a small set of top-
 * level array keys — `objects`, `streams`, `tables`, `topics`,
 * `endpoints`, `assets`, or `resources` — where each element has a
 * `name` and optional `capabilities` / `id_field` / `cursor_field`.
 *
 * This component walks those known keys and renders a readable card
 * list per group. Any keys it doesn't recognise fall back to a raw
 * JSON pre so we never hide information from the operator.
 *
 * Behaviour is intentionally identical to the original in
 * `connections_.new.tsx`; the two callers each pass the same
 * `data: Record<string, unknown>` shape.
 */

import { Boxes, Database, Globe, ListTree } from "lucide-react";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";

/** Top-level keys we know how to pretty-render, in preferred order. */
const KNOWN_ASSET_KEYS = [
  "objects",
  "streams",
  "tables",
  "topics",
  "endpoints",
  "assets",
  "resources",
] as const;

type AssetGroupKey = (typeof KNOWN_ASSET_KEYS)[number];

/** Human labels for each known group. */
const ASSET_GROUP_LABEL: Record<AssetGroupKey, string> = {
  objects: "Objects",
  streams: "Streams",
  tables: "Tables",
  topics: "Topics",
  endpoints: "Endpoints",
  assets: "Assets",
  resources: "Resources",
};

/** Icon per group so operators can eyeball the shape at a glance. */
function AssetGroupIcon({ group }: { group: AssetGroupKey }) {
  if (group === "tables" || group === "objects" || group === "streams") {
    return <Database className="h-3.5 w-3.5" />;
  }
  if (group === "endpoints" || group === "topics") {
    return <Globe className="h-3.5 w-3.5" />;
  }
  return <Boxes className="h-3.5 w-3.5" />;
}

/**
 * An individual discovered asset in a form loose enough to survive
 * shape drift across connectors. `name` is the only hard requirement.
 */
interface DiscoveredAsset {
  name: string;
  capabilities?: string[];
  id_field?: string;
  cursor_field?: string;
  [k: string]: unknown;
}

/** Narrow an unknown array element to a DiscoveredAsset if possible. */
function coerceAsset(v: unknown): DiscoveredAsset | null {
  if (v === null || typeof v !== "object") return null;
  const obj = v as Record<string, unknown>;
  const name = obj["name"];
  if (typeof name !== "string" || name.length === 0) return null;
  const capabilities = Array.isArray(obj["capabilities"])
    ? (obj["capabilities"].filter((c) => typeof c === "string") as string[])
    : undefined;
  return {
    name,
    capabilities,
    id_field:
      typeof obj["id_field"] === "string" ? (obj["id_field"] as string) : undefined,
    cursor_field:
      typeof obj["cursor_field"] === "string"
        ? (obj["cursor_field"] as string)
        : undefined,
    ...obj,
  };
}

export function DiscoveredAssets({ data }: { data: Record<string, unknown> }) {
  // Bucket into known groups + a bag of unrecognised leftovers.
  const groups: Array<{ key: AssetGroupKey; assets: DiscoveredAsset[] }> = [];
  const leftovers: Record<string, unknown> = {};

  for (const [rawKey, rawValue] of Object.entries(data)) {
    const known = (KNOWN_ASSET_KEYS as readonly string[]).includes(rawKey);
    if (known && Array.isArray(rawValue)) {
      const assets = rawValue
        .map(coerceAsset)
        .filter((a): a is DiscoveredAsset => a !== null);
      if (assets.length > 0) {
        groups.push({ key: rawKey as AssetGroupKey, assets });
        continue;
      }
    }
    leftovers[rawKey] = rawValue;
  }

  const totalAssets = groups.reduce((sum, g) => sum + g.assets.length, 0);

  // Nothing we recognise — fall back to raw JSON so operators still
  // see what the runtime returned.
  if (groups.length === 0) {
    return (
      <pre className="max-h-40 overflow-auto rounded bg-muted/40 p-2 font-mono text-[11px]">
        {JSON.stringify(data, null, 2)}
      </pre>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        <ListTree className="h-3.5 w-3.5" />
        Discovered {totalAssets} asset{totalAssets === 1 ? "" : "s"} across{" "}
        {groups.length} group{groups.length === 1 ? "" : "s"}.
      </div>

      {groups.map(({ key, assets }) => (
        <div key={key} className="space-y-2">
          <div className="flex items-center gap-2 text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
            <AssetGroupIcon group={key} />
            {ASSET_GROUP_LABEL[key]}
            <span className="text-muted-foreground/70">({assets.length})</span>
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            {assets.map((a) => (
              <AssetCard key={`${key}:${a.name}`} asset={a} />
            ))}
          </div>
        </div>
      ))}

      {Object.keys(leftovers).length > 0 && (
        <details className="rounded-lg border border-border/60 bg-muted/20 p-2 text-[11px]">
          <summary className="cursor-pointer select-none text-muted-foreground">
            Other fields ({Object.keys(leftovers).length})
          </summary>
          <pre className="mt-2 max-h-40 overflow-auto rounded bg-background p-2 font-mono">
            {JSON.stringify(leftovers, null, 2)}
          </pre>
        </details>
      )}
    </div>
  );
}

function AssetCard({ asset }: { asset: DiscoveredAsset }): ReactNode {
  return (
    <div className="rounded-md border border-border/60 bg-muted/20 p-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="font-mono text-xs font-medium">{asset.name}</div>
        {asset.capabilities && asset.capabilities.length > 0 && (
          <div className="flex flex-wrap justify-end gap-1">
            {asset.capabilities.map((c) => (
              <Badge key={c} variant="secondary" className="text-[10px]">
                {c}
              </Badge>
            ))}
          </div>
        )}
      </div>
      {(asset.id_field || asset.cursor_field) && (
        <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] text-muted-foreground">
          {asset.id_field && (
            <span>
              id <code className="rounded bg-background px-1 font-mono">{asset.id_field}</code>
            </span>
          )}
          {asset.cursor_field && (
            <span>
              cursor{" "}
              <code className="rounded bg-background px-1 font-mono">
                {asset.cursor_field}
              </code>
            </span>
          )}
        </div>
      )}
    </div>
  );
}
