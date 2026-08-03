import { Link, useRouterState } from "@tanstack/react-router";
import {
  Plug,
  Boxes,
  Database,
  Activity,
  LayoutDashboard,
  Inbox,
  AlertOctagon,
  Bell,
  KeyRound,
  ScrollText,
  Stethoscope,
  Building2,
  SlidersHorizontal,
  Package,
  Layers3,
  HeartPulse,
  ShieldAlert,
  ShieldCheck,
  Gauge,
  Server,
  Waypoints,
  Network,
  CalendarClock,
  ChevronDown,
  Filter,
  MapPin,
  Skull,
  FileCode,
  GitBranch,
  Webhook,
  BookOpen,
  LineChart,
  Compass,
  TowerControl,
  Workflow,
  LogOut,
  UserRound,
} from "lucide-react";
import { useEffect, useState } from "react";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { cn } from "@/lib/utils";
import {
  getSessionClaims,
  isOidcConfigured,
  logout,
  useSession,
} from "@/lib/auth/session";

// ---------------------------------------------------------------------------
// Menu definitions
// ---------------------------------------------------------------------------
// Each `SidebarGroup` renders one of these lists. The row spec calls
// out which docs/web-console/UI.md wiring row a link satisfies so future slices
// know where to slot in.
// ---------------------------------------------------------------------------

type MenuItem = { title: string; url: string; icon: typeof LayoutDashboard };

// MVP surface — see docs/web-console/web-console-pages.md. The remaining pages
// still resolve (Coming soon stubs) so deep links don't 404.
const build: MenuItem[] = [
  { title: "Dashboard", url: "/", icon: LayoutDashboard },
  { title: "Connectors", url: "/connectors", icon: Boxes },
  { title: "Connections", url: "/connections", icon: Plug },
  // Pipelines sits between Connections and Sinks because that is the order it
  // is built in: a pipeline joins a connection to a sink.
  { title: "Pipelines", url: "/pipelines", icon: GitBranch },
  { title: "Sinks", url: "/sinks", icon: Database },
];

// Playground surface — the "control tower". One page that drives every
// operation (trigger once / schedule / via MCP), watches live runs, and
// tests the MCP client. Sits directly below Build so it's the first stop
// after wiring a connection.
const playground: MenuItem[] = [
  { title: "Control Tower", url: "/playground", icon: TowerControl },
];

const runtime: MenuItem[] = [
  { title: "Runs", url: "/runs", icon: Activity },
  { title: "Approvals", url: "/approvals", icon: Inbox },
  { title: "Waves", url: "/waves", icon: Layers3 },
  { title: "DLQ", url: "/dlq", icon: AlertOctagon },
  { title: "Alerts", url: "/alerts", icon: Bell },
  { title: "Schedules", url: "/schedules", icon: CalendarClock },
  { title: "Health", url: "/health", icon: HeartPulse },
];

// Observability surface — 10.1 traces list + 10.2 trace detail (C5.6)
// plus 4.2 dataset lineage (C5.8). Kept as its own group so the
// link-together observability routes don't hide inside Runtime;
// future 10.x rows (metrics, log tail) land here.
const observability: MenuItem[] = [
  { title: "Traces", url: "/traces", icon: Waypoints },
  { title: "Lineage", url: "/lineage", icon: Network },
  { title: "Schemas", url: "/schemas", icon: FileCode },
  { title: "Grafana", url: "/grafana", icon: LineChart },
];

// Security surface — 5.1 secret references + 5.6 audit log today +
// 5.3 RBAC roles & bindings (C5.9) + 6.1 DLP policies (C5.10.1) +
// 6.2 DLP findings feed (C5.10.2) + 6.3 residency rules (C5.10.3)
// + 6.4 quarantine browser (C5.10.4). 5.2 rotation drawer lands
// in a later batch. Batch C5.10 (DLP + residency + quarantine)
// closes C5 in full.
const security: MenuItem[] = [
  { title: "Secrets", url: "/secrets", icon: KeyRound },
  { title: "RBAC", url: "/rbac", icon: ShieldCheck },
  { title: "DLP", url: "/dlp/policies", icon: ShieldAlert },
  { title: "DLP findings", url: "/dlp/findings", icon: Filter },
  { title: "Residency", url: "/residency", icon: MapPin },
  { title: "Quarantine", url: "/quarantine", icon: Skull },
  { title: "Audit", url: "/audit", icon: ScrollText },
];

