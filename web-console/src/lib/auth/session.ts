/**
 * Phase 3 — client session derived from the OIDC access token.
 *
 * The access token lives in memory only (see `lib/api/client.ts`
 * `setAuthToken`). This module decodes its claims so the console can:
 *
 *   - pin the active tenant to the token's `cf_tenant` claim (no more
 *     "pick tenants[0]" / "default to dev"),
 *   - hide the tenant switcher for single-tenant (non-admin) sessions,
 *   - drive the login guard (`isAuthenticated`).
 *
 * It also owns the OIDC client configuration + the PKCE authorize-URL
 * builder used by the `/login` initiator. When OIDC is not configured
 * (local dev), `isOidcConfigured()` is false and the guard/tenant-lock
 * fall back to today's permissive behaviour.
 */

import { getAuthToken, setAuthToken } from "@/lib/api/client";

// ---------------------------------------------------------------------------
// Config (build-time env)
// ---------------------------------------------------------------------------

/** Keycloak realm base, e.g. `https://kc.example.com/realms/acme`. */
export const OIDC_AUTHORITY: string =
  (import.meta.env.VITE_OIDC_AUTHORITY as string | undefined) ?? "";

/** OAuth client id this console is registered as. */
export const OIDC_CLIENT_ID: string =
  (import.meta.env.VITE_OIDC_CLIENT_ID as string | undefined) ?? "";

/** Override for the redirect URI; defaults to `${origin}/auth/callback`. */
export const OIDC_REDIRECT_URI: string =
  (import.meta.env.VITE_OIDC_REDIRECT_URI as string | undefined) ?? "";

/** Token claim carrying the tenant id. Matches control-plane's default. */
export const OIDC_TENANT_CLAIM: string =
  (import.meta.env.VITE_OIDC_TENANT_CLAIM as string | undefined) ?? "cf_tenant";

/** Scope that marks a caller as a cross-tenant platform admin. */
export const PLATFORM_ADMIN_SCOPE = "platform:admin";

/** Role name (Keycloak realm role) equivalent to {@link PLATFORM_ADMIN_SCOPE}. */
export const PLATFORM_ADMIN_ROLE = "platform-admin";

/**
 * True when enough OIDC config is present to run a real login. In local
 * dev (nothing set) we keep the permissive behaviour: no login guard,
 * tenant switcher visible, dev-tenant fallback allowed.
 */
export function isOidcConfigured(): boolean {
  return Boolean(OIDC_AUTHORITY && OIDC_CLIENT_ID);
}

// ---------------------------------------------------------------------------
// Claims
// ---------------------------------------------------------------------------

export interface SessionClaims {
  tenant: string | null;
  scopes: Set<string>;
  roles: Set<string>;
  subject: string | null;
  raw: Record<string, unknown>;
}

export interface Session {
  authenticated: boolean;
  tenant: string | null;
  scopes: Set<string>;
  roles: Set<string>;
  subject: string | null;
  isPlatformAdmin: boolean;
}

const UNAUTHENTICATED: Session = {
  authenticated: false,
  tenant: null,
  scopes: new Set(),
  roles: new Set(),
  subject: null,
  isPlatformAdmin: false,
};

function _b64urlDecode(segment: string): string {
  const padded = segment.replace(/-/g, "+").replace(/_/g, "/");
  const pad = padded.length % 4 === 0 ? "" : "=".repeat(4 - (padded.length % 4));
  const b64 = padded + pad;
  if (typeof atob === "function") {
    // Decode to a UTF-8 string (handles multi-byte claim values).
    const bin = atob(b64);
    const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
    return new TextDecoder().decode(bytes);
  }
  // SSR / Node fallback.
  return Buffer.from(b64, "base64").toString("utf-8");
}

/** Decode a JWT's payload claims without verifying the signature. */
export function decodeJwtClaims(token: string): Record<string, unknown> | null {
  const parts = token.split(".");
  if (parts.length < 2) return null;
  try {
    const json = _b64urlDecode(parts[1]!);
    const parsed: unknown = JSON.parse(json);
    if (parsed && typeof parsed === "object") {
      return parsed as Record<string, unknown>;
    }
    return null;
  } catch {
    return null;
  }
}

function _collectScopes(raw: Record<string, unknown>): Set<string> {
  const out = new Set<string>();
  const scope = raw["scope"];
  if (typeof scope === "string") {
    for (const s of scope.split(/\s+/)) if (s) out.add(s);
  }
  const scp = raw["scp"];
  if (Array.isArray(scp)) {
    for (const s of scp) if (typeof s === "string") out.add(s);
  }
  return out;
}

function _collectRoles(raw: Record<string, unknown>): Set<string> {
  const out = new Set<string>();
  const realmAccess = raw["realm_access"];
  if (realmAccess && typeof realmAccess === "object") {
    const roles = (realmAccess as Record<string, unknown>)["roles"];
    if (Array.isArray(roles)) {
      for (const r of roles) if (typeof r === "string") out.add(r);
    }
  }
  return out;
}

