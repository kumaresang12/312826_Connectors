/**
 * TenantSwitcher — page 1.2 of the console.
 *
 * Wiring plan reference: docs/web-console/web-console-api-plan.md §11.L2, row 1.2.
 * Sits in the top bar on every page. Renders a dropdown of every
 * tenant `useTenants()` returns; picking one calls `setActiveTenant`
 * on the fetch wrapper (so every future request goes out with the
 * new `X-Tenant-Id` header) and invalidates the entire React Query
 * cache so pages currently mounted refetch under the new tenant.
 *
 * Selection is kept in module-level state via `setActiveTenant`,
 * mirrored into a `useState` here so the trigger label stays in
 * sync with the caret and re-renders on switch. We deliberately do
 * NOT persist the choice: the plan (§docs/web-console/web-console-pages.md
 * §1.1) forbids `localStorage` for auth-adjacent state, and the
 * tenant defaults to whatever the JWT `tid` claim contains anyway.
 *
 * When the caller has no tenants (empty list or an error), the
 * trigger degrades to a disabled chip so the topbar layout is
 * stable and the failure is visible without breaking the app.
 */

import { useQueryClient } from "@tanstack/react-query";
import { Check, ChevronsUpDown, Loader2, AlertTriangle } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { getActiveTenant, setActiveTenant } from "@/lib/api/client";
import { useSession } from "@/lib/auth/session";
import { useTenants } from "@/lib/api/hooks";
import { cn } from "@/lib/utils";

export function TenantSwitcher() {
  const qc = useQueryClient();
  const session = useSession();
  const tenantsQ = useTenants();
  const tenants = tenantsQ.data ?? [];

  // Mirror the fetch-wrapper's active tenant into local state so the
  // dropdown trigger label re-renders on every switch. First render
  // reads whatever was set by the last mount (fresh page = null).
  const [active, setActive] = useState<string | null>(() => getActiveTenant());

  // Resolve the active tenant. In a real (keycloak) session the token's
  // `cf_tenant` claim is authoritative — we pin `X-Tenant-Id` to it and
  // never let the user pick another. In local dev (no session) we fall
  // back to the first tenant `GET /v1/tenants` returns.
  //
  // We also invalidate the query cache when the tenant first resolves:
  // any query that fired during the brief `null`-tenant window on first
  // paint went out WITHOUT the `X-Tenant-Id` header; refetching once is
  // cheap and makes first paint correct.
  useEffect(() => {
    if (session.tenant) {
      if (getActiveTenant() !== session.tenant) {
        setActiveTenant(session.tenant);
        setActive(session.tenant);
        qc.invalidateQueries();
      }
      return;
    }
    if (active) return;
    if (tenants.length === 0) return;
    const first = tenants[0]!.id;
    setActiveTenant(first);
    setActive(first);
    qc.invalidateQueries();
  }, [active, tenants, qc, session.tenant]);

  // Tenant-locked session: a signed-in, non-admin caller is confined to
  // one tenant, so show a static chip instead of a switcher.
  if (session.authenticated && !session.isPlatformAdmin) {
    const locked = session.tenant ?? active ?? "—";
    return (
      <div
        className="flex h-9 min-w-[10rem] items-center gap-2 rounded-md border border-border px-3"
        title="Your session is scoped to this tenant"
      >
        <span className="flex min-w-0 flex-col items-start leading-tight">
          <span className="text-[10px] uppercase tracking-wider text-muted-foreground">
            Tenant
          </span>
          <span className="truncate text-xs font-medium">{locked}</span>
        </span>
      </div>
    );
  }

  function pick(id: string) {
    if (id === active) return;
    setActiveTenant(id);
    setActive(id);
    // Every cached response was keyed against the previous tenant;
    // invalidate everything so pages refetch under the new header.
    qc.invalidateQueries();
  }

  // ---- Trigger label -------------------------------------------------
  const current = tenants.find((t) => t.id === active) ?? null;

  if (tenantsQ.isLoading) {
    return (
      <Button variant="outline" size="sm" disabled className="h-9 gap-2">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        <span className="text-xs">Loading tenants…</span>
      </Button>
    );
  }

  if (tenantsQ.error) {
    return (
      <Button
        variant="outline"
        size="sm"
        disabled
        title={`${tenantsQ.error.status}: ${tenantsQ.error.title}`}
        className="h-9 gap-2 border-destructive/40 text-destructive"
      >
        <AlertTriangle className="h-3.5 w-3.5" />
        <span className="text-xs">Tenants unreachable</span>
      </Button>
    );
  }

  if (tenants.length === 0) {
    return (
      <Button variant="outline" size="sm" disabled className="h-9 gap-2">
        <span className="text-xs text-muted-foreground">No tenants</span>
      </Button>
    );
  }

  const label = current?.display_name ?? current?.id ?? "Select tenant";

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          className="h-9 min-w-[10rem] justify-between gap-2"
        >
          <span className="flex min-w-0 flex-col items-start leading-tight">
            <span className="text-[10px] uppercase tracking-wider text-muted-foreground">
              Tenant
            </span>
            <span className="truncate text-xs font-medium">{label}</span>
          </span>
          <ChevronsUpDown className="h-3.5 w-3.5 text-muted-foreground" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-[14rem]">
        <DropdownMenuLabel className="text-[10px] uppercase tracking-wider text-muted-foreground">
          Switch tenant
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {tenants.map((t) => {
          const isActive = t.id === active;
          return (
            <DropdownMenuItem
              key={t.id}
              onSelect={() => pick(t.id)}
              className="flex items-center justify-between gap-3"
            >
              <div className="flex min-w-0 flex-col">
                <span className="truncate text-sm">{t.display_name}</span>
                <span className="truncate font-mono text-[10px] text-muted-foreground">
                  {t.id}
                </span>
              </div>
              <Check
                className={cn(
                  "h-4 w-4 text-brand",
                  isActive ? "opacity-100" : "opacity-0",
                )}
              />
            </DropdownMenuItem>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