// MCP surface — 9.1 servers (C5.4) + 9.2 tools (tab on 9.1, C5.5) +
// 9.3 invocations (own route, C5.5). Tools live as a tab on the
// servers page (row 9.2 says "tab on 9.1"), so there's no separate
// sidebar entry for it.
const mcp: MenuItem[] = [
  { title: "Servers", url: "/mcp-servers", icon: Server },
  { title: "Invocations", url: "/mcp/invocations", icon: Waypoints },
  { title: "Consent policies", url: "/mcp/policies", icon: ShieldCheck },
];

// Developer surface -- §12 rows: 12.1 API explorer (C6.2) already
// ships as `/docs`; 12.2 webhook subscriptions (C7.4). Future 12.3
// SDK downloads / 10.3 Grafana embed / 10.4 runbooks may live here
// too.
const developer: MenuItem[] = [
  { title: "User guide", url: "/guide", icon: Compass },
  { title: "How it runs", url: "/how-it-runs", icon: Workflow },
  { title: "API explorer", url: "/docs", icon: BookOpen },
  { title: "Webhooks", url: "/webhooks", icon: Webhook },
];

// Admin surface — 11.4 system (version + doctor) + 11.1 tenants
// (C4.2) + 11.3 settings (C4.3) + 11.6 packages (C4.4) + 11.7
// policies (C5.1) + 11.2 quotas (C5.2). 11.5 templates ships as a
// tab on `connectors.tsx` (C5.3), not a route here.
const admin: MenuItem[] = [
  { title: "Tenants", url: "/admin/tenants", icon: Building2 },
  { title: "Packages", url: "/admin/packages", icon: Package },
  { title: "Policies", url: "/admin/policies", icon: ShieldCheck },
  { title: "Quotas", url: "/admin/quotas", icon: Gauge },
  { title: "Settings", url: "/admin/settings", icon: SlidersHorizontal },
  { title: "System", url: "/admin/system", icon: Stethoscope },
];

const footer: MenuItem[] = [];

// ---------------------------------------------------------------------------
// Collapsible group state — persisted per label in localStorage so an
// operator's preferred layout survives page reloads. Groups that
// contain the active route are force-opened regardless (a collapsed
// group hiding "you are here" would be surprising).
// ---------------------------------------------------------------------------

const STORAGE_KEY = "plumbr.sidebar.groups.v1";

type OpenState = Record<string, boolean>;

function loadOpenState(): OpenState {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    if (parsed && typeof parsed === "object") return parsed as OpenState;
  } catch {
    /* ignore */
  }
  return {};
}

function saveOpenState(next: OpenState): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch {
    /* ignore */
  }
}

// ---------------------------------------------------------------------------
// Grouped rendering
// ---------------------------------------------------------------------------

interface GroupSpec {
  label: string;
  items: MenuItem[];
  /**
   * Kept out of the nav without being removed. The items and their routes
   * still exist and stay reachable by URL — this only declutters the rail
   * while a surface is not part of the current story. Flip to `false` (or
   * drop the key) to bring the group back.
   */
  hidden?: boolean;
}

const GROUPS: GroupSpec[] = [
  { label: "Build", items: build },
  { label: "Playground", items: playground },
  { label: "Runtime", items: runtime },
  { label: "Observability", items: observability, hidden: true },
  { label: "Security", items: security },
  { label: "MCP", items: mcp },
  { label: "Developer", items: developer },
  { label: "Admin", items: admin },
];

