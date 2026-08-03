import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  Outlet,
  Link,
  createRootRouteWithContext,
  redirect,
  useRouter,
  HeadContent,
  Scripts,
} from "@tanstack/react-router";
import { useEffect, useState, type ReactNode } from "react";

import { getAuthToken } from "@/lib/api/client";
import { isOidcConfigured } from "@/lib/auth/session";
import appCss from "../styles.css?url";
import { reportLovableError } from "../lib/lovable-error-reporting";
import { AppSidebar } from "@/components/app-sidebar";
import { FullPageErrorCard } from "@/components/page-skeleton";
import { SidebarProvider, SidebarTrigger } from "@/components/ui/sidebar";
import { Toaster } from "@/components/ui/sonner";
import { Bell, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { TenantSwitcher } from "@/components/tenant-switcher";
import { CommandPalette } from "@/components/command-palette";
import { ThemeToggle } from "@/components/theme-toggle";
import { THEME_INIT_SCRIPT } from "@/lib/theme";

function NotFoundComponent() {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4">
      <div className="max-w-md text-center">
        <h1 className="font-display text-7xl">404</h1>
        <h2 className="mt-4 text-xl font-semibold">Page not found</h2>
        <p className="mt-2 text-sm text-muted-foreground">
          That connector doesn't exist. Yet.
        </p>
        <div className="mt-6">
          <Link
            to="/"
            className="inline-flex items-center justify-center rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90"
          >
            Back to overview
          </Link>
        </div>
      </div>
    </div>
  );
}

function ErrorComponent({ error, reset }: { error: Error; reset: () => void }) {
  // Log to the browser and to Lovable so a trace exists regardless of
  // whether the user clicks "Copy trace id".
  console.error(error);
  const router = useRouter();
  useEffect(() => {
    reportLovableError(error, { boundary: "tanstack_root_error_component" });
  }, [error]);

  // Wrap `reset` so we also invalidate the router — otherwise a stale
  // route match can re-throw the same error on the next render.
  const handleReset = () => {
    router.invalidate();
    reset();
  };

  return <FullPageErrorCard error={error} reset={handleReset} />;
}

// Routes reachable without a session (the login initiator + its OIDC
// return leg). Everything else requires a token once OIDC is configured.
const PUBLIC_PATHS = ["/login", "/auth/callback"];

function _isPublic(pathname: string): boolean {
  return PUBLIC_PATHS.some(
    (p) => pathname === p || pathname.startsWith(p + "/"),
  );
}

export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()({
  beforeLoad: ({ location }) => {
    // Client-only guard: the access token lives in memory, so the server
    // never has it — running this on SSR would redirect every request.
    if (typeof window === "undefined") return;
    // Local dev without OIDC stays permissive (no login wall).
    if (!isOidcConfigured()) return;
    if (_isPublic(location.pathname)) return;
    if (!getAuthToken()) {
      throw redirect({
        to: "/login",
        search: { return_to: location.pathname + location.search },
      });
    }
  },
  head: () => ({
    meta: [
      { charSet: "utf-8" },
      { name: "viewport", content: "width=device-width, initial-scale=1" },
      { title: "plumbr — reinvention.ai connectors" },
      {
        name: "description",
        content:
          "Design, secure, run and monitor MCP-native connectors for every SaaS your agents touch. OpenAPI → tools in minutes.",
      },
      { property: "og:title", content: "plumbr — reinvention.ai connectors" },
      {
        property: "og:description",
        content:
          "MCP-native connector platform. Turn any OpenAPI spec into a governed toolset your agents can safely call.",
      },
      { property: "og:type", content: "website" },
      { property: "og:image", content: "/icon-512.png" },
      { name: "twitter:card", content: "summary_large_image" },
      { name: "twitter:image", content: "/icon-512.png" },
      { name: "theme-color", content: "#468a6c" },
    ],
    links: [
      { rel: "stylesheet", href: appCss },
      // Brand favicon set (see web-console/public/*). Transparent PNGs are
      // the primary favicon (modern browsers prefer them); the .ico is a
      // legacy fallback only, and apple-touch-icon covers the iOS home
      // screen. site.webmanifest wires the PWA/Android icons.
      { rel: "icon", href: "/favicon-32.png", type: "image/png", sizes: "32x32" },
      { rel: "icon", href: "/favicon-16.png", type: "image/png", sizes: "16x16" },
      { rel: "icon", href: "/favicon.ico", sizes: "48x48" },
      { rel: "apple-touch-icon", href: "/apple-touch-icon.png", sizes: "180x180" },
      { rel: "manifest", href: "/site.webmanifest" },
      { rel: "preconnect", href: "https://fonts.googleapis.com" },
      { rel: "preconnect", href: "https://fonts.gstatic.com", crossOrigin: "anonymous" },
      {
        rel: "stylesheet",
        href: "https://fonts.googleapis.com/css2?family=Instrument+Serif:ital@0;1&family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap",
      },
    ],
  }),
  shellComponent: RootShell,
  component: RootComponent,
  notFoundComponent: NotFoundComponent,
  errorComponent: ErrorComponent,
});

