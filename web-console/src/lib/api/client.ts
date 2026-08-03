/**
 * Thin fetch wrapper for the plumbr control-plane API.
 *
 * Design goals
 * ------------
 * - **One place** to inject `VITE_API_BASE_URL`, the active tenant, and
 *   the bearer token. Every hook in `./hooks.ts` goes through here so
 *   we never sprinkle raw `fetch(...)` calls across routes.
 * - **RFC 7807 (ProblemDetail) parity** with the server: non-2xx bodies
 *   are decoded into an `ApiError` that carries `status`, `title`,
 *   `detail`, optional machine-readable `code`, and any `extra` fields.
 *   Callers get a typed `throw`, not a mystery `Response`.
 * - **Zod-verified responses** at the boundary. Passing a schema to
 *   `apiFetch` guarantees the returned value matches the shape our
 *   hooks and pages assume. A schema mismatch throws `ApiError` with
 *   `code === "schema_mismatch"` so it shows up in the same UI paths as
 *   any other error.
 * - **No runtime deps** beyond `zod` (already in package.json). This
 *   file works in the browser, in SSR under Nitro/TanStack Start, and
 *   in Vitest — anywhere `fetch` exists.
 *
 * See `docs/web-console/web-console-api-plan.md` §11.L1 for the wider plan.
 */

import { z, type ZodTypeAny } from "zod";

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------

/**
 * Base URL of the control-plane API, e.g. `http://localhost:8080`.
 *
 * Sourced from `import.meta.env.VITE_API_BASE_URL` at build time. We
 * strip any trailing slash so callers can pass paths starting with
 * `/v1/...` and never worry about double slashes.
 *
 * Falls back to `""` (same-origin) so a dev running the console behind
 * a reverse proxy that forwards `/v1/*` to the API doesn't need to set
 * anything. Production builds are expected to set it explicitly.
 */
export const API_BASE_URL: string = (
  (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? ""
).replace(/\/+$/, "");

// ---------------------------------------------------------------------------
// ProblemDetail — mirrors libs/cf-http/src/cf_http/problem.py.
// ---------------------------------------------------------------------------

/**
 * Zod schema for the RFC 7807-ish body every non-2xx response carries.
 * `title` and `detail` are always strings on the wire; everything else
 * is optional. We accept unknown extras to stay forward-compatible.
 */
export const ProblemDetailSchema = z
  .object({
    title: z.string(),
    detail: z.string(),
    code: z.string().nullish(),
    extra: z.record(z.unknown()).optional(),
  })
  .passthrough();

export type ProblemDetail = z.infer<typeof ProblemDetailSchema>;

/**
 * Typed error thrown by `apiFetch` for every non-2xx response, network
 * failure, or schema-validation failure. React Query's `error` prop
 * receives an instance of this class, so components can branch on
 * `err.status` / `err.code` without a `try / catch` dance.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly title: string;
  readonly detail: string;
  readonly code: string | null;
  readonly extra: Record<string, unknown>;

  constructor(init: {
    status: number;
    title: string;
    detail: string;
    code?: string | null;
    extra?: Record<string, unknown>;
  }) {
    super(`${init.status} ${init.title}: ${init.detail}`);
    this.name = "ApiError";
    this.status = init.status;
    this.title = init.title;
    this.detail = init.detail;
    this.code = init.code ?? null;
    this.extra = init.extra ?? {};
  }

  /** True for classic 401/403 — the UI usually redirects to login. */
  get isAuth(): boolean {
    return this.status === 401 || this.status === 403;
  }

  /** True when the response body didn't match the zod schema. */
  get isSchemaMismatch(): boolean {
    return this.code === "schema_mismatch";
  }
}

// ---------------------------------------------------------------------------
// Tenant + auth context.
//
// Kept as module-level state (not React context) on purpose: the fetch
// wrapper is used from query functions that run *outside* the React
// tree. A tiny setter API is enough for MVP; a proper AuthProvider
// can call `setAuthToken` / `setActiveTenant` on login / tenant-switch.
// ---------------------------------------------------------------------------

let _authToken: string | null = null;
let _activeTenant: string | null = null;

/** Set (or clear with `null`) the bearer token sent as `Authorization`. */
export function setAuthToken(token: string | null): void {
  _authToken = token;
}

/** Set (or clear) the tenant id sent as `X-Tenant-Id`. */
export function setActiveTenant(tenantId: string | null): void {
  _activeTenant = tenantId;
}

/** Read the current auth token (mostly for tests / debug tooling). */
export function getAuthToken(): string | null {
  return _authToken;
}

/** Read the current active tenant id. */
export function getActiveTenant(): string | null {
  return _activeTenant;
}

// ---------------------------------------------------------------------------
// Core fetch wrapper.
// ---------------------------------------------------------------------------

export interface ApiFetchOptions<S extends ZodTypeAny | undefined = undefined> {
  /** HTTP method — defaults to GET. */
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  /** JSON-serialisable request body. Sets `Content-Type` automatically. */
  body?: unknown;
  /** Query-string params. `undefined` / `null` values are omitted. */
  query?: Record<string, string | number | boolean | null | undefined>;
  /** Extra headers merged on top of the defaults (tenant, auth, JSON). */
  headers?: Record<string, string>;
  /** Zod schema used to validate the response body. */
  schema?: S;
  /** Forwarded to `fetch` — enables abort/timeout support. */
  signal?: AbortSignal;
  /**
   * Override the active tenant for this one call (e.g. tenant-switcher
   * calls that must not depend on stored state). Rarely needed.
   */
  tenantOverride?: string | null;
}

