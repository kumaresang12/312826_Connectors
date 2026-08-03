/**
 * Route: /rbac — page 5.3 of the console (Batch C5.9).
 *
 * Wiring plan reference: docs/web-console/UI.md row 5.3
 * ("RBAC roles & bindings — NEW-HOOK, `rbac.tsx` (new), P3") and
 * the C5.9 status block.
 *
 * Endpoints wired (see services/control-plane-api/src/
 * control_plane_api/routers/rbac.py):
 *
 *   - GET  /v1/rbac/roles              → useRoles
 *   - POST /v1/rbac/roles              → useCreateRole
 *   - GET  /v1/rbac/bindings?tenant_id → useBindings
 *   - POST /v1/rbac/bindings           → useCreateBinding
 *
 * The router surface is intentionally additive: no PATCH / DELETE.
 * Docs (docs/web-console/web-console-api-plan.md:223) tag this as "Phase B —
 * add PATCH/DELETE" and until that lands the console offers Create
 * + List only. When those verbs land we can extend this page with a
 * destructive AlertDialog confirm matching the mcp-servers pattern
 * without touching the surrounding layout.
 *
 * UI shape (mirrors `mcp-servers.tsx` for parity):
 *   - PageHeader with a Refresh action.
 *   - Two Tabs: "Roles" and "Bindings", each with its own Register
 *     dialog. Register dialogs use client-side `safeParse` on the
 *     matching `RoleCreateSchema` / `RoleBindingCreateSchema` so
 *     bad input surfaces before the request goes out.
 *   - Roles tab: table one row per role (id, description,
 *     permissions preview). No detail sheet — roles are shallow
 *     (id + description + string[]).
 *   - Bindings tab: an optional tenant filter dropdown (populated
 *     from `useTenants()`) that scopes the list to a single tenant
 *     via the router's `?tenant_id=` query param; empty selection
 *     means "all tenants" (server default).
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  Filter,
  Plus,
  RefreshCw,
  ShieldCheck,
  UserCheck,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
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
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  useBindings,
  useCreateBinding,
  useCreateRole,
  useRoles,
  useTenants,
} from "@/lib/api/hooks";
import type { Role, RoleBinding, Tenant } from "@/lib/api/schemas";
import {
  RoleBindingCreateSchema,
  RoleCreateSchema,
} from "@/lib/api/schemas";
import { formatRelative } from "@/lib/format";

export const Route = createFileRoute("/rbac")({
  head: () => ({
    meta: [
      { title: "RBAC · plumbr" },
      {
        name: "description",
        content:
          "Manage roles and their bindings to principals per tenant. Roles are global; bindings are per tenant.",
      },
    ],
  }),
  component: RbacPage,
});


function RbacPage() {
  const rolesQ = useRoles();
  const [tenantFilter, setTenantFilter] = useState<string | undefined>(
    undefined,
  );
  const bindingsQ = useBindings(tenantFilter);
  const tenantsQ = useTenants();

  const [createRoleOpen, setCreateRoleOpen] = useState(false);
  const [createBindingOpen, setCreateBindingOpen] = useState(false);
  const [tab, setTab] = useState<"roles" | "bindings">("roles");

  const anyFetching =
    rolesQ.isFetching || bindingsQ.isFetching || tenantsQ.isFetching;

  const onRefresh = () => {
    if (tab === "roles") rolesQ.refetch();
    else bindingsQ.refetch();
  };

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Security"
        title="RBAC"
        description={
          <>
            <ShieldCheck className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-brand" />
            Roles are global; bindings attach a principal to a role
            within a single tenant. Both surfaces are append-only —
            the control plane keeps them for audit and there is no
            edit / delete verb yet.
          </>
        }
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={onRefresh}
              disabled={anyFetching}
            >
              <RefreshCw
                className={
                  anyFetching
                    ? "mr-2 h-4 w-4 animate-spin"
                    : "mr-2 h-4 w-4"
                }
              />
              Refresh
            </Button>
            {tab === "roles" ? (
              <Dialog open={createRoleOpen} onOpenChange={setCreateRoleOpen}>
                <DialogTrigger asChild>
                  <Button size="sm">
                    <Plus className="mr-2 h-4 w-4" />
                    New role
                  </Button>
                </DialogTrigger>
                <CreateRoleDialog
                  onSuccess={() => setCreateRoleOpen(false)}
                />
              </Dialog>
            ) : (
              <Dialog
                open={createBindingOpen}
                onOpenChange={setCreateBindingOpen}
              >
                <DialogTrigger asChild>
                  <Button size="sm">
                    <Plus className="mr-2 h-4 w-4" />
                    New binding
                  </Button>
                </DialogTrigger>
                <CreateBindingDialog
                  roles={rolesQ.data ?? []}
                  tenants={tenantsQ.data ?? []}
                  onSuccess={() => setCreateBindingOpen(false)}
                />
              </Dialog>
            )}
          </div>
        }
      />

      <Tabs
        value={tab}
        onValueChange={(v) => setTab(v as "roles" | "bindings")}
      >
        <TabsList>
          <TabsTrigger value="roles">
            <ShieldCheck className="mr-2 h-4 w-4" />
            Roles
            {rolesQ.data ? (
              <Badge variant="secondary" className="ml-2">
                {rolesQ.data.length}
              </Badge>
            ) : null}
          </TabsTrigger>
          <TabsTrigger value="bindings">
            <UserCheck className="mr-2 h-4 w-4" />
            Bindings
            {bindingsQ.data ? (
              <Badge variant="secondary" className="ml-2">
                {bindingsQ.data.length}
              </Badge>
            ) : null}
          </TabsTrigger>
        </TabsList>

        <TabsContent value="roles" className="mt-4">
          <RolesTable
            roles={rolesQ.data ?? []}
            loading={rolesQ.isLoading}
            error={rolesQ.error}
          />
        </TabsContent>

        <TabsContent value="bindings" className="mt-4 space-y-4">
          <BindingFilterBar
            tenants={tenantsQ.data ?? []}
            value={tenantFilter}
            onChange={setTenantFilter}
          />
          <BindingsTable
            bindings={bindingsQ.data ?? []}
            loading={bindingsQ.isLoading}
            error={bindingsQ.error}
          />
        </TabsContent>
      </Tabs>
    </div>
  );
}


// ---------------------------------------------------------------------------
// Roles table
// ---------------------------------------------------------------------------

interface RolesTableProps {
  roles: Role[];
  loading: boolean;
  error: unknown;
}

function RolesTable({ roles, loading, error }: RolesTableProps) {
  if (error) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Failed to load roles</AlertTitle>
        <AlertDescription>
          {(error as { message?: string }).message ??
            "Unknown error from /v1/rbac/roles"}
        </AlertDescription>
      </Alert>
    );
  }
  if (loading) {
    return (
      <Card className="p-6 text-sm text-muted-foreground">Loading roles…</Card>
    );
  }
  if (roles.length === 0) {
    return (
      <Card className="p-6 text-sm text-muted-foreground">
        No roles defined yet. Create one to start binding principals to
        it.
      </Card>
    );
  }
  return (
    <Card>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>ID</TableHead>
            <TableHead>Description</TableHead>
            <TableHead>Permissions</TableHead>
            <TableHead className="w-[160px]">Created</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {roles.map((r) => (
            <TableRow key={r.id}>
              <TableCell className="font-mono text-xs">{r.id}</TableCell>
              <TableCell className="max-w-[420px] truncate text-sm">
                {r.description || (
                  <span className="text-muted-foreground italic">
                    (no description)
                  </span>
                )}
              </TableCell>
              <TableCell>
                {r.permissions.length === 0 ? (
                  <span className="text-xs text-muted-foreground italic">
                    (none)
                  </span>
                ) : (
                  <div className="flex flex-wrap gap-1">
                    {r.permissions.slice(0, 6).map((p) => (
                      <Badge
                        key={p}
                        variant="outline"
                        className="font-mono text-[10px]"
                      >
                        {p}
                      </Badge>
                    ))}
                    {r.permissions.length > 6 ? (
                      <Badge variant="secondary" className="text-[10px]">
                        +{r.permissions.length - 6}
                      </Badge>
                    ) : null}
                  </div>
                )}
              </TableCell>
              <TableCell className="text-xs text-muted-foreground">
                {formatRelative(r.created_at)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Bindings filter + table
// ---------------------------------------------------------------------------

interface BindingFilterBarProps {
  tenants: Tenant[];
  value: string | undefined;
  onChange: (next: string | undefined) => void;
}

function BindingFilterBar({ tenants, value, onChange }: BindingFilterBarProps) {
  return (
    <Card className="flex flex-wrap items-end gap-3 p-4">
      <div className="flex flex-col gap-1">
        <Label className="text-xs">
          <Filter className="mr-1 inline h-3 w-3" />
          Tenant
        </Label>
        <Select
          value={value ?? "__all__"}
          onValueChange={(v) => onChange(v === "__all__" ? undefined : v)}
        >
          <SelectTrigger className="h-8 w-[240px]">
            <SelectValue placeholder="All tenants" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="__all__">All tenants</SelectItem>
            {tenants.map((t) => (
              <SelectItem key={t.id} value={t.id}>
                {t.display_name}
                <span className="ml-2 font-mono text-[10px] text-muted-foreground">
                  {t.id}
                </span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {value ? (
        <Button
          size="sm"
          variant="ghost"
          onClick={() => onChange(undefined)}
          className="h-8"
        >
          <X className="mr-1 h-3.5 w-3.5" />
          Clear
        </Button>
      ) : null}
    </Card>
  );
}

interface BindingsTableProps {
  bindings: RoleBinding[];
  loading: boolean;
  error: unknown;
}

function BindingsTable({ bindings, loading, error }: BindingsTableProps) {
  if (error) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Failed to load bindings</AlertTitle>
        <AlertDescription>
          {(error as { message?: string }).message ??
            "Unknown error from /v1/rbac/bindings"}
        </AlertDescription>
      </Alert>
    );
  }
  if (loading) {
    return (
      <Card className="p-6 text-sm text-muted-foreground">
        Loading bindings…
      </Card>
    );
  }
  if (bindings.length === 0) {
    return (
      <Card className="p-6 text-sm text-muted-foreground">
        No bindings yet in this scope. Create one to attach a principal
        to a role.
      </Card>
    );
  }
  return (
    <Card>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Tenant</TableHead>
            <TableHead>Principal</TableHead>
            <TableHead>Role</TableHead>
            <TableHead className="w-[160px]">Created</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {bindings.map((b) => (
            <TableRow key={b.id}>
              <TableCell className="font-mono text-xs">{b.tenant_id}</TableCell>
              <TableCell className="font-mono text-xs">{b.principal}</TableCell>
              <TableCell>
                <Badge variant="outline" className="font-mono text-[10px]">
                  {b.role_id}
                </Badge>
              </TableCell>
              <TableCell className="text-xs text-muted-foreground">
                {formatRelative(b.created_at)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Card>
  );
}


// ---------------------------------------------------------------------------
// Create Role dialog
// ---------------------------------------------------------------------------

interface CreateRoleDialogProps {
  onSuccess: () => void;
}

function CreateRoleDialog({ onSuccess }: CreateRoleDialogProps) {
  const create = useCreateRole();
  const [id, setId] = useState("");
  const [description, setDescription] = useState("");
  // Permissions come in as a newline / comma-separated textarea and
  // are normalised to a string[] on submit. This keeps the form
  // shallow (one big blob) but honours the server's list-of-strings
  // contract exactly.
  const [permsRaw, setPermsRaw] = useState("");
  const [clientError, setClientError] = useState<string | null>(null);

  const onSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setClientError(null);
    const permissions = permsRaw
      .split(/[\n,]/)
      .map((s) => s.trim())
      .filter((s) => s.length > 0);
    const parsed = RoleCreateSchema.safeParse({
      id: id.trim(),
      description: description.trim(),
      permissions,
    });
    if (!parsed.success) {
      setClientError(
        parsed.error.issues.map((i) => i.message).join("; "),
      );
      return;
    }
    create.mutate(parsed.data, {
      onSuccess: () => {
        setId("");
        setDescription("");
        setPermsRaw("");
        onSuccess();
      },
    });
  };

  const serverError =
    (create.error as { message?: string } | null)?.message ?? null;

  return (
    <DialogContent className="sm:max-w-[520px]">
      <DialogHeader>
        <DialogTitle>Create role</DialogTitle>
        <DialogDescription>
          Roles are global and immutable once created. Bindings tie a
          role to a principal within a tenant.
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={onSubmit} className="space-y-4">
        <div className="space-y-2">
          <Label htmlFor="role-id">ID</Label>
          <Input
            id="role-id"
            value={id}
            onChange={(e) => setId(e.target.value)}
            placeholder="operator"
            required
            autoFocus
          />
          <p className="text-[11px] text-muted-foreground">
            3–64 chars, starts with a lowercase letter, contains only
            lowercase letters, digits, underscore, or hyphen.
          </p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="role-description">Description</Label>
          <Input
            id="role-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Operator: can run and pause connections"
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="role-permissions">Permissions</Label>
          <Textarea
            id="role-permissions"
            value={permsRaw}
            onChange={(e) => setPermsRaw(e.target.value)}
            placeholder={"connectors:read\nconnectors:invoke\nruns:read"}
            rows={4}
            className="font-mono text-xs"
          />
          <p className="text-[11px] text-muted-foreground">
            One permission per line (comma-separated also accepted).
            Empty is fine — bindings for a purely-viewer role need no
            permissions here today.
          </p>
        </div>
        {(clientError || serverError) && (
          <Alert variant="destructive">
            <AlertTitle>Could not create role</AlertTitle>
            <AlertDescription>{clientError || serverError}</AlertDescription>
          </Alert>
        )}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="ghost">
              Cancel
            </Button>
          </DialogClose>
          <Button type="submit" disabled={create.isPending}>
            {create.isPending ? "Creating…" : "Create role"}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}

// ---------------------------------------------------------------------------
// Create Binding dialog
// ---------------------------------------------------------------------------

interface CreateBindingDialogProps {
  roles: Role[];
  tenants: Tenant[];
  onSuccess: () => void;
}

function CreateBindingDialog({
  roles,
  tenants,
  onSuccess,
}: CreateBindingDialogProps) {
  const create = useCreateBinding();
  const [tenantId, setTenantId] = useState<string>("");
  const [principal, setPrincipal] = useState("");
  const [roleId, setRoleId] = useState<string>("");
  const [clientError, setClientError] = useState<string | null>(null);

  const canSubmit = useMemo(
    () => !!tenantId && !!roleId && principal.trim().length > 0,
    [tenantId, roleId, principal],
  );

  const onSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setClientError(null);
    const parsed = RoleBindingCreateSchema.safeParse({
      tenant_id: tenantId,
      principal: principal.trim(),
      role_id: roleId,
    });
    if (!parsed.success) {
      setClientError(
        parsed.error.issues.map((i) => i.message).join("; "),
      );
      return;
    }
    create.mutate(parsed.data, {
      onSuccess: () => {
        setTenantId("");
        setPrincipal("");
        setRoleId("");
        onSuccess();
      },
    });
  };

  const serverError =
    (create.error as { message?: string } | null)?.message ?? null;

  return (
    <DialogContent className="sm:max-w-[520px]">
      <DialogHeader>
        <DialogTitle>Create binding</DialogTitle>
        <DialogDescription>
          Attach a principal (SPIFFE ID, PAT subject, or human email
          — the platform treats the value opaquely) to a role within
          a tenant.
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={onSubmit} className="space-y-4">
        <div className="space-y-2">
          <Label htmlFor="binding-tenant">Tenant</Label>
          <Select value={tenantId} onValueChange={setTenantId}>
            <SelectTrigger id="binding-tenant">
              <SelectValue placeholder="Pick a tenant" />
            </SelectTrigger>
            <SelectContent>
              {tenants.length === 0 ? (
                <div className="px-2 py-1.5 text-xs text-muted-foreground">
                  No tenants defined yet.
                </div>
              ) : (
                tenants.map((t) => (
                  <SelectItem key={t.id} value={t.id}>
                    {t.display_name}
                    <span className="ml-2 font-mono text-[10px] text-muted-foreground">
                      {t.id}
                    </span>
                  </SelectItem>
                ))
              )}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-2">
          <Label htmlFor="binding-principal">Principal</Label>
          <Input
            id="binding-principal"
            value={principal}
            onChange={(e) => setPrincipal(e.target.value)}
            placeholder="spiffe://plumbr.local/user/alice"
            required
          />
          <p className="text-[11px] text-muted-foreground">
            1–500 chars. The control plane treats this string opaquely
            and matches it against the authenticated subject at
            authorization time.
          </p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="binding-role">Role</Label>
          <Select value={roleId} onValueChange={setRoleId}>
            <SelectTrigger id="binding-role">
              <SelectValue placeholder="Pick a role" />
            </SelectTrigger>
            <SelectContent>
              {roles.length === 0 ? (
                <div className="px-2 py-1.5 text-xs text-muted-foreground">
                  No roles defined yet — create one on the Roles tab
                  first.
                </div>
              ) : (
                roles.map((r) => (
                  <SelectItem key={r.id} value={r.id}>
                    {r.id}
                    {r.description ? (
                      <span className="ml-2 text-[10px] text-muted-foreground">
                        — {r.description}
                      </span>
                    ) : null}
                  </SelectItem>
                ))
              )}
            </SelectContent>
          </Select>
        </div>
        {(clientError || serverError) && (
          <Alert variant="destructive">
            <AlertTitle>Could not create binding</AlertTitle>
            <AlertDescription>{clientError || serverError}</AlertDescription>
          </Alert>
        )}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="ghost">
              Cancel
            </Button>
          </DialogClose>
          <Button type="submit" disabled={!canSubmit || create.isPending}>
            {create.isPending ? "Creating…" : "Create binding"}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}
