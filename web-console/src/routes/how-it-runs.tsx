/**
 * How it runs — the "what is wired, and how does each piece execute?" page.
 *
 * A reference for the connections that exist today (GitHub, AWS S3,
 * ServiceNow) and *how* each one runs: the two orchestration lanes
 * (Kafka action lane vs. Temporal ingestion lane), a per-connector
 * capability/corpus table, and a worked end-to-end example of the S3
 * ingestion (which runs durably on Temporal). Hand-written JSX using the
 * shared PageHeader + Card + Table shell — mirrors routes/guide.tsx.
 *
 * The data below is a documented snapshot of the live acme-eu tenant
 * (verified against the control plane's /v1/connectors, package version,
 * and /v1/ingestion/corpora surfaces). If connectors change, refresh
 * these arrays.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  ArrowRight,
  Ban,
  Boxes,
  Building2,
  Cloud,
  Database,
  Fingerprint,
  GitBranch,
  KeyRound,
  Layers,
  Lock,
  Network,
  PlayCircle,
  Plug,
  Repeat,
  Server,
  ServerCog,
  ShieldCheck,
  Terminal,
  UserCheck,
  Workflow,
  Zap,
} from "lucide-react";
import type { ComponentType } from "react";

import { PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

export const Route = createFileRoute("/how-it-runs")({
  head: () => ({
    meta: [
      { title: "How it runs \u00b7 plumbr" },
      {
        name: "description",
        content:
          "How the live connectors and connections run: the Kafka action lane, the Temporal ingestion lane, and a per-connector breakdown of GitHub, AWS S3, and ServiceNow.",
      },
    ],
  }),
  component: HowItRunsPage,
});

type IconType = ComponentType<{ className?: string }>;

// ---------------------------------------------------------------------------
// Snapshot data (acme-eu tenant, verified against the control plane)
// ---------------------------------------------------------------------------

interface ConnectionRow {
  name: string;
  connector: string;
  version: string;
  tenant: string;
  state: string;
}

const CONNECTIONS: ConnectionRow[] = [
  {
    name: "Acme EU GitHub (octocat/hello-world)",
    connector: "github",
    version: "0.2.0",
    tenant: "acme-eu",
    state: "active",
  },
  {
    name: "Acme EU GitHub (private karthikrajkumar/bmad-x)",
    connector: "github",
    version: "0.2.0",
    tenant: "acme-eu",
    state: "active",
  },
  {
    name: "Acme EU S3 (accenture bucket)",
    connector: "aws-s3",
    version: "0.1.0",
    tenant: "acme-eu",
    state: "active",
  },
  {
    name: "Acme EU ServiceNow (dev340723)",
    connector: "servicenow",
    version: "0.2.0",
    tenant: "acme-eu",
    state: "active",
  },
];

interface ConnectorRow {
  icon: IconType;
  name: string;
  pkg: string;
  actions: string[];
  corpus: string | null;
  corpusCapability: string | null;
  orchestrators: ("Kafka" | "Temporal")[];
  auth: string;
  //: A representative capability used in the REST/MCP invocation examples.
  sampleCapability: string;
}

const CONNECTORS: ConnectorRow[] = [
  {
    icon: GitBranch,
    name: "GitHub",
    pkg: "github@0.2.0",
    actions: [
      "list_issues",
      "list_pull_requests",
      "list_commits",
      "get_issue",
      "get_repo",
    ],
    corpus: null,
    corpusCapability: null,
    orchestrators: ["Kafka"],
    auth: "Personal access token (PAT) resolved from Vault",
    sampleCapability: "get_repo",
  },
  {
    icon: Cloud,
    name: "AWS S3",
    pkg: "aws-s3@0.1.0",
    actions: ["list_objects", "get_object"],
    corpus: "objects",
    corpusCapability: "sync_objects",
    orchestrators: ["Kafka", "Temporal"],
    auth: "STS-assumed IAM role (no static keys)",
    sampleCapability: "list_objects",
  },
  {
    icon: ServerCog,
    name: "ServiceNow",
    pkg: "servicenow@0.2.0",
    actions: ["list_incidents", "list_changes", "get_record"],
    corpus: "kb_knowledge",
    corpusCapability: "sync_kb",
    orchestrators: ["Kafka", "Temporal"],
    auth: "Basic auth / OAuth2 resolved from Vault",
    sampleCapability: "list_incidents",
  },
];

// Which connections actually run on each lane. Every connection runs on the
// Kafka action lane (all connectors expose actions); only the two with an
// ingestion corpus (S3, ServiceNow) also run on the Temporal lane. GitHub is
// action-only, so it appears on Kafka but not Temporal.
interface LaneConnection {
  name: string;
  hint: string;
}

const KAFKA_CONNECTIONS: LaneConnection[] = [
  { name: "Acme EU GitHub (octocat/hello-world)", hint: "github" },
  { name: "Acme EU GitHub (private karthikrajkumar/bmad-x)", hint: "github" },
  { name: "Acme EU S3 (accenture bucket)", hint: "aws-s3" },
  { name: "Acme EU ServiceNow (dev340723)", hint: "servicenow" },
];

const TEMPORAL_CONNECTIONS: LaneConnection[] = [
  { name: "Acme EU S3 (accenture bucket)", hint: "objects corpus" },
  { name: "Acme EU ServiceNow (dev340723)", hint: "kb_knowledge corpus" },
];

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

function HowItRunsPage() {
  return (
    <div className="mx-auto max-w-7xl space-y-8 p-6 lg:p-8">
      <PageHeader
        eyebrow="Reference"
        title="How it runs"
        description="What's wired today and how each connection executes — the two orchestration lanes, a per-connector breakdown, and the S3 ingestion end to end. Snapshot of the acme-eu tenant."
        actions={
          <Button asChild variant="outline" size="sm">
            <Link to="/connections">
              Open Connections
              <ArrowRight className="ml-1.5 h-3.5 w-3.5" />
            </Link>
          </Button>
        }
      />

      <Lanes />
      <Authorization />
      <ConnectionsTable />
      <ConnectorsTable />
      <S3Walkthrough />
      <Footer />
    </div>
  );
}

// ---------------------------------------------------------------------------
// 1. The two orchestration lanes
// ---------------------------------------------------------------------------

function Lanes() {
  return (
    <section className="space-y-4">
      <SectionTitle
        icon={Workflow}
        title="Two orchestration lanes"
        subtitle="Every connection runs on one or both of these. Which lane fires depends on what you ask for — an action, or a bulk ingestion."
      />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card className="border-border/60">
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <Zap className="h-4 w-4 text-brand" />
              Action lane · Kafka
              <Badge variant="secondary" className="text-[10px] uppercase tracking-wide">
                on-demand
              </Badge>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm text-muted-foreground">
            <p>
              Runs a single capability once — the console "Run", a schedule tick,
              a REST call, or an MCP <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">tools/call</code>.
              Fast, request-shaped work (list a page, fetch one record).
            </p>
            <FlowChips
              steps={[
                "Console / REST / MCP",
                "Control plane",
                "Kafka cf.runs",
                "Runtime worker",
                "Kafka cf.results",
                "Run recorded",
              ]}
            />
            <p className="text-xs">
              Transient failures retry; terminal ones land in{" "}
              <DocLink to="/dlq">the DLQ</DocLink> for replay.
            </p>
            <LaneList label="Connections on this lane (all 4)" items={KAFKA_CONNECTIONS} />
          </CardContent>
        </Card>

        <Card className="border-border/60">
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <Repeat className="h-4 w-4 text-brand" />
              Ingestion lane · Temporal
              <Badge variant="secondary" className="text-[10px] uppercase tracking-wide">
                durable
              </Badge>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm text-muted-foreground">
            <p>
              Streams a connector's bulk <span className="text-foreground">corpus</span> into
              Enterprise Memory. Runs as a <span className="text-foreground">Temporal workflow</span>{" "}
              so a multi-hour backfill survives a crash and resumes from the last page cursor.
            </p>
            <FlowChips
              steps={[
                "Trigger / schedule",
                "Control plane",
                "Ingestion worker",
                "Temporal workflow",
                "Batch capability (sync_*)",
                "Chunk → Memory",
              ]}
            />
            <p className="text-xs">
              First fire is a full backfill; later fires are deltas that resume from the cursor.
              Only connectors that declare a corpus use this lane.
            </p>
            <LaneList label="Connections on this lane (2)" items={TEMPORAL_CONNECTIONS} />
          </CardContent>
        </Card>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// 2. Authorization & tenant isolation
// ---------------------------------------------------------------------------

interface ClaimRow {
  claim: string;
  example: string;
  purpose: string;
}

const TOKEN_CLAIMS: ClaimRow[] = [
  { claim: "iss", example: "https://kc.acme.com/realms/acme", purpose: "Issuer — must match our configured realm" },
  { claim: "aud", example: "cf-mcp", purpose: "Audience — the token must be minted for us" },
  { claim: "cf_tenant", example: "acme-eu", purpose: "The isolation key — maps the caller to our tenant row" },
  { claim: "scope", example: "mcp:call:aws-s3__*", purpose: "Which capabilities the caller may invoke" },
  { claim: "sub", example: "f81d4fae-…", purpose: "Stable subject id, recorded on every run for audit" },
];

const GUARANTEES: { icon: IconType; title: string; body: string }[] = [
  {
    icon: Building2,
    title: "Tenant binding",
    body: "A connection handle resolves only within the caller's tenant. A handle from another tenant simply doesn't resolve → CONNECTION_NOT_FOUND (no existence oracle).",
  },
  {
    icon: Ban,
    title: "No credential passthrough",
    body: "The caller's token is proof of identity — never the credential used against S3/GitHub. An agent cannot smuggle its token in as a secret; the MCP edge strips it.",
  },
  {
    icon: Lock,
    title: "Server-side, not honor-system",
    body: "In keycloak mode the verified principal is authoritative. A spoofed browser identity is ignored and a mismatched X-Tenant-Id header is rejected with 403 tenant_mismatch.",
  },
  {
    icon: ShieldCheck,
    title: "Scope + handle both required",
    body: "The scope says which capability; the handle says which account. Both must pass, and a connection that isn't MCP-exposed isn't callable even if its handle resolves.",
  },
];

function Authorization() {
  return (
    <section className="space-y-4">
      <SectionTitle
        icon={ShieldCheck}
        title="Authorization & tenant isolation"
        subtitle="How a caller from any module — REST, MCP, or the console — is authenticated, and how the framework knows to hand back that tenant's connections and no one else's."
      />

      {/* The boundary */}
      <Card className="border-border/60">
        <CardContent className="space-y-4 p-6">
          <p className="text-sm text-muted-foreground">
            There are <span className="text-foreground">two identity domains</span> that meet at
            exactly one place. An external <span className="text-foreground">identity provider</span>{" "}
            (e.g. Keycloak) owns <span className="text-foreground">users and tenants</span>; our
            framework owns <span className="text-foreground">connections, credentials, and
            execution</span>. The caller's token proves <em>who</em> they are and{" "}
            <em>which tenant</em> they act for — and from the auth edge inward,{" "}
            <span className="text-foreground">everything is keyed by <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">tenant_id</code></span>, never by user.
          </p>
          <FlowChips
            steps={[
              "Caller + token",
              "Auth edge verifies",
              "VerifiedPrincipal (tenant, subject, scopes)",
              "tenant-scoped resources",
              "Vault (creds, per run)",
            ]}
          />
          <p className="text-xs text-muted-foreground">
            The token is turned into a <code className="rounded bg-muted px-1 py-0.5 font-mono">VerifiedPrincipal</code>{" "}
            once, at the edge. Every query, run, secret path, and audit row downstream carries that
            one tenant id — so isolation is a property of the data model, not a check each module has
            to remember.
          </p>
        </CardContent>
      </Card>

      {/* Two ways to present identity */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card className="border-border/60">
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <UserCheck className="h-4 w-4 text-brand" />
              Users &amp; agents · OIDC JWT
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-sm text-muted-foreground">
            <p>
              A person, the console, or an AI agent presents{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">Authorization: Bearer &lt;jwt&gt;</code>.
              We verify it against the realm's JWKS (checking{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">iss</code>/
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">aud</code>/
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">exp</code>) and read
              the tenant from the <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">cf_tenant</code> claim.
            </p>
          </CardContent>
        </Card>
        <Card className="border-border/60">
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <Fingerprint className="h-4 w-4 text-brand" />
              Machine callers · PAT
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-sm text-muted-foreground">
            <p>
              A backend service or another module presents a personal access token —{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">Authorization: Bearer cfp_…</code>.
              It's hashed and resolved against the PAT store (expiry, revocation, and tenant checks)
              into the <span className="text-foreground">same</span>{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">VerifiedPrincipal</code>{" "}
              shape — so everything downstream is identical.
            </p>
          </CardContent>
        </Card>
      </div>

      {/* Token claims */}
      <Card className="border-border/60">
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="pl-4">Claim</TableHead>
                <TableHead>Example</TableHead>
                <TableHead className="pr-4">Why we need it</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {TOKEN_CLAIMS.map((c) => (
                <TableRow key={c.claim}>
                  <TableCell className="pl-4">
                    <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs">{c.claim}</code>
                  </TableCell>
                  <TableCell className="font-mono text-[11px] text-muted-foreground">
                    {c.example}
                  </TableCell>
                  <TableCell className="pr-4 text-sm text-muted-foreground">{c.purpose}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {/* How the right tenant's connection is selected */}
      <Card className="border-border/60">
        <CardHeader className="pb-2">
          <CardTitle className="text-base">
            How the right tenant's connection is selected — a call, step by step
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <ol className="space-y-2.5">
            <SelectStep n={1}>
              The edge (<code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">northbound-mcp</code>{" "}
              for agents, in-process middleware for REST) <span className="text-foreground">verifies the token</span>{" "}
              and resolves it to a principal — including{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">tenant = acme-eu</code>.
            </SelectStep>
            <SelectStep n={2}>
              It <span className="text-foreground">checks the scope</span>{" "}
              (<code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">mcp:call:&lt;connector&gt;__&lt;capability&gt;</code>)
              against the requested tool.
            </SelectStep>
            <SelectStep n={3}>
              It <span className="text-foreground">strips the <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">connection</code> handle</span>{" "}
              from the arguments — the handle selects an account but never reaches the connector.
            </SelectStep>
            <SelectStep n={4}>
              It lists connections <span className="text-foreground">for that tenant only</span> and
              resolves the <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">cxn_…</code>{" "}
              handle to a concrete instance UUID. A handle from a different tenant is not found here —
              so cross-tenant access can't even be expressed.
            </SelectStep>
            <SelectStep n={5}>
              It forwards to{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">POST /v1/connectors/&#123;uuid&#125;:execute</code>{" "}
              with the tenant stamped on the run. The worker resolves the connection's{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">vault://</code> refs and
              mints <span className="text-foreground">short-lived credentials</span> (e.g. S3{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">sts:AssumeRole</code>) — the caller never sees them.
            </SelectStep>
          </ol>
          <div className="rounded-lg border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground">
            <span className="font-medium text-foreground">The chain that isolates tenants:</span>{" "}
            token → <code className="rounded bg-muted px-1 py-0.5 font-mono">cf_tenant</code> claim →
            connection instance (looked up within that tenant) →{" "}
            <code className="rounded bg-muted px-1 py-0.5 font-mono">vault://</code> ref → short-lived
            credential. A caller acting for <code className="rounded bg-muted px-1 py-0.5 font-mono">acme-eu</code>{" "}
            can only ever resolve <code className="rounded bg-muted px-1 py-0.5 font-mono">acme-eu</code>{" "}
            connections; a <code className="rounded bg-muted px-1 py-0.5 font-mono">cxn_…</code> handle
            from another tenant returns <code className="rounded bg-muted px-1 py-0.5 font-mono">CONNECTION_NOT_FOUND</code>.
          </div>
        </CardContent>
      </Card>

      {/* Guarantees */}
      <div className="grid gap-4 sm:grid-cols-2">
        {GUARANTEES.map((g) => (
          <div key={g.title} className="rounded-xl border border-border/60 bg-card p-4">
            <div className="flex items-center gap-2">
              <g.icon className="h-4 w-4 text-brand" />
              <span className="font-medium">{g.title}</span>
            </div>
            <p className="mt-1.5 text-sm text-muted-foreground">{g.body}</p>
          </div>
        ))}
      </div>

      <p className="text-sm text-muted-foreground">
        In local <span className="text-foreground">dev mode</span> these checks are intentionally
        permissive (no token required) so the stack and tests run frictionlessly. Flip{" "}
        <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">auth_mode=keycloak</code> and
        the full verification, tenant auto-scoping, and RBAC gating turn on — the same code path this
        console currently runs under.
      </p>
    </section>
  );
}

// ---------------------------------------------------------------------------
// 3. Live connections table
// ---------------------------------------------------------------------------

function ConnectionsTable() {
  return (
    <section className="space-y-4">
      <SectionTitle
        icon={Plug}
        title="Live connections"
        subtitle="The connection instances configured for this tenant today."
      />
      <Card className="border-border/60">
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="pl-4">Connection</TableHead>
                <TableHead>Connector</TableHead>
                <TableHead>Version</TableHead>
                <TableHead>Tenant</TableHead>
                <TableHead className="pr-4">State</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {CONNECTIONS.map((c) => (
                <TableRow key={c.name}>
                  <TableCell className="pl-4 font-medium text-foreground">{c.name}</TableCell>
                  <TableCell>
                    <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs">
                      {c.connector}
                    </code>
                  </TableCell>
                  <TableCell className="font-mono text-xs">{c.version}</TableCell>
                  <TableCell className="text-muted-foreground">{c.tenant}</TableCell>
                  <TableCell className="pr-4">
                    <span className="inline-flex items-center gap-1.5">
                      <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                      <span className="text-sm capitalize">{c.state}</span>
                    </span>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
      <p className="text-sm text-muted-foreground">
        Two GitHub connections (a public and a private repo) share one connector package — a
        connector is installed once and reused across many connections, each with its own
        credentials and config.
      </p>
    </section>
  );
}

// ---------------------------------------------------------------------------
// 3. How each connector runs
// ---------------------------------------------------------------------------

function ConnectorsTable() {
  return (
    <section className="space-y-4">
      <SectionTitle
        icon={Boxes}
        title="How each connector runs"
        subtitle="Which capabilities run on the action lane, which corpus (if any) runs on the ingestion lane, and how each authenticates."
      />
      <Card className="border-border/60">
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="pl-4">Connector</TableHead>
                <TableHead>Action capabilities · Kafka</TableHead>
                <TableHead>Ingestion corpus · Temporal</TableHead>
                <TableHead>Orchestrator</TableHead>
                <TableHead className="pr-4">Auth / secrets</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {CONNECTORS.map((c) => (
                <TableRow key={c.name} className="align-top">
                  <TableCell className="pl-4 py-3">
                    <div className="flex items-center gap-2 font-medium text-foreground">
                      <c.icon className="h-4 w-4 text-brand" />
                      {c.name}
                    </div>
                    <code className="mt-1 block font-mono text-[11px] text-muted-foreground">
                      {c.pkg}
                    </code>
                  </TableCell>
                  <TableCell className="py-3">
                    <div className="flex flex-wrap gap-1">
                      {c.actions.map((a) => (
                        <code
                          key={a}
                          className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]"
                        >
                          {a}
                        </code>
                      ))}
                    </div>
                  </TableCell>
                  <TableCell className="py-3">
                    {c.corpus ? (
                      <div className="space-y-1">
                        <Badge className="bg-brand/10 text-brand hover:bg-brand/10">
                          <Database className="mr-1 h-3 w-3" />
                          {c.corpus}
                        </Badge>
                        <div className="text-[11px] text-muted-foreground">
                          fed by{" "}
                          <code className="font-mono">{c.corpusCapability}</code>
                        </div>
                      </div>
                    ) : (
                      <span className="text-sm text-muted-foreground">
                        — none (action-only)
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="py-3">
                    <div className="flex flex-wrap gap-1">
                      {c.orchestrators.map((o) => (
                        <Badge
                          key={o}
                          variant="secondary"
                          className="gap-1 text-[10px] uppercase tracking-wide"
                        >
                          {o === "Kafka" ? (
                            <Zap className="h-3 w-3" />
                          ) : (
                            <Repeat className="h-3 w-3" />
                          )}
                          {o}
                        </Badge>
                      ))}
                    </div>
                  </TableCell>
                  <TableCell className="pr-4 py-3">
                    <div className="flex items-start gap-1.5 text-sm text-muted-foreground">
                      <KeyRound className="mt-0.5 h-3.5 w-3.5 shrink-0 text-brand" />
                      <span>{c.auth}</span>
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
      <p className="text-sm text-muted-foreground">
        <span className="text-foreground">GitHub</span> is action-only — it declares no corpus, so it
        never touches Temporal. <span className="text-foreground">S3</span> and{" "}
        <span className="text-foreground">ServiceNow</span> use both lanes: their list/get
        capabilities run on Kafka, while their{" "}
        <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">sync_*</code> capability
        drives a durable Temporal ingestion.
      </p>

      {/* Ways to call each connector — REST / MCP / Ingestion */}
      <div className="pt-2">
        <h3 className="mb-1 flex items-center gap-2 font-display text-lg font-medium">
          <Terminal className="h-4 w-4 text-brand" />
          Ways to call each connector
        </h3>
        <p className="mb-3 text-sm text-muted-foreground">
          The same governed run path sits behind all three. Every request is tenant-scoped from the
          caller's token; MCP additionally takes a{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">connection</code> handle to
          pick the account.
        </p>
        <Card className="border-border/60">
          <CardContent className="p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-4">Connector</TableHead>
                  <TableHead>REST API · POST :execute</TableHead>
                  <TableHead>MCP · tools/call</TableHead>
                  <TableHead className="pr-4">Ingestion · POST /v1/ingestion/trigger</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {CONNECTORS.map((c) => {
                  const slug = c.pkg.split("@")[0];
                  return (
                    <TableRow key={c.name} className="align-top">
                      <TableCell className="pl-4 py-3">
                        <div className="flex items-center gap-2 font-medium text-foreground">
                          <c.icon className="h-4 w-4 text-brand" />
                          {c.name}
                        </div>
                        <code className="mt-1 block font-mono text-[11px] text-muted-foreground">
                          {slug}
                        </code>
                      </TableCell>
                      {/* REST */}
                      <TableCell className="py-3">
                        <code className="block rounded bg-muted px-1.5 py-1 font-mono text-[11px] text-foreground">
                          POST /v1/connectors/&#123;id&#125;:execute
                        </code>
                        <div className="mt-1 text-[11px] text-muted-foreground">
                          body:{" "}
                          <code className="font-mono">
                            &#123;"capability":"{c.sampleCapability}"&#125;
                          </code>
                        </div>
                      </TableCell>
                      {/* MCP */}
                      <TableCell className="py-3">
                        <code className="block rounded bg-muted px-1.5 py-1 font-mono text-[11px] text-foreground">
                          {slug}__{c.sampleCapability}
                        </code>
                        <div className="mt-1 text-[11px] text-muted-foreground">
                          arg:{" "}
                          <code className="font-mono">connection: cxn_…</code>
                          {slug === "github" ? " (required — 2 connections)" : " (optional)"}
                        </div>
                      </TableCell>
                      {/* Ingestion */}
                      <TableCell className="pr-4 py-3">
                        {c.corpus ? (
                          <>
                            <code className="block rounded bg-muted px-1.5 py-1 font-mono text-[11px] text-foreground">
                              &#123;"connector":"{slug}","corpus":"{c.corpus}"&#125;
                            </code>
                            <div className="mt-1 text-[11px] text-muted-foreground">
                              mode: <code className="font-mono">auto | backfill | delta</code>
                            </div>
                          </>
                        ) : (
                          <span className="text-sm text-muted-foreground">
                            — action-only (no corpus)
                          </span>
                        )}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// 4. S3 ingestion, end to end
// ---------------------------------------------------------------------------

function S3Walkthrough() {
  const steps: { title: string; body: React.ReactNode }[] = [
    {
      title: "Trigger",
      body: (
        <>
          You fire a backfill from the{" "}
          <DocLink to="/playground">Control Tower</DocLink> (Ingest mode), a schedule, or{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
            POST /v1/ingestion/trigger
          </code>
          . The tenant is taken from your verified token, not the request body.
        </>
      ),
    },
    {
      title: "Control plane → ingestion worker",
      body: (
        <>
          The control plane proxies the request to the ingestion worker's in-process trigger API. The
          worker validates that the <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">objects</code>{" "}
          corpus is registered for <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">aws-s3</code>.
        </>
      ),
    },
    {
      title: "Temporal workflow starts",
      body: (
        <>
          The worker starts a Temporal workflow with a deterministic id —{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
            ingest.acme-eu.aws-s3.objects
          </code>{" "}
          (a manual run appends a{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">manual-&lt;ts&gt;</code>{" "}
          suffix). Temporal owns durability, retries, and resumption.
        </>
      ),
    },
    {
      title: "Batch capability pages the bucket",
      body: (
        <>
          The workflow drives{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">sync_objects</code> with{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">include_body</code>. It
          pages objects under the prefix, keying the delta on each object's{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">last_modified</code>{" "}
          watermark, and hydrates each body (DOCX / PDF / text).
        </>
      ),
    },
    {
      title: "Chunk → Enterprise Memory",
      body: (
        <>
          Each object is parsed by content-type, chunked, DLP-scanned, classified, and upserted into
          Enterprise Memory keyed by <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">key</code>{" "}
          — so it returns later as cited, access-controlled search.
        </>
      ),
    },
    {
      title: "Cursor persists → deltas stay cheap",
      body: (
        <>
          The continuation token + <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">last_modified</code>{" "}
          high-water mark are checkpointed. The next run resumes from there — a crash mid-backfill
          picks up exactly where it stopped, and scheduled deltas only fetch what changed.
        </>
      ),
    },
  ];

  return (
    <section className="space-y-4">
      <SectionTitle
        icon={Database}
        title="Worked example — S3 ingestion, end to end"
        subtitle="Yes: S3 ingestion runs on Temporal. Here's exactly what happens when you sync the objects corpus."
      />
      <Card className="border-border/60">
        <CardContent className="space-y-4 p-6">
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground">
            <Server className="h-4 w-4 text-brand" />
            <span>
              A verified backfill of the accenture bucket ingested{" "}
              <span className="text-foreground">3 documents → 2,682 chunks</span> (a DOCX, a PDF, and
              a text file) in ~2m38s, then persisted a cursor at{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono">2026-07-20T06:22:05Z</code>.
            </span>
          </div>
          <ol className="space-y-3">
            {steps.map((s, i) => (
              <li key={s.title} className="flex gap-3">
                <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-brand/10 font-display text-sm font-medium text-brand">
                  {i + 1}
                </div>
                <div className="min-w-0 flex-1">
                  <h4 className="text-sm font-medium">{s.title}</h4>
                  <p className="text-sm text-muted-foreground">{s.body}</p>
                </div>
              </li>
            ))}
          </ol>
        </CardContent>
      </Card>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MiniFact icon={Layers} label="Lane" value="Temporal (durable)" />
        <MiniFact icon={PlayCircle} label="Capability" value="sync_objects" />
        <MiniFact icon={Repeat} label="Resume key" value="last_modified cursor" />
        <MiniFact icon={Network} label="Output" value="Enterprise Memory" />
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Footer
// ---------------------------------------------------------------------------

function Footer() {
  return (
    <section className="space-y-4">
      <Separator />
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="space-y-1">
          <h3 className="font-display text-xl font-medium">See it live</h3>
          <p className="text-sm text-muted-foreground">
            Trigger a run or an ingestion from the Control Tower and watch it on the Runs feed.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button asChild>
            <Link to="/playground">
              <PlayCircle className="mr-1.5 h-4 w-4" />
              Control Tower
            </Link>
          </Button>
          <Button asChild variant="outline">
            <Link to="/runs">
              <Workflow className="mr-1.5 h-4 w-4" />
              View runs
            </Link>
          </Button>
          <Button asChild variant="outline">
            <Link to="/guide">
              <Boxes className="mr-1.5 h-4 w-4" />
              User guide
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

function FlowChips({ steps }: { steps: string[] }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {steps.map((s, i) => (
        <span key={s} className="flex items-center gap-1.5">
          <span className="rounded-md border border-border/60 bg-background px-2 py-1 text-[11px] font-medium text-foreground">
            {s}
          </span>
          {i < steps.length - 1 && (
            <ArrowRight className="h-3 w-3 shrink-0 text-muted-foreground" />
          )}
        </span>
      ))}
    </div>
  );
}

function LaneList({ label, items }: { label: string; items: LaneConnection[] }) {
  return (
    <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
      <div className="mb-2 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
        {label}
      </div>
      <ol className="space-y-1.5">
        {items.map((it, i) => (
          <li key={it.name} className="flex items-start gap-2">
            <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-brand/10 font-mono text-[10px] font-medium text-brand">
              {i + 1}
            </span>
            <span className="min-w-0 text-xs">
              <span className="text-foreground">{it.name}</span>{" "}
              <code className="rounded bg-muted px-1 py-0.5 font-mono text-[10px] text-muted-foreground">
                {it.hint}
              </code>
            </span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function SelectStep({ n, children }: { n: number; children: React.ReactNode }) {
  return (
    <li className="flex gap-3">
      <div className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-brand/10 font-display text-xs font-medium text-brand">
        {n}
      </div>
      <p className="min-w-0 flex-1 text-sm text-muted-foreground">{children}</p>
    </li>
  );
}

function MiniFact(props: { icon: IconType; label: string; value: string }) {
  const { icon: Icon, label, value } = props;
  return (
    <div className="rounded-xl border border-border/60 bg-card p-4">
      <div className="flex items-center gap-2 text-xs uppercase tracking-wide text-muted-foreground">
        <Icon className="h-3.5 w-3.5 text-brand" />
        {label}
      </div>
      <div className="mt-1 font-medium">{value}</div>
    </div>
  );
}

function DocLink({ to, children }: { to: LinkTarget; children: React.ReactNode }) {
  return (
    <Link to={to} className="text-brand underline-offset-4 hover:underline">
      {children}
    </Link>
  );
}