/** Parse the current in-memory token into claims, or `null` if absent. */
export function getSessionClaims(): SessionClaims | null {
  const token = getAuthToken();
  if (!token) return null;
  const raw = decodeJwtClaims(token);
  if (!raw) return null;
  const tenantRaw = raw[OIDC_TENANT_CLAIM];
  const subject = typeof raw["sub"] === "string" ? (raw["sub"] as string) : null;
  return {
    tenant: typeof tenantRaw === "string" ? tenantRaw : null,
    scopes: _collectScopes(raw),
    roles: _collectRoles(raw),
    subject,
    raw,
  };
}

/** Return the resolved session for the current token. */
export function getSession(): Session {
  const claims = getSessionClaims();
  if (!claims) return UNAUTHENTICATED;
  const isPlatformAdmin =
    claims.scopes.has(PLATFORM_ADMIN_SCOPE) ||
    claims.roles.has(PLATFORM_ADMIN_ROLE);
  return {
    authenticated: true,
    tenant: claims.tenant,
    scopes: claims.scopes,
    roles: claims.roles,
    subject: claims.subject,
    isPlatformAdmin,
  };
}

/**
 * React hook returning the current session. The token is not reactive
 * state (it lives in memory and only changes across a page reload / the
 * OIDC dance), so this recomputes on each render — cheap and correct for
 * the console's login model.
 */
export function useSession(): Session {
  return getSession();
}

// ---------------------------------------------------------------------------
// PKCE + authorize URL (used by the /login initiator)
// ---------------------------------------------------------------------------

function _redirectUri(): string {
  if (OIDC_REDIRECT_URI) return OIDC_REDIRECT_URI;
  if (typeof window !== "undefined") {
    return `${window.location.origin}/auth/callback`;
  }
  return "/auth/callback";
}

function _randomString(bytes = 32): string {
  const buf = new Uint8Array(bytes);
  crypto.getRandomValues(buf);
  return _toBase64Url(buf);
}

function _toBase64Url(bytes: Uint8Array): string {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function _pkceChallenge(verifier: string): Promise<string> {
  const data = new TextEncoder().encode(verifier);
  const digest = await crypto.subtle.digest("SHA-256", data);
  return _toBase64Url(new Uint8Array(digest));
}

/** Pack the OIDC `state` param as `<nonce>|<return_to>` (see auth.callback). */
function _buildState(returnTo: string): string {
  const nonce = _randomString(16);
  const safe = returnTo.startsWith("/") && !returnTo.startsWith("//") ? returnTo : "/";
  return `${nonce}|${safe}`;
}

export const PKCE_VERIFIER_STORAGE_KEY = "plumbr.oidc.pkce_verifier";

/**
 * Sign the user out.
 *
 * Drops the in-memory access token first (so any subsequent request is
 * unauthenticated), then — when OIDC is configured — bounces the browser
 * through Keycloak's RP-initiated logout endpoint to also end the SSO
 * session, landing back on `/login`. Without that hop the IdP session
 * would survive and the next sign-in would silently re-issue a token for
 * the same user. In local dev (no OIDC) it just returns to `/`.
 *
 * We rely on `client_id` + `post_logout_redirect_uri` rather than an
 * `id_token_hint` because the console only ever holds the access token in
 * memory (see `auth.callback.tsx`); the redirect URI must be registered
 * on the client (`post.logout.redirect.uris` in the realm import).
 */
export function logout(): void {
  setAuthToken(null);
  if (typeof window === "undefined") return;
  if (typeof sessionStorage !== "undefined") {
    sessionStorage.removeItem(PKCE_VERIFIER_STORAGE_KEY);
  }
  if (!isOidcConfigured()) {
    window.location.assign("/");
    return;
  }
  const endSession = `${OIDC_AUTHORITY.replace(/\/+$/, "")}/protocol/openid-connect/logout`;
  const params = new URLSearchParams({
    client_id: OIDC_CLIENT_ID,
    post_logout_redirect_uri: `${window.location.origin}/login`,
  });
  window.location.assign(`${endSession}?${params.toString()}`);
}

/**
 * Build the Keycloak `authorize` URL with PKCE, stashing the verifier in
 * `sessionStorage` for the callback to complete the exchange.
 */
export async function buildAuthorizeUrl(returnTo = "/"): Promise<string> {
  const verifier = _randomString(32);
  const challenge = await _pkceChallenge(verifier);
  if (typeof window !== "undefined") {
    window.sessionStorage.setItem(PKCE_VERIFIER_STORAGE_KEY, verifier);
  }
  const authorize = `${OIDC_AUTHORITY.replace(/\/+$/, "")}/protocol/openid-connect/auth`;
  const params = new URLSearchParams({
    client_id: OIDC_CLIENT_ID,
    response_type: "code",
    scope: "openid profile email",
    redirect_uri: _redirectUri(),
    state: _buildState(returnTo),
    code_challenge: challenge,
    code_challenge_method: "S256",
  });
  return `${authorize}?${params.toString()}`;
}
