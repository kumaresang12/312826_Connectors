/**
 * Batch C6.1 — row 1.1 of `docs/web-console/UI.md`.
 *
 * OIDC redirect landing page. The external IdP bounces the browser
 * back to `/auth/callback?code=...&state=...` (authorization-code
 * flow, PKCE-capable); this page:
 *
 *   1. Reads `code`, `state`, `error`, `error_description` from the
 *      URL (validated by zod so a malformed callback is caught up
 *      front rather than blowing up later).
 *   2. If the IdP reported an error, shows a clean failure card —
 *      no token exchange, no navigation.
 *   3. Otherwise POSTs the code (plus the PKCE `code_verifier`
 *      stashed in `sessionStorage` by the login initiator, if any)
 *      to the token endpoint, stashes the resulting access token
 *      via `setAuthToken`, and pings `GET /v1/system/version` as
 *      the liveness check `docs/web-console/web-console-pages.md §1.1` calls
 *      for.
 *   4. On liveness success, redirects to `state.return_to` (if the
 *      login initiator packed one into the state param) or `/`.
 *
 * Endpoints wired
 * ---------------
 *   - `POST ${VITE_OIDC_TOKEN_ENDPOINT || `${VITE_API_BASE_URL}/v1/auth/token`}`
 *     → exchanges the code for an access token. The console never
 *     talks to the IdP directly; the control plane brokers the
 *     exchange so the client secret stays server-side.
 *   - `GET /v1/system/version` (via `useSystemVersion`) → liveness
 *     check that the freshly minted token actually authenticates
 *     against the control plane. If this fails the whole login is
 *     treated as failed, since a token that can't read the version
 *     endpoint can't do anything useful either.
 *
 * Storage discipline
 * ------------------
 * The access token lives in memory only (via `setAuthToken` on the
 * client module) — never `localStorage`, per `docs/web-console/web-console-pages.md
 * §1.1`. A page reload re-runs the OIDC dance; that is the intended
 * behaviour.
 */

import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { z } from "zod";

import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { API_BASE_URL, ApiError, setAuthToken } from "@/lib/api/client";
import { useSystemVersion } from "@/lib/api/hooks";
import { AlertTriangle, CheckCircle2, Loader2 } from "lucide-react";

// ---------------------------------------------------------------------------
// URL contract
// ---------------------------------------------------------------------------

const SearchSchema = z.object({
  code: z.string().min(1).optional(),
  state: z.string().min(1).optional(),
  error: z.string().min(1).optional(),
  error_description: z.string().min(1).optional(),
});

type CallbackSearch = z.infer<typeof SearchSchema>;

// ---------------------------------------------------------------------------
// Token-exchange response — deliberately permissive.
// ---------------------------------------------------------------------------

const TokenResponseSchema = z
  .object({
    access_token: z.string().min(1),
    token_type: z.string().optional(),
    expires_in: z.number().int().positive().optional(),
  })
  .passthrough();

type TokenResponse = z.infer<typeof TokenResponseSchema>;

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------

const TOKEN_ENDPOINT: string =
  (import.meta.env.VITE_OIDC_TOKEN_ENDPOINT as string | undefined) ??
  `${API_BASE_URL}/v1/auth/token`;

export const PKCE_VERIFIER_STORAGE_KEY = "plumbr.oidc.pkce_verifier";


// ---------------------------------------------------------------------------
// Route
// ---------------------------------------------------------------------------

export const Route = createFileRoute("/auth/callback")({
  head: () => ({
    meta: [
      { title: "Signing in \u00b7 plumbr" },
      {
        name: "description",
        content:
          "OIDC callback — completing the sign-in flow with the identity provider.",
      },
      { name: "robots", content: "noindex,nofollow" },
    ],
  }),
  validateSearch: (raw): CallbackSearch => SearchSchema.parse(raw),
  component: AuthCallbackPage,
});

// ---------------------------------------------------------------------------
// Page state machine
// ---------------------------------------------------------------------------