/**
 * Perform an HTTP call against the control-plane API.
 *
 * - `path` is joined onto `API_BASE_URL`. Pass paths starting with
 *   `/v1/...`; the wrapper does not prepend `/v1` for you (some routes
 *   like `/healthz` sit outside that prefix).
 * - When `schema` is provided the response body is parsed through it
 *   and the return type is inferred from the schema. Without a schema
 *   the return type is `unknown` so callers stay honest.
 * - 204 No Content and empty bodies decode to `undefined`.
 */
export async function apiFetch<S extends ZodTypeAny | undefined = undefined>(
  path: string,
  options: ApiFetchOptions<S> = {},
): Promise<S extends ZodTypeAny ? z.infer<S> : unknown> {
  const {
    method = "GET",
    body,
    query,
    headers: extraHeaders,
    schema,
    signal,
    tenantOverride,
  } = options;

  // ------- URL assembly -------
  const url = new URL(
    path.startsWith("http") ? path : `${API_BASE_URL}${path}`,
    // The base is only used when `path` is relative and API_BASE_URL is
    // empty (same-origin). Using `window.location.origin` here would
    // break SSR, so we fall back to a stub the URL constructor accepts.
    typeof window !== "undefined" ? window.location.origin : "http://localhost",
  );
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null) continue;
      url.searchParams.set(key, String(value));
    }
  }

  // ------- Headers -------
  const headers: Record<string, string> = {
    Accept: "application/json",
    ...(extraHeaders ?? {}),
  };
  if (body !== undefined && !(body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
  }
  const tenant = tenantOverride !== undefined ? tenantOverride : _activeTenant;
  if (tenant) headers["X-Tenant-Id"] = tenant;
  if (_authToken) headers["Authorization"] = `Bearer ${_authToken}`;

  // ------- Body -------
  let payload: BodyInit | undefined;
  if (body === undefined) {
    payload = undefined;
  } else if (body instanceof FormData) {
    payload = body;
  } else {
    payload = JSON.stringify(body);
  }

  // ------- Send -------
  let response: Response;
  try {
    response = await fetch(url.toString(), {
      method,
      headers,
      body: payload,
      signal,
    });
  } catch (cause) {
    // Network-level failure (DNS, offline, CORS preflight rejected).
    // Surface it as an ApiError so callers only need one catch clause.
    throw new ApiError({
      status: 0,
      title: "Network Error",
      detail: cause instanceof Error ? cause.message : String(cause),
      code: "network_error",
    });
  }

  // ------- Error branch (non-2xx) -------
  if (!response.ok) {
    throw await _decodeProblem(response);
  }

  // ------- Success branch -------
  if (response.status === 204) {
    return undefined as never;
  }
  const contentType = response.headers.get("content-type") ?? "";
  if (!contentType.includes("json")) {
    // Some endpoints (SSE stream, wheel downloads) intentionally return
    // non-JSON. Callers that need them should not pass a schema; we
    // hand back the raw text.
    return (await response.text()) as never;
  }

  const raw: unknown = await response.json();
  if (!schema) {
    return raw as never;
  }

  const parsed = schema.safeParse(raw);
  if (!parsed.success) {
    throw new ApiError({
      status: response.status,
      title: "Schema Mismatch",
      detail: `Response for ${method} ${path} did not match expected schema.`,
      code: "schema_mismatch",
      extra: { issues: parsed.error.issues, received: raw },
    });
  }
  return parsed.data as never;
}

// ---------------------------------------------------------------------------
// Internals.
// ---------------------------------------------------------------------------

/**
 * Decode a non-2xx `Response` into an `ApiError`. Falls back gracefully
 * when the server returned an empty body, non-JSON, or a JSON body that
 * doesn't match the ProblemDetail shape (e.g. FastAPI's default 422).
 */
async function _decodeProblem(response: Response): Promise<ApiError> {
  const status = response.status;
  const fallbackTitle = response.statusText || "HTTP Error";

  const contentType = response.headers.get("content-type") ?? "";
  if (!contentType.includes("json")) {
    // Best-effort text body, capped so we don't blow up the console.
    const text = (await response.text().catch(() => "")).slice(0, 2000);
    return new ApiError({
      status,
      title: fallbackTitle,
      detail: text || fallbackTitle,
    });
  }

  let raw: unknown;
  try {
    raw = await response.json();
  } catch {
    return new ApiError({ status, title: fallbackTitle, detail: fallbackTitle });
  }

  const parsed = ProblemDetailSchema.safeParse(raw);
  if (parsed.success) {
    return new ApiError({
      status,
      title: parsed.data.title,
      detail: parsed.data.detail,
      code: parsed.data.code ?? null,
      extra: parsed.data.extra ?? {},
    });
  }

  // Not a ProblemDetail — probably FastAPI's 422 `{"detail": [...]}`.
  // Preserve the raw payload under `extra` so error UIs can pretty-print.
  return new ApiError({
    status,
    title: fallbackTitle,
    detail:
      typeof raw === "object" && raw !== null && "detail" in raw
        ? JSON.stringify((raw as { detail: unknown }).detail)
        : fallbackTitle,
    extra: { raw },
  });
}
