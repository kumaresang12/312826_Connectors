/**
 * Route: /grafana -- page 10.3 of the console (Batch C7.5).
 *
 * Grafana embed. The Grafana instance itself is external (not shipped
 * by the platform) so this page is purely a chrome + iframe wrapper.
 * The Grafana URL is read from `VITE_GRAFANA_URL` at build time; when
 * unset, the page shows a "not configured" empty state with a hint.
 *
 * Design mirrors `docs.tsx` (C6.2, API explorer iframe):
 *   - Small toolbar: copy URL to clipboard, "Open in new tab" fallback
 *     for tenants whose Grafana sets `X-Frame-Options: DENY`.
 *   - Full-height iframe sandboxed with the minimum Grafana needs
 *     (`allow-scripts allow-forms allow-same-origin allow-popups`).
 *
 * When the operator adds `VITE_GRAFANA_URL=https://grafana.example`
 * to the console's environment and rebuilds, the frame just works.
 */

import { createFileRoute } from "@tanstack/react-router";
import { Copy, ExternalLink, Check, Info, LineChart } from "lucide-react";
import { useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { toast } from "sonner";

// ---------------------------------------------------------------------------
// Build-time config
//
// We deliberately don't try to fall back to some "detected" URL --
// Grafana embedding is opt-in per deployment and a wrong guess would
// silently point at the wrong dashboards.
// ---------------------------------------------------------------------------

const GRAFANA_URL: string = (
  (import.meta.env.VITE_GRAFANA_URL as string | undefined) ?? ""
).replace(/\/+$/, "");

export const Route = createFileRoute("/grafana")({
  head: () => ({
    meta: [
      { title: "Grafana \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Embedded Grafana dashboards. Configure VITE_GRAFANA_URL to enable.",
      },
    ],
  }),
  component: GrafanaPage,
});


function GrafanaPage() {
  const [copied, setCopied] = useState(false);

  const copyUrl = async () => {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard) {
        await navigator.clipboard.writeText(GRAFANA_URL);
        setCopied(true);
        toast.success("Grafana URL copied to clipboard");
        window.setTimeout(() => setCopied(false), 1600);
      } else {
        toast.info(GRAFANA_URL, {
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
        eyebrow="Observability"
        title="Grafana"
        description="Embedded Grafana dashboards. The instance is external to plumbr; set VITE_GRAFANA_URL to enable this page."
      />

      {GRAFANA_URL.length === 0 ? (
        <NotConfigured />
      ) : (
        <>
          <Toolbar
            url={GRAFANA_URL}
            copied={copied}
            onCopy={copyUrl}
          />
          <GrafanaFrame url={GRAFANA_URL} />
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Not-configured empty state
// ---------------------------------------------------------------------------

function NotConfigured() {
  return (
    <Alert>
      <Info className="h-4 w-4" />
      <AlertTitle>Grafana URL not configured</AlertTitle>
      <AlertDescription className="space-y-2">
        <p>
          Set{" "}
          <span className="font-mono">VITE_GRAFANA_URL</span> at build time
          (or in <span className="font-mono">.env.local</span> for dev) to
          the base URL of your Grafana instance, then reload. The page will
          embed <span className="font-mono">/</span> on that origin so the
          operator lands on Grafana's home page and can pick a dashboard.
        </p>
        <p className="text-xs text-muted-foreground">
          Grafana is external to plumbr &mdash; the platform does not ship one.
          See <span className="font-mono">docs/web-console/UI.md</span> row 10.3.
        </p>
      </AlertDescription>
    </Alert>
  );
}

// ---------------------------------------------------------------------------
// Toolbar
// ---------------------------------------------------------------------------

function Toolbar(props: {
  url: string;
  copied: boolean;
  onCopy: () => void;
}) {
  const { url, copied, onCopy } = props;
  return (
    <Card>
      <CardContent className="flex flex-wrap items-center gap-2 p-4">
        <div className="mr-auto min-w-0">
          <p className="text-xs text-muted-foreground">Grafana URL</p>
          <p className="truncate font-mono text-xs">{url}</p>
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
              Copy URL
            </>
          )}
        </Button>
        <Button asChild variant="outline" size="sm">
          <a href={url} target="_blank" rel="noreferrer noopener">
            <ExternalLink className="mr-1.5 h-3.5 w-3.5" />
            Open in new tab
          </a>
        </Button>
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Grafana iframe
// ---------------------------------------------------------------------------

function GrafanaFrame({ url }: { url: string }) {
  return (
    <Card className="overflow-hidden">
      <div className="border-b border-border bg-muted/40 px-4 py-2">
        <p className="flex items-center gap-2 text-xs text-muted-foreground">
          <LineChart className="h-3.5 w-3.5" />
          Embedded from <span className="font-mono">{url}</span>. If the
          frame is blank, the Grafana server likely sets{" "}
          <span className="font-mono">X-Frame-Options: DENY</span> &mdash; use
          "Open in new tab" above.
        </p>
      </div>
      <iframe
        title="plumbr Grafana dashboards"
        src={url}
        // Minimum sandbox: scripts + same-origin so Grafana's XHR works,
        // forms because Grafana's search + editor are forms, popups so
        // "Open dashboard in new tab" from within the frame works too.
        sandbox="allow-scripts allow-forms allow-same-origin allow-popups allow-popups-to-escape-sandbox"
        className="block h-[calc(100vh-22rem)] min-h-[520px] w-full border-0 bg-background"
      />
    </Card>
  );
}