function RootShell({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <head>
        {/* Set the theme class on <html> before first paint (no flash / no
            hydration mismatch). Must stay ahead of <HeadContent /> styles. */}
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
        <HeadContent />
      </head>
      <body>
        {children}
        <Scripts />
      </body>
    </html>
  );
}

function TopBar({ onOpenPalette }: { onOpenPalette: () => void }) {
  const hintKey =
    typeof navigator !== "undefined" && /Mac|iP(hone|od|ad)/.test(navigator.platform)
      ? "\u2318K"
      : "Ctrl K";
  return (
    <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-border bg-background/80 px-4 backdrop-blur">
      <SidebarTrigger />
      <button
        type="button"
        onClick={onOpenPalette}
        className="group relative w-full max-w-md rounded-md border border-transparent bg-muted/50 px-3 py-1.5 text-left text-sm text-muted-foreground transition-colors hover:bg-muted focus-visible:bg-background focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        aria-label="Open command palette"
      >
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2" />
        <span className="ml-6">Search tenants, connectors, secret refs…</span>
        <kbd className="pointer-events-none absolute right-2 top-1/2 hidden -translate-y-1/2 rounded border border-border bg-background px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground md:inline-block">
          {hintKey}
        </kbd>
      </button>
      <div className="ml-auto flex items-center gap-2">
        <TenantSwitcher />
        <ThemeToggle />
        <Button
          variant="ghost"
          size="icon"
          className="h-9 w-9 text-muted-foreground hover:text-foreground"
        >
          <Bell className="h-4 w-4" />
        </Button>
        <div className="hidden items-center gap-2 rounded-full border border-border px-2 py-1 md:flex">
          <span className="h-2 w-2 rounded-full bg-success" />
          <span className="text-xs text-muted-foreground">All runtimes healthy</span>
        </div>
        <Avatar className="h-8 w-8">
          <AvatarFallback className="bg-brand text-brand-foreground text-xs">JA</AvatarFallback>
        </Avatar>
      </div>
    </header>
  );
}

function RootComponent() {
  const { queryClient } = Route.useRouteContext();
  const [paletteOpen, setPaletteOpen] = useState(false);

  // Cmd/Ctrl-K toggles the palette from anywhere in the app. Bound
  // once at the shell level so exactly one listener exists and
  // route changes never leave a stray keydown handler behind.
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.key !== "k" && event.key !== "K") return;
      if (!(event.metaKey || event.ctrlKey)) return;
      // Prevent the browser's default "focus location bar" behaviour
      // on browsers where Ctrl-K owns that binding.
      event.preventDefault();
      setPaletteOpen((prev) => !prev);
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);

  return (
    <QueryClientProvider client={queryClient}>
      <SidebarProvider>
        <div className="flex min-h-screen w-full">
          <AppSidebar />
          <div className="flex min-w-0 flex-1 flex-col">
            <TopBar onOpenPalette={() => setPaletteOpen(true)} />
            <main className="flex-1">
              <Outlet />
            </main>
          </div>
        </div>
        <CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} />
        <Toaster />
      </SidebarProvider>
    </QueryClientProvider>
  );
}