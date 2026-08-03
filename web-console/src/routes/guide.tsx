/**
 * User guide — the "when a client arrives, what do they do?" page.
 *
 * A self-contained, in-console walkthrough of the whole plumbr lifecycle:
 * the mental model (connector → connection → capability → run → ingestion →
 * MCP), a numbered getting-started path with deep links to the pages that do
 * each step, the three ways to call a connector (console / REST / MCP) with
 * copy-pasteable examples, and a governance overview. Hand-written JSX (no
 * markdown renderer is installed) using the shared PageHeader + Card shell.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  Activity,
  ArrowRight,
  Bot,
  Boxes,
  Compass,
  Database,
  ExternalLink,
  FileCode,
  KeyRound,
  Network,
  PlayCircle,
  Plug,
  ScrollText,
  ShieldCheck,
  Terminal,
  Workflow,
} from "lucide-react";
import type { ComponentType } from "react";

import { PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";

export const Route = createFileRoute("/guide")({
  head: () => ({
    meta: [
      { title: "User guide \u00b7 plumbr" },
      {
        name: "description",
        content:
          "How to use plumbr end-to-end: pick a connector, create a connection, run capabilities, ingest at scale, and call everything from the console, the REST API, or MCP.",
      },
    ],
  }),
  component: GuidePage,
});

function GuidePage() {
  return (
    <div className="mx-auto max-w-7xl space-y-8 p-6 lg:p-8">
      <PageHeader
        eyebrow="Getting started"
        title="User guide"
        description="Everything a new tenant needs — from picking a connector to calling it durably from an AI agent. Follow the steps top to bottom the first time; use it as a reference after."
        actions={
          <Button asChild variant="outline" size="sm">
            <Link to="/connectors">
              Browse connectors
              <ArrowRight className="ml-1.5 h-3.5 w-3.5" />
            </Link>
          </Button>
        }
      />

      <MentalModel />
      <Concepts />
      <Journey />
      <CallMethods />
      <Governance />
      <NextSteps />
    </div>
  );
}

// ---------------------------------------------------------------------------
// 1. Mental model
// ---------------------------------------------------------------------------

function MentalModel() {
  const chain = [
    { label: "Connector", hint: "a published package (e.g. AWS S3)", icon: Boxes },
    { label: "Connection", hint: "your credentials + config", icon: Plug },
    { label: "Capability", hint: "an action (list, sync, get)", icon: PlayCircle },
    { label: "Run", hint: "one governed execution", icon: Activity },
    { label: "Memory", hint: "searchable, cited data", icon: Database },
  ];
  return (
    <section className="space-y-4">
      <SectionTitle
        icon={Compass}
        title="The mental model"
        subtitle="Five nouns describe the entire platform. Everything below is just these, in order."
      />
      <Card className="border-border/60">
        <CardContent className="flex flex-wrap items-stretch gap-3 p-6">
          {chain.map((node, i) => (
            <div key={node.label} className="flex items-stretch gap-3">
              <div className="flex min-w-[9.5rem] flex-col rounded-lg border border-border/60 bg-muted/30 p-3">
                <div className="flex items-center gap-2">
                  <node.icon className="h-4 w-4 text-brand" />
                  <span className="font-medium">{node.label}</span>
                </div>
                <span className="mt-1 text-xs text-muted-foreground">{node.hint}</span>
              </div>
              {i < chain.length - 1 && (
                <ArrowRight className="my-auto h-4 w-4 shrink-0 text-muted-foreground" />
              )}
            </div>
          ))}
        </CardContent>
      </Card>
      <p className="text-sm text-muted-foreground">
        You <span className="text-foreground">install a connector</span>, add a{" "}
        <span className="text-foreground">connection</span> with your own credentials, then{" "}
        <span className="text-foreground">run its capabilities</span> — either once, on a schedule,
        or on demand from an agent. Bulk data is streamed into{" "}
        <span className="text-foreground">Enterprise Memory</span> so it comes back as cited,
        access-controlled search results. Every run is governed, audited, and resumable.
      </p>
    </section>
  );
}

// ---------------------------------------------------------------------------
// 2. Core concepts
// ---------------------------------------------------------------------------

function Concepts() {
  const items: { title: string; icon: IconType; body: string }[] = [
    {
      title: "Connector",
      icon: Boxes,
      body: "A published, versioned package that speaks to one system (AWS S3, GitHub, ServiceNow, SharePoint…). It declares the capabilities and the config schema it needs.",
    },
    {
      title: "Connection",
      icon: Plug,
      body: "Your instance of a connector: the config values plus references to secrets. Credentials never live in plaintext — they are stored in Vault and referenced by a vault:// URI.",
    },
    {
      title: "Capability",
      icon: PlayCircle,
      body: "A single action a connector exposes — list_objects, sync_objects, get_repo, list_commits, and so on. Read capabilities are what you expose to agents first.",
    },
    {
      title: "Run",
      icon: Activity,
      body: "One execution of a capability against a connection. It is policy-checked, rate-limited, deadline-bounded, retried on transient failure, and dead-lettered on terminal failure.",
    },
    {
      title: "Ingestion corpus",
      icon: Database,
      body: "A connector's bulk data stream (e.g. S3 objects) mapped into Enterprise Memory. Runs durably on Temporal: a backfill survives a crash and resumes from the last page cursor.",
    },
    {
      title: "MCP tool",
      icon: Bot,
      body: "A connection surfaced to AI agents over the Model Context Protocol. Agents discover it, pick the right account via a connection handle, and call it — all whitelist-first and audited.",
    },
    {
      title: "Secrets & Vault",
      icon: KeyRound,
      body: "Credentials are brokered through Vault. Workers resolve vault:// references at run time with just-in-time access — the framework never passes your tokens through to a caller.",
    },
    {
      title: "Governance",
      icon: ShieldCheck,
      body: "RBAC, DLP scanning, data-residency rules, human approvals, and a full audit log wrap every run so terabyte-scale ingestion stays compliant.",
    },
  ];
  return (
    <section className="space-y-4">
      <SectionTitle
        icon={FileCode}
        title="Core concepts"
        subtitle="The vocabulary you'll see across the console."
      />
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {items.map((it) => (
          <Card key={it.title} className="border-border/60">
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-base">
                <it.icon className="h-4 w-4 text-brand" />
                {it.title}
              </CardTitle>
            </CardHeader>
            <CardContent>
              <p className="text-sm text-muted-foreground">{it.body}</p>
            </CardContent>
          </Card>
        ))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// 3. Getting-started journey
// ---------------------------------------------------------------------------

function Journey() {
  return (
    <section className="space-y-4">
      <SectionTitle
        icon={Workflow}
        title="Your first connection, step by step"
        subtitle="Each step links to the page that does it. A typical first run takes a few minutes."
      />
      <div className="space-y-4">
        <Step
          n={1}
          title="Browse the catalog and pick a connector"
          to="/connectors"
          cta="Open Connectors"
        >
          Every published connector is browsable before you install. Open a card to see its
          capabilities, the config schema it needs, and which credentials to prepare. Start with a{" "}
          <span className="text-foreground">read-only</span> connector (S3, GitHub, ServiceNow,
          SharePoint) for your first run.
        </Step>

        <Step
          n={2}
          title="Create a connection with your credentials"
          to="/connections/new"
          cta="New connection"
        >
          The wizard renders a form from the connector's schema. Fill in the config (region, bucket,
          instance URL…) and paste secrets (access keys, client secrets, tokens). Secrets are written
          to <span className="text-foreground">Vault</span> and stored only as{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">vault://</code>{" "}
          references — never in the database. Save, and the connection appears under{" "}
          <DocLink to="/connections">Connections</DocLink>.
        </Step>

        <Step
          n={3}
          title="Run a capability and watch it execute"
          to="/runs"
          cta="View Runs"
        >
          From a connection you can run a capability on demand. Each run is validated, planned, and
          executed under a hard deadline, then shows up on the{" "}
          <DocLink to="/runs">Runs</DocLink> page with its status, record counts, and result.
          Transient failures retry automatically; terminal ones land in the{" "}
          <DocLink to="/dlq">DLQ</DocLink> for replay.
        </Step>

        <Step
          n={4}
          title="Ingest at scale — connect once, stay fresh"
          to="/runs"
          cta="See ingestion runs"
          badge="durable"
        >
          For bulk data, a connector's ingestion corpus streams into Enterprise Memory on{" "}
          <span className="text-foreground">Temporal</span>. The first fire is a full backfill; after
          that a schedule runs periodic deltas that resume from the last cursor — so a corpus stays
          fresh with no babysitting. A worker crash mid-backfill resumes exactly where it left off.
          New connections are picked up automatically, no restart required.
        </Step>

        <Step
          n={5}
          title="Expose it to AI agents over MCP"
          to="/mcp-servers"
          cta="Open MCP servers"
          badge="whitelist-first"
        >
          Whitelist a connection's read capabilities and they become{" "}
          <span className="text-foreground">MCP tools</span>. Agents call{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">tools/list</code> to
          discover them and <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">tools/call</code>{" "}
          to invoke — passing a <span className="text-foreground">connection handle</span> to pick the
          right account. Every invocation is tenant-scoped and audited. See it on the{" "}
          <DocLink to="/mcp/invocations">Invocations</DocLink> feed.
        </Step>

        <Step
          n={6}
          title="Observe and govern everything"
          to="/lineage"
          cta="Open Lineage"
        >
          Follow data end-to-end via <DocLink to="/lineage">Lineage</DocLink> and{" "}
          <DocLink to="/traces">Traces</DocLink>, watch{" "}
          <DocLink to="/alerts">Alerts</DocLink>, and review the{" "}
          <DocLink to="/audit">Audit</DocLink> log. Security controls (RBAC, DLP, residency,
          approvals) apply to every run automatically.
        </Step>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// 4. Three ways to call everything
// ---------------------------------------------------------------------------

function CallMethods() {
  return (
    <section className="space-y-4">
      <SectionTitle
        icon={Terminal}
        title="Three ways to call a connector"
        subtitle="Use whichever fits — the same governed run path sits behind all three."
      />
      <div className="grid gap-4 lg:grid-cols-3">
        {/* Console */}
        <Card className="border-border/60">
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <PlayCircle className="h-4 w-4 text-brand" />
              1 · Console
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm text-muted-foreground">
            <p>
              The no-code path. Open a connection, choose a capability, fill inputs, and run. Best for
              trying a connector, one-off pulls, and debugging.
            </p>
            <Button asChild variant="outline" size="sm">
              <Link to="/connections">
                Go to Connections
                <ArrowRight className="ml-1.5 h-3.5 w-3.5" />
              </Link>
            </Button>
          </CardContent>
        </Card>

        {/* REST */}
        <Card className="border-border/60">
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <FileCode className="h-4 w-4 text-brand" />
              2 · REST API
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm text-muted-foreground">
            <p>
              The programmatic path for your own services. Every endpoint the console uses is
              documented and executable in the API explorer.
            </p>
            <CodeBlock
              label="List your connections"
              code={`curl -H "Authorization: Bearer $TOKEN" \\
  https://<gateway>/v1/connectors?state=active`}
            />
            <Button asChild variant="outline" size="sm">
              <Link to="/docs">
                Open API explorer
                <ExternalLink className="ml-1.5 h-3.5 w-3.5" />
              </Link>
            </Button>
          </CardContent>
        </Card>

        {/* MCP */}
        <Card className="border-border/60">
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <Bot className="h-4 w-4 text-brand" />
              3 · MCP (agents)
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm text-muted-foreground">
            <p>
              The agent path. An LLM discovers whitelisted tools and calls one, naming the{" "}
              <span className="text-foreground">connection handle</span> to target the right account.
            </p>
            <CodeBlock
              label="tools/call"
              code={`{
  "method": "tools/call",
  "params": {
    "name": "aws-s3.list_objects",
    "arguments": {
      "connection": "cxn_prod_s3",
      "prefix": "ingest/"
    }
  }
}`}
            />
            <Button asChild variant="outline" size="sm">
              <Link to="/mcp-servers">
                Go to MCP servers
                <ArrowRight className="ml-1.5 h-3.5 w-3.5" />
              </Link>
            </Button>
          </CardContent>
        </Card>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// 5. Governance overview
