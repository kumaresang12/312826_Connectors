import { QueryCache, QueryClient } from "@tanstack/react-query";
import { createRouter } from "@tanstack/react-router";
import { routeTree } from "./routeTree.gen";
import { ApiError } from "./lib/api/client";
import { isOidcConfigured } from "./lib/auth/session";

export const getRouter = () => {
  const queryClient = new QueryClient({
    // Phase 3: when OIDC is configured, an auth failure (401/403) on any
    // query bounces the caller to the login initiator with a return-to.
    // No-op in local dev (OIDC unset) so the permissive flow is intact.
    queryCache: new QueryCache({
      onError: (error) => {
        if (typeof window === "undefined") return;
        if (!isOidcConfigured()) return;
        if (window.location.pathname.startsWith("/login")) return;
        if (error instanceof ApiError && error.isAuth) {
          const returnTo = encodeURIComponent(
            window.location.pathname + window.location.search,
          );
          window.location.assign(`/login?return_to=${returnTo}`);
        }
      },
    }),
  });

  const router = createRouter({
    routeTree,
    context: { queryClient },
    scrollRestoration: true,
    defaultPreloadStaleTime: 0,
  });

  return router;
};
