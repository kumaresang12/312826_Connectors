/**
 * Batch C6.3 — Global command palette (row 1.4 of `docs/web-console/UI.md`).
 *
 * A Cmd/Ctrl-K dialog that fans a substring query out to
 * `GET /v1/search` and lets the user jump to any tenant, connector
 * package, connector instance, or secret ref in one keystroke.
 *
 * Responsibilities kept OUT of this file:
 *   - Registering the global keybind. That happens in `__root.tsx`
 *     so exactly one listener exists regardless of which route is
 *     currently mounted.
 *   - Owning the open/closed state. The caller passes `open` and
 *     `onOpenChange` so the same palette can be driven from the
 *     keybind, the topbar search-affordance, and a future
 *     "?" cheat-sheet without duplicating state.
 *
 * Responsibilities kept IN this file:
 *   - Debouncing the query so a full-typed word doesn't burn N HTTP
 *     hits.
 *   - Rendering the three states (empty / loading / results) that
 *     the `cmdk`-based shadcn primitive can't infer from a hook
 *     alone.
 *   - Mapping `SearchHit.kind` → user-facing group label + icon so
 *     the same hit shape can grow new kinds server-side without
 *     touching the palette.
 */

import { useEffect, useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import {
  Boxes,
  Building2,
  KeyRound,
  Package,
  ExternalLink,
} from "lucide-react";

import {
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandSeparator,
} from "@/components/ui/command";
import { useSearch } from "@/lib/api/hooks";
import type { SearchHit } from "@/lib/api/schemas";

// ---------------------------------------------------------------------------
// Presentation config
// ---------------------------------------------------------------------------

/**
 * Kind-to-metadata table. Adding a server-side kind means adding a
 * row here; a missing kind still renders (fallthrough below) so a
 * new server release never crashes the palette.
 */
const KIND_META: Record<
  string,
  { label: string; icon: React.ComponentType<{ className?: string }> }
> = {
  tenant: { label: "Tenants", icon: Building2 },
  package: { label: "Connector types", icon: Package },
  connector: { label: "Connector instances", icon: Boxes },
  secret_ref: { label: "Secret refs", icon: KeyRound },
};

const KIND_ORDER = ["tenant", "package", "connector", "secret_ref"] as const;

// ---------------------------------------------------------------------------
// Debounce helper
//
// A hook-local one so the palette doesn't drag in a `use-debounce` /
// `lodash.debounce` dependency for a single call site. 180 ms is
// fast enough that the palette feels live and slow enough that a
// typical typing burst collapses into one network hit.
// ---------------------------------------------------------------------------

function useDebounced<T>(value: T, delayMs = 180): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setV(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return v;
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export interface CommandPaletteProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function CommandPalette({ open, onOpenChange }: CommandPaletteProps) {
  const [query, setQuery] = useState("");
  const debounced = useDebounced(query, 180);
  const navigate = useNavigate();

  // Reset the query every time the dialog closes so re-opening
  // isn't stuck on stale text — matches the muscle memory of
  // VS Code / Linear / Raycast.
  useEffect(() => {
    if (!open) setQuery("");
  }, [open]);

  const result = useSearch(debounced);

  const groups = groupByKind(result.data?.items ?? []);

  const onSelect = (hit: SearchHit) => {
    onOpenChange(false);
    // Server-supplied `href` is always relative and points at a
    // console route (see routers/search.py). If the server ever
    // hands us an absolute URL we fall back to `window.location`
    // so a rogue link can still be followed without breaking the
    // SPA.
    if (hit.href.startsWith("/")) {
      void navigate({ to: hit.href });
    } else {
      window.location.href = hit.href;
    }
  };

  return (
    <CommandDialog open={open} onOpenChange={onOpenChange}>
      <CommandInput
        placeholder="Search tenants, connector types, instances, secret refs..."
        value={query}
        onValueChange={setQuery}
        maxLength={256}
      />
      <CommandList>
        <PaletteBody
          query={debounced}
          isFetching={result.isFetching}
          isError={result.isError}
          errorMessage={result.error?.detail ?? result.error?.title ?? ""}
          groups={groups}
          truncated={result.data?.truncated ?? false}
          onSelect={onSelect}
        />
      </CommandList>
    </CommandDialog>
  );
}


// ---------------------------------------------------------------------------
// Body — separated so the render tree stays flat under CommandList.
// ---------------------------------------------------------------------------

function PaletteBody(props: {
  query: string;
  isFetching: boolean;
  isError: boolean;
  errorMessage: string;
  groups: Array<{ kind: string; items: SearchHit[] }>;
  truncated: boolean;
  onSelect: (hit: SearchHit) => void;
}) {
  const { query, isFetching, isError, errorMessage, groups, truncated, onSelect } =
    props;

  if (query.trim().length === 0) {
    return (
      <CommandEmpty>
        <span className="text-sm text-muted-foreground">
          Type to search across tenants, connector types, instances, and
          secret refs.
        </span>
      </CommandEmpty>
    );
  }

  if (isError) {
    return (
      <CommandEmpty>
        <span className="text-sm text-destructive">
          Search failed: {errorMessage || "unknown error"}
        </span>
      </CommandEmpty>
    );
  }

  if (groups.length === 0) {
    return (
      <CommandEmpty>
        <span className="text-sm text-muted-foreground">
          {isFetching ? "Searching..." : "No results."}
        </span>
      </CommandEmpty>
    );
  }

  return (
    <>
      {groups.map((group, idx) => {
        const meta = KIND_META[group.kind] ?? {
          label: group.kind,
          icon: ExternalLink,
        };
        const Icon = meta.icon;
        return (
          <div key={group.kind}>
            {idx > 0 ? <CommandSeparator /> : null}
            <CommandGroup heading={meta.label}>
              {group.items.map((hit) => (
                <CommandItem
                  key={`${hit.kind}:${hit.id}`}
                  value={`${hit.kind} ${hit.id} ${hit.label}`}
                  onSelect={() => onSelect(hit)}
                >
                  <Icon className="mr-2 h-4 w-4 text-muted-foreground" />
                  <span className="flex-1 truncate">{hit.label}</span>
                  <span className="ml-2 truncate font-mono text-[11px] text-muted-foreground">
                    {hit.id}
                  </span>
                </CommandItem>
              ))}
            </CommandGroup>
          </div>
        );
      })}
      {truncated ? (
        <>
          <CommandSeparator />
          <div className="px-3 py-2 text-[11px] text-muted-foreground">
            Showing the first matches. Refine your query to see more.
          </div>
        </>
      ) : null}
    </>
  );
}

// ---------------------------------------------------------------------------
// Grouping
// ---------------------------------------------------------------------------

/**
 * Turn a flat `SearchHit[]` into `[{ kind, items }, ...]` ordered by
 * `KIND_ORDER`, with unknown kinds appended at the end in insertion
 * order. The server already sorts within a kind (see
 * `routers/search.py`); we don't re-sort here so the palette
 * mirrors what `curl /v1/search` returned.
 */
function groupByKind(
  items: SearchHit[],
): Array<{ kind: string; items: SearchHit[] }> {
  const buckets = new Map<string, SearchHit[]>();
  for (const hit of items) {
    const bucket = buckets.get(hit.kind);
    if (bucket) {
      bucket.push(hit);
    } else {
      buckets.set(hit.kind, [hit]);
    }
  }
  const groups: Array<{ kind: string; items: SearchHit[] }> = [];
  for (const kind of KIND_ORDER) {
    const arr = buckets.get(kind);
    if (arr && arr.length > 0) {
      groups.push({ kind, items: arr });
      buckets.delete(kind);
    }
  }
  // Any server-added kinds we don't know about — keep insertion order.
  for (const [kind, arr] of buckets.entries()) {
    if (arr.length > 0) groups.push({ kind, items: arr });
  }
  return groups;
}