// ---------------------------------------------------------------------------

function Governance() {
  const controls: { title: string; to: LinkTarget; icon: IconType; body: string }[] = [
    { title: "Secrets", to: "/secrets", icon: KeyRound, body: "Vault-brokered, JIT-resolved credentials — never passed through to callers." },
    { title: "RBAC", to: "/rbac", icon: ShieldCheck, body: "Roles and bindings decide who can create connections and run capabilities." },
    { title: "DLP & residency", to: "/dlp/policies", icon: ShieldCheck, body: "Ingested content is scanned and classified; residency rules keep data in-region." },
    { title: "Audit", to: "/audit", icon: ScrollText, body: "Every run, resolution, and MCP call is recorded for compliance review." },
  ];
  return (
    <section className="space-y-4">
      <SectionTitle
        icon={ShieldCheck}
        title="Built-in governance"
        subtitle="You don't wire these up — they apply to every run by default."
      />
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {controls.map((c) => (
          <Link
            key={c.title}
            to={c.to}
            className="group rounded-xl border border-border/60 bg-card p-4 transition-colors hover:border-brand/40"
          >
            <div className="flex items-center gap-2">
              <c.icon className="h-4 w-4 text-brand" />
              <span className="font-medium">{c.title}</span>
              <ArrowRight className="ml-auto h-3.5 w-3.5 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100" />
            </div>
            <p className="mt-2 text-sm text-muted-foreground">{c.body}</p>
          </Link>
        ))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// 6. Next steps
// ---------------------------------------------------------------------------

function NextSteps() {
  return (
    <section className="space-y-4">
      <Separator />
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="space-y-1">
          <h3 className="font-display text-xl font-medium">Ready to start?</h3>
          <p className="text-sm text-muted-foreground">
            Pick a connector and create your first connection — it takes a few minutes.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button asChild>
            <Link to="/connectors">
              <Boxes className="mr-1.5 h-4 w-4" />
              Browse connectors
            </Link>
          </Button>
          <Button asChild variant="outline">
            <Link to="/connections/new">
              <Plug className="mr-1.5 h-4 w-4" />
              New connection
            </Link>
          </Button>
          <Button asChild variant="outline">
            <Link to="/docs">
              <FileCode className="mr-1.5 h-4 w-4" />
              API explorer
            </Link>
          </Button>
        </div>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Shared building blocks
// ---------------------------------------------------------------------------

type IconType = ComponentType<{ className?: string }>;
// A route path the console knows about. Kept loose so this reference page can
// link anywhere without fighting the generated route union.
type LinkTarget = string;

function SectionTitle(props: { icon: IconType; title: string; subtitle: string }) {
  const { icon: Icon, title, subtitle } = props;
  return (
    <div className="space-y-1">
      <h2 className="flex items-center gap-2 font-display text-2xl font-medium">
        <Icon className="h-5 w-5 text-brand" />
        {title}
      </h2>
      <p className="text-sm text-muted-foreground">{subtitle}</p>
    </div>
  );
}

function Step(props: {
  n: number;
  title: string;
  to: LinkTarget;
  cta: string;
  badge?: string;
  children: React.ReactNode;
}) {
  const { n, title, to, cta, badge, children } = props;
  return (
    <Card className="border-border/60">
      <CardContent className="flex flex-col gap-4 p-5 sm:flex-row sm:items-start">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-brand/10 font-display text-lg font-medium text-brand">
          {n}
        </div>
        <div className="min-w-0 flex-1 space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-medium">{title}</h3>
            {badge && (
              <Badge variant="secondary" className="text-[10px] uppercase tracking-wide">
                {badge}
              </Badge>
            )}
          </div>
          <p className="text-sm text-muted-foreground">{children}</p>
        </div>
        <Button asChild variant="outline" size="sm" className="shrink-0">
          <Link to={to}>
            {cta}
            <ArrowRight className="ml-1.5 h-3.5 w-3.5" />
          </Link>
        </Button>
      </CardContent>
    </Card>
  );
}

// A styled inline link. `to` is intentionally widened to `string` so this
// reference page can point at any console route without fighting the
// generated route union (matches how the sidebar links via a string url).
function DocLink({ to, children }: { to: LinkTarget; children: React.ReactNode }) {
  return (
    <Link to={to} className="text-brand underline-offset-4 hover:underline">
      {children}
    </Link>
  );
}

function CodeBlock({ label, code }: { label: string; code: string }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border/60 bg-muted/40">
      <div className="border-b border-border/60 px-3 py-1.5 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
        {label}
      </div>
      <pre className="overflow-x-auto p-3 text-xs leading-relaxed">
        <code className="font-mono text-foreground">{code}</code>
      </pre>
    </div>
  );
}
