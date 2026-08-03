/**
 * Phase 3 — OIDC login initiator.
 *
 * The root `beforeLoad` guard bounces unauthenticated callers here with
 * a `?return_to=<path>` param. This page builds the Keycloak authorize
 * URL (authorization-code + PKCE), stashes the PKCE verifier in
 * `sessionStorage`, and redirects the browser to the IdP. The return
 * leg lands on `/auth/callback`, which completes the token exchange.
 *
 * When OIDC is not configured (local dev), there is nothing to initiate;
 * we send the user back to the dashboard so the permissive local flow is
 * unaffected.
 */

import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { z } from "zod";

import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { buildAuthorizeUrl, isOidcConfigured } from "@/lib/auth/session";
import { AlertTriangle, Loader2 } from "lucide-react";

const SearchSchema = z.object({
  return_to: z.string().min(1).optional(),
});

type LoginSearch = z.infer<typeof SearchSchema>;

export const Route = createFileRoute("/login")({
  head: () => ({
    meta: [
      { title: "Sign in \u00b7 plumbr" },
      { name: "robots", content: "noindex,nofollow" },
    ],
  }),
  validateSearch: (raw): LoginSearch => SearchSchema.parse(raw),
  component: LoginPage,
});

function LoginPage() {
  const search = Route.useSearch();
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // Local dev without OIDC: nothing to initiate.
    if (!isOidcConfigured()) {
      void navigate({ to: "/" });
      return;
    }
    let cancelled = false;
    const returnTo =
      search.return_to && search.return_to.startsWith("/") ? search.return_to : "/";
    void buildAuthorizeUrl(returnTo)
      .then((url) => {
        if (!cancelled) window.location.assign(url);
      })
      .catch((cause: unknown) => {
        if (!cancelled) {
          setError(cause instanceof Error ? cause.message : String(cause));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [navigate, search.return_to]);

  return (
    <div className="mx-auto max-w-2xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Authentication"
        title="Redirecting to sign-in"
        description="Handing off to your identity provider."
      />
      {error ? (
        <Card className="border-destructive/50">
          <CardHeader className="flex flex-row items-center gap-2">
            <AlertTriangle className="h-5 w-5 text-destructive" />
            <CardTitle className="text-base">Could not start sign-in</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <p className="text-sm text-muted-foreground">{error}</p>
            <Button size="sm" onClick={() => window.location.reload()}>
              Try again
            </Button>
          </CardContent>
        </Card>
      ) : (
        <Card>
          <CardHeader className="flex flex-row items-center gap-2">
            <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
            <CardTitle className="text-base">Contacting identity provider…</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-sm text-muted-foreground">
              You will be redirected to sign in. If nothing happens, check
              your pop-up / redirect settings and try again.
            </p>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