export function AppSidebar() {
  const pathname = useRouterState({ select: (r) => r.location.pathname });
  const isActive = (url: string) =>
    url === "/" ? pathname === "/" : pathname === url || pathname.startsWith(url + "/");

  // Groups start open by default; localStorage overrides per-label.
  const [openState, setOpenState] = useState<OpenState>({});
  useEffect(() => {
    setOpenState(loadOpenState());
  }, []);

  const setOpen = (label: string, next: boolean) => {
    setOpenState((prev) => {
      const merged = { ...prev, [label]: next };
      saveOpenState(merged);
      return merged;
    });
  };

  return (
    <Sidebar collapsible="icon">
      <SidebarHeader>
        <div className="flex items-center gap-2 px-2 py-3 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:px-0">
          <img
            src="/plumbr-icon.png"
            alt="plumbr"
            width={32}
            height={32}
            className="h-8 w-8 shrink-0 rounded-lg shadow-[var(--shadow-glow)]"
          />
          <div className="flex min-w-0 flex-col leading-tight group-data-[collapsible=icon]:hidden">
            <span className="font-display truncate text-lg font-semibold">plumbr</span>
            <span className="truncate text-[10px] uppercase tracking-wider text-muted-foreground">
              reinvention.ai connectors
            </span>
          </div>
        </div>
      </SidebarHeader>
      <SidebarContent>
        {GROUPS.map((group) => {
          const hasActive = group.items.some((item) => isActive(item.url));
          // A hidden group still reveals itself when you are standing inside
          // it — its routes remain reachable by URL, and a sidebar with no
          // "you are here" is the same surprise the force-open rule below
          // exists to avoid.
          if (group.hidden && !hasActive) return null;
          // Default to open; localStorage may collapse; but if any item
          // in this group is active, force open so the current row is
          // always visible.
          const persisted = openState[group.label];
          const open = hasActive ? true : persisted !== false;
          return (
            <SidebarGroup key={group.label}>
              <Collapsible
                open={open}
                onOpenChange={(next) => {
                  if (hasActive) return; // active groups stay open
                  setOpen(group.label, next);
                }}
              >
                <CollapsibleTrigger asChild>
                  <SidebarGroupLabel
                    className={cn(
                      "group/label flex w-full cursor-pointer items-center justify-between transition-colors hover:text-foreground",
                      hasActive && "cursor-default",
                    )}
                  >
                    <span>{group.label}</span>
                    <ChevronDown
                      className={cn(
                        "h-3.5 w-3.5 transition-transform duration-150 group-data-[collapsible=icon]:hidden",
                        !open && "-rotate-90",
                      )}
                      aria-hidden="true"
                    />
                  </SidebarGroupLabel>
                </CollapsibleTrigger>
                <CollapsibleContent>
                  <SidebarGroupContent>
                    <SidebarMenu>
                      {group.items.map((item) => (
                        <SidebarMenuItem key={item.url}>
                          <SidebarMenuButton asChild isActive={isActive(item.url)}>
                            <Link to={item.url}>
                              <item.icon className="h-4 w-4" />
                              <span>{item.title}</span>
                            </Link>
                          </SidebarMenuButton>
                        </SidebarMenuItem>
                      ))}
                    </SidebarMenu>
                  </SidebarGroupContent>
                </CollapsibleContent>
              </Collapsible>
            </SidebarGroup>
          );
        })}
      </SidebarContent>
      <SidebarFooter>
        <SidebarMenu>
          {footer.map((item) => (
            <SidebarMenuItem key={item.url}>
              <SidebarMenuButton asChild isActive={isActive(item.url)}>
                <Link to={item.url}>
                  <item.icon className="h-4 w-4" />
                  <span>{item.title}</span>
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
          ))}
        </SidebarMenu>
        <SessionFooter />
      </SidebarFooter>
    </Sidebar>
  );
}

// ---------------------------------------------------------------------------
// Signed-in identity + sign-out. When OIDC is wired the footer shows the
// user (preferred_username, falling back to subject) and their tenant,
// plus a "Sign out" action that clears the token and bounces through
// Keycloak's end-session endpoint. In local dev (no OIDC) we keep the
// static workspace chip so the footer never looks empty.
// ---------------------------------------------------------------------------

function SessionFooter() {
  const session = useSession();

  if (!isOidcConfigured() || !session.authenticated) {
    return (
      <div className="truncate px-2 pb-2 pt-1 text-[10px] text-muted-foreground group-data-[collapsible=icon]:hidden">
        acme workspace · dev
      </div>
    );
  }

  const claims = getSessionClaims();
  const username =
    (typeof claims?.raw["preferred_username"] === "string"
      ? (claims.raw["preferred_username"] as string)
      : null) ??
    session.subject ??
    "signed in";

  return (
    <>
      <div className="flex items-center gap-2 px-2 pt-1 group-data-[collapsible=icon]:hidden">
        <div className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-sidebar-accent text-sidebar-accent-foreground">
          <UserRound className="h-3.5 w-3.5" />
        </div>
        <div className="flex min-w-0 flex-col leading-tight">
          <span className="truncate text-xs font-medium">{username}</span>
          <span className="truncate text-[10px] text-muted-foreground">
            {session.tenant ? `tenant · ${session.tenant}` : "no tenant"}
            {session.isPlatformAdmin ? " · admin" : ""}
          </span>
        </div>
      </div>
      <SidebarMenu>
        <SidebarMenuItem>
          <SidebarMenuButton
            onClick={() => logout()}
            tooltip="Sign out"
            className="text-muted-foreground hover:text-foreground"
          >
            <LogOut className="h-4 w-4" />
            <span>Sign out</span>
          </SidebarMenuButton>
        </SidebarMenuItem>
      </SidebarMenu>
    </>
  );
}