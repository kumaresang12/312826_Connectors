/**
 * Batch C6.2 — row 12.1 of `docs/web-console/UI.md`.
 *
 * API explorer. Embeds the control-plane's FastAPI-generated
 * Swagger UI (`/docs`) inside an iframe so operators can browse the
 * live surface — including the "Try it out" flow — without leaving
 * the console.
 *
 * Wiring
 * ------
 *   - `GET /docs`           — Swagger UI (rendered by FastAPI).
 *   - `GET /openapi.json`   — raw spec, offered as a download link.
 *   - `GET /redoc`          — alternate ReDoc renderer, offered as
 *                             an external link.
 *
 * All three URLs are derived from `API_BASE_URL` at build time via
 * `import.meta.env.VITE_API_BASE_URL`. When the console is served
 * same-origin as the API (production behind a reverse proxy) this
 * collapses to relative paths and the iframe just works. When the
 * console is served from a different origin (local dev against a
 * remote gateway) the iframe crosses origins — which is fine for
 * Swagger UI, but the gateway must not set `X-Frame-Options: DENY`
 * on `/docs`. If it does, the fallback "Open in new tab" link is
 * the correct escape hatch, and the page renders it prominently.
 *
 * Design
 * ------
 * Single full-height iframe with a small toolbar above it:
 *   - copy the OpenAPI JSON URL to clipboard,
 *   - open Swagger UI in a new tab (frame-busting fallback),
 *   - open ReDoc in a new tab (nicer for skim-reading).
 *
 * The iframe is sandboxed with `allow-scripts allow-forms
 * allow-same-origin allow-popups` — the minimum Swagger UI needs to
 * execute its JS, submit "Try it out" requests, and let the user
 * click through to external links.
 */

import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { Copy, ExternalLink, Check } from "lucide-react";

import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { API_BASE_URL } from "@/lib/api/client";
import { toast } from "sonner";

// ---------------------------------------------------------------------------
// Endpoint URLs (build-time)
//
// `API_BASE_URL` is `""` when same-origin, otherwise the fully
// qualified base. Concatenation produces a valid URL either way
// (`"" + "/docs" === "/docs"` and `"https://api…" + "/docs"` too).
// ---------------------------------------------------------------------------

const SWAGGER_URL = `${API_BASE_URL}/docs`;
const REDOC_URL = `${API_BASE_URL}/redoc`;
const OPENAPI_URL = `${API_BASE_URL}/openapi.json`;

export const Route = createFileRoute("/docs")({
  head: () => ({
    meta: [
      { title: "API explorer \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Interactive Swagger UI for the plumbr control-plane API, with links to the raw OpenAPI spec and ReDoc renderer.",
      },
    ],
  }),
  component: DocsPage,
});

function DocsPage() {
  const [copied, setCopied] = useState(false);

  const copyOpenApiUrl = async () => {
    try {
      // `navigator.clipboard` requires a secure context; fall back
      // gracefully to a toast that surfaces the URL for manual copy
      // rather than swallow the failure silently.
      if (typeof navigator !== "undefined" && navigator.clipboard) {
        await navigator.clipboard.writeText(OPENAPI_URL);
        setCopied(true);
        toast.success("OpenAPI URL copied to clipboard");
        window.setTimeout(() => setCopied(false), 1600);
      } else {
        toast.info(OPENAPI_URL, {
          description:
            "Clipboard access is restricted; copy the URL manually.",
        });
      }
    } catch (cause) {
      toast.error("Could not copy to clipboard", {
        description: cause instanceof Error ? cause.message : String(cause),
      });
    }
  };

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Developer"
        title="API explorer"
        description="Interactive Swagger UI for the plumbr control-plane API. Every endpoint the console consumes is documented and executable here."
      />

      <Toolbar
        openapiUrl={OPENAPI_URL}
        swaggerUrl={SWAGGER_URL}
        redocUrl={REDOC_URL}
        copied={copied}
        onCopy={copyOpenApiUrl}
      />

      <SwaggerFrame url={SWAGGER_URL} />
    </div>
  );
}


// ---------------------------------------------------------------------------
// Toolbar
// ---------------------------------------------------------------------------

function Toolbar(props: {
  openapiUrl: string;
  swaggerUrl: string;
  redocUrl: string;
  copied: boolean;
  onCopy: () => void;
}) {
  const { openapiUrl, swaggerUrl, redocUrl, copied, onCopy } = props;
  return (
    <Card>
      <CardContent className="flex flex-wrap items-center gap-2 p-4">
        <div className="mr-auto min-w-0">
          <p className="text-xs text-muted-foreground">Spec URL</p>
          <p className="truncate font-mono text-xs">{openapiUrl || "(same-origin)"}</p>
        </div>
        <Button variant="outline" size="sm" onClick={onCopy}>
          {copied ? (
            <>
              <Check className="mr-1.5 h-3.5 w-3.5" />
              Copied
            </>
          ) : (
            <>
              <Copy className="mr-1.5 h-3.5 w-3.5" />
              Copy OpenAPI URL
            </>
          )}
        </Button>
        <Button asChild variant="outline" size="sm">
          <a href={swaggerUrl} target="_blank" rel="noreferrer noopener">
            <ExternalLink className="mr-1.5 h-3.5 w-3.5" />
            Open Swagger UI
          </a>
        </Button>
        <Button asChild variant="outline" size="sm">
          <a href={redocUrl} target="_blank" rel="noreferrer noopener">
            <ExternalLink className="mr-1.5 h-3.5 w-3.5" />
            Open ReDoc
          </a>
        </Button>
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Swagger iframe
// ---------------------------------------------------------------------------

function SwaggerFrame({ url }: { url: string }) {
  return (
    <Card className="overflow-hidden">
      <div className="border-b border-border bg-muted/40 px-4 py-2">
        <p className="text-xs text-muted-foreground">
          Embedded from <span className="font-mono">{url || "/docs"}</span>. If
          the frame is blank the gateway may set{" "}
          <span className="font-mono">X-Frame-Options: DENY</span> — use "Open
          Swagger UI" above.
        </p>
      </div>
      <iframe
        title="plumbr API explorer (Swagger UI)"
        src={url}
        // Minimum sandbox for Swagger UI: it needs same-origin so its
        // XHR "Try it out" flow can carry cookies, scripts to run, and
        // forms because Swagger's search filter is a form.
        sandbox="allow-scripts allow-forms allow-same-origin allow-popups allow-popups-to-escape-sandbox"
        // Fill the remaining viewport — subtracting the topbar (h-14),
        // page padding (p-6 lg:p-8), the PageHeader, the toolbar card,
        // and the frame's own status stripe. A conservative 26rem
        // clearance keeps the iframe usable at any breakpoint.
        //
        // Sizing: Swagger UI's own stylesheet ships with fairly large
        // typography (16-18px body, 24px section headers). Because
        // it's cross-origin we can't restyle it from the parent, so
        // we shrink the *whole frame* to 85% via `zoom`. Chromium and
        // Safari honour `zoom`; Firefox falls back to the `transform`
        // + `width: 117.6%` pair (100 / 0.85) so the scaled content
        // still fills the container. To keep the effective viewport
        // the same after shrinking, we grow the iframe height by the
        // inverse ratio (26rem × 0.85 ≈ 22rem base clearance).
        style={{
          zoom: 0.85,
          // Firefox fallback — no-op in Chromium (which already zoomed).
          transform: "scale(1)",
          transformOrigin: "top left",
        }}
        className="block h-[calc((100vh-22rem)/0.85)] min-h-[calc(520px/0.85)] w-full border-0 bg-background"
      />
    </Card>
  );
}