type ExchangeState =
  | { kind: "idle" }
  | { kind: "exchanging" }
  | { kind: "verifying" }
  | { kind: "success" }
  | { kind: "error"; title: string; detail: string };

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

function AuthCallbackPage() {
  const search = Route.useSearch();
  const navigate = useNavigate();

  const [state, setState] = useState<ExchangeState>({ kind: "idle" });

  // Guard against React 18 double-invocation of effects in strict
  // mode: the authorization code is single-use, so posting it twice
  // returns `invalid_grant` and the second run flips a successful
  // login into a failure.
  const hasRun = useRef(false);

  // Enable the liveness query only once the token has been stashed;
  // otherwise it fires unauthenticated. `staleTime: 0` guarantees a
  // fresh network hit.
  const versionQ = useSystemVersion({
    enabled: state.kind === "verifying",
    staleTime: 0,
    retry: false,
  });

  // ---- Effect 1: run token exchange exactly once on mount ----
  useEffect(() => {
    if (hasRun.current) return;
    hasRun.current = true;

    if (search.error) {
      setState({
        kind: "error",
        title: `Sign-in refused (${search.error})`,
        detail:
          search.error_description ??
          "The identity provider declined the sign-in without a reason.",
      });
      return;
    }

    if (!search.code) {
      setState({
        kind: "error",
        title: "Missing callback parameters",
        detail:
          "This page only makes sense as the redirect target of an OIDC sign-in. Return to the dashboard and start over.",
      });
      return;
    }

    setState({ kind: "exchanging" });
    void runExchange(search)
      .then((token) => {
        setAuthToken(token.access_token);
        setState({ kind: "verifying" });
      })
      .catch((cause: unknown) => {
        setState({
          kind: "error",
          title: "Token exchange failed",
          detail:
            cause instanceof ApiError
              ? `${cause.title}: ${cause.detail}`
              : cause instanceof Error
                ? cause.message
                : String(cause),
        });
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ---- Effect 2: liveness verdict -> redirect or error ----
  useEffect(() => {
    if (state.kind !== "verifying") return;
    if (versionQ.isSuccess) {
      setState({ kind: "success" });
      const dest = decodeReturnTo(search.state) ?? "/";
      const timer = window.setTimeout(() => {
        void navigate({ to: dest });
      }, 400);
      return () => window.clearTimeout(timer);
    }
    if (versionQ.isError) {
      // The token was minted but doesn't authenticate — clear it so
      // the next page load doesn't send a poison Authorization
      // header.
      setAuthToken(null);
      setState({
        kind: "error",
        title: "Liveness check failed",
        detail:
          versionQ.error instanceof ApiError
            ? `${versionQ.error.title}: ${versionQ.error.detail}`
            : "Signed in with the identity provider but the control plane refused the token.",
      });
    }
  }, [
    state.kind,
    versionQ.isSuccess,
    versionQ.isError,
    versionQ.error,
    search.state,
    navigate,
  ]);

  return (
    <div className="mx-auto max-w-2xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Authentication"
        title="Signing you in"
        description="Completing the OIDC flow with the identity provider."
      />
      <StatusCard state={state} />
    </div>
  );
}


// ---------------------------------------------------------------------------
// Status card
// ---------------------------------------------------------------------------

function StatusCard({ state }: { state: ExchangeState }) {
  if (state.kind === "error") {
    return (
      <Card className="border-destructive/50">
        <CardHeader className="flex flex-row items-center gap-2">
          <AlertTriangle className="h-5 w-5 text-destructive" />
          <CardTitle className="text-base">{state.title}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-muted-foreground">{state.detail}</p>
          <div className="flex gap-2">
            <Button asChild size="sm">
              <a href="/">Back to dashboard</a>
            </Button>
            <Button asChild variant="outline" size="sm">
              <a href="/auth/callback">Retry</a>
            </Button>
          </div>
        </CardContent>
      </Card>
    );
  }

  if (state.kind === "success") {
    return (
      <Card>
        <CardHeader className="flex flex-row items-center gap-2">
          <CheckCircle2 className="h-5 w-5 text-success" />
          <CardTitle className="text-base">Signed in</CardTitle>
        </CardHeader>
        <CardContent>
          <p className="text-sm text-muted-foreground">
            Redirecting to the dashboard...
          </p>
        </CardContent>
      </Card>
    );
  }

  const label =
    state.kind === "verifying"
      ? "Verifying with the control plane..."
      : state.kind === "exchanging"
        ? "Exchanging authorisation code..."
        : "Starting sign-in...";

  return (
    <Card>
      <CardHeader className="flex flex-row items-center gap-2">
        <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        <CardTitle className="text-base">{label}</CardTitle>
      </CardHeader>
      <CardContent>
        <p className="text-sm text-muted-foreground">
          Please stay on this page; it will redirect automatically once
          the identity provider and the control plane agree.
        </p>
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Token exchange
// ---------------------------------------------------------------------------

async function runExchange(search: CallbackSearch): Promise<TokenResponse> {
  // Pull the PKCE verifier if the login initiator left one. Missing
  // is fine — the broker may not require PKCE for this client.
  const codeVerifier =
    typeof window !== "undefined"
      ? window.sessionStorage.getItem(PKCE_VERIFIER_STORAGE_KEY)
      : null;

  const body = {
    grant_type: "authorization_code",
    code: search.code,
    state: search.state,
    code_verifier: codeVerifier ?? undefined,
    redirect_uri:
      typeof window !== "undefined"
        ? `${window.location.origin}/auth/callback`
        : undefined,
  };

  let response: Response;
  try {
    response = await fetch(TOKEN_ENDPOINT, {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
    });
  } catch (cause) {
    throw new ApiError({
      status: 0,
      title: "Network Error",
      detail: cause instanceof Error ? cause.message : String(cause),
      code: "network_error",
    });
  }

  if (!response.ok) {
    let detail = response.statusText || `HTTP ${response.status}`;
    try {
      const raw = (await response.json()) as unknown;
      if (raw && typeof raw === "object") {
        const rec = raw as Record<string, unknown>;
        detail =
          (typeof rec.detail === "string" && rec.detail) ||
          (typeof rec.error_description === "string" &&
            rec.error_description) ||
          (typeof rec.error === "string" && rec.error) ||
          detail;
      }
    } catch {
      // Non-JSON error body; the fallback detail above is enough.
    }
    throw new ApiError({
      status: response.status,
      title: "Token exchange rejected",
      detail,
    });
  }

  const raw: unknown = await response.json();
  const parsed = TokenResponseSchema.safeParse(raw);
  if (!parsed.success) {
    throw new ApiError({
      status: response.status,
      title: "Token exchange returned unexpected shape",
      detail:
        "The token endpoint responded 2xx but the body did not contain an access_token field.",
      code: "schema_mismatch",
      extra: { issues: parsed.error.issues },
    });
  }

  // Best-effort cleanup: the verifier is single-use, so drop it as
  // soon as we've sent it.
  if (typeof window !== "undefined" && codeVerifier) {
    window.sessionStorage.removeItem(PKCE_VERIFIER_STORAGE_KEY);
  }

  return parsed.data;
}

// ---------------------------------------------------------------------------
// Return-to helper
// ---------------------------------------------------------------------------

/**
 * The OIDC `state` param is opaque to the IdP but under our control.
 * The login initiator (future work) packs the pre-login path here so
 * we can bounce back to it after sign-in. Format is `<nonce>|<path>`
 * where `path` is a same-origin absolute path; anything that doesn't
 * fit the pattern is discarded and the user lands on `/`.
 *
 * Rejects external URLs, protocol-relative URLs, and anything that
 * doesn't start with a single `/` — otherwise an attacker who can
 * seed `state` could turn the callback into an open redirect.
 */
function decodeReturnTo(state: string | undefined): string | null {
  if (!state) return null;
  const idx = state.indexOf("|");
  if (idx < 0) return null;
  const candidate = state.slice(idx + 1);
  if (!candidate.startsWith("/")) return null;
  if (candidate.startsWith("//")) return null;
  if (candidate.includes("\n") || candidate.includes("\r")) return null;
  return candidate;
}
