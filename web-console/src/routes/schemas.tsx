/**
 * Route: /schemas -- page 4.3 of the console (Batch C7.2).
 *
 * Schema registry browser. Reads the console-gateway alias
 * `/v1/schemas/*` which the control-plane proxies to
 * `schema-registry-proxy` `/v1/subjects/*` (see
 * services/control-plane-api/src/control_plane_api/routers/proxy.py
 * row `local_prefix="/v1/schemas"`).
 *
 * Endpoints wired (all through the gateway):
 *
 *   - GET /v1/schemas                            -> useSchemaSubjects
 *   - GET /v1/schemas/{subject}/versions         -> useSchemaVersions
 *   - GET /v1/schemas/{subject}/versions/{v}     -> useSchemaVersion
 *   - GET /v1/schemas/{subject}/config           -> useSchemaConfig
 *
 * Diff / candidate-post compatibility check is deferred to a later
 * slice (row 4.3 tail once
 * `POST /v1/schemas/{subject}/compatibility` lands as a public
 * companion; today only `GET /v1/subjects/{subject}/compatibility/{ver}`
 * is shipped upstream).
 *
 * UI shape
 * --------
 * Two-pane layout on wide screens (stacks on mobile):
 *
 *   Left  -- Sortable / searchable list of subject names. Selecting
 *            a row is a URL-searchparam toggle (`?subject=orders-value`)
 *            so a deep-link into the browser reopens the same view.
 *   Right -- For the selected subject: a horizontal ruler of version
 *            chips (latest bold), the compatibility-mode badge from
 *            `/config`, and a read-only pretty-JSON pane of the
 *            selected version's schema definition.
 *
 * Missing-backend handling mirrors `schedules.tsx`: a 404 or a 503
 * `upstream_not_configured` renders a muted banner instead of a red
 * error card (the upstream is optional in local dev).
 */

import { createFileRoute, useSearch, useNavigate } from "@tanstack/react-router";
import { z } from "zod";
import {
  AlertTriangle,
  BookOpen,
  Copy,
  Info,
  Layers,
  RefreshCw,
  Search,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  useSchemaConfig,
  useSchemaSubjects,
  useSchemaVersion,
  useSchemaVersions,
} from "@/lib/api/hooks";
import type { ApiError } from "@/lib/api/client";
import { toast } from "sonner";

const searchSchema = z.object({
  subject: z.string().optional(),
  version: z.union([z.number().int().positive(), z.literal("latest")]).optional(),
});

export const Route = createFileRoute("/schemas")({
  validateSearch: (raw) => searchSchema.parse(raw),
  head: () => ({
    meta: [
      { title: "Schema registry \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Browse subjects and versions in the schema registry, with compatibility mode per subject.",
      },
    ],
  }),
  component: SchemasPage,
});


// ---------------------------------------------------------------------------
// Blocked-backend detection (parity with schedules.tsx / traces.tsx).
// ---------------------------------------------------------------------------

function isEndpointMissing(err: ApiError | null | undefined): boolean {
  if (!err) return false;
  if (err.status === 404 && (err.detail || "").length === 0) return true;
  if (err.status === 503 && err.code === "upstream_not_configured") return true;
  return false;
}

function SchemasPage() {
  const search = useSearch({ from: "/schemas" });
  const navigate = useNavigate({ from: "/schemas" });

  const subjectsQ = useSchemaSubjects();
  const [q, setQ] = useState("");

  const filtered = useMemo(() => {
    const all = subjectsQ.data ?? [];
    const needle = q.trim().toLowerCase();
    if (needle.length === 0) return all;
    return all.filter((s) => s.toLowerCase().includes(needle));
  }, [subjectsQ.data, q]);

  const selectedSubject = search.subject;
  const missing = isEndpointMissing(subjectsQ.error);

  const setSelected = (subject: string | undefined) =>
    navigate({
      search: (prev) => ({
        ...prev,
        subject,
        version: subject === prev.subject ? prev.version : undefined,
      }),
      replace: true,
    });

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Data contracts"
        title="Schema registry"
        description="Subjects and versions managed by schema-registry-proxy, browsable through the console gateway."
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => subjectsQ.refetch()}
            disabled={subjectsQ.isFetching}
          >
            <RefreshCw
              className={
                subjectsQ.isFetching
                  ? "mr-1.5 h-3.5 w-3.5 animate-spin"
                  : "mr-1.5 h-3.5 w-3.5"
              }
            />
            Refresh
          </Button>
        }
      />

      {missing ? <MissingBackendBanner /> : null}

      {subjectsQ.isError && !missing ? (
        <Alert variant="destructive">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>Could not load subjects</AlertTitle>
          <AlertDescription>{subjectsQ.error?.message}</AlertDescription>
        </Alert>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[22rem_1fr]">
        <SubjectListCard
          subjects={filtered}
          selected={selectedSubject}
          onSelect={setSelected}
          isLoading={subjectsQ.isLoading}
          q={q}
          onQuery={setQ}
          missing={missing}
        />

        {selectedSubject ? (
          <SubjectDetailCard subject={selectedSubject} />
        ) : (
          <EmptyDetail />
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Missing-backend banner
// ---------------------------------------------------------------------------

function MissingBackendBanner() {
  return (
    <Alert>
      <Info className="h-4 w-4" />
      <AlertTitle>Schema registry not deployed</AlertTitle>
      <AlertDescription>
        <p>
          The gateway route <span className="font-mono">/v1/schemas/*</span>{" "}
          is defined but no upstream is configured. Set{" "}
          <span className="font-mono">CFCP_SCHEMA_PROXY_URL</span> on the
          control-plane API and restart to enable this page.
        </p>
      </AlertDescription>
    </Alert>
  );
}


// ---------------------------------------------------------------------------
// Subject list (left pane)
// ---------------------------------------------------------------------------

function SubjectListCard(props: {
  subjects: string[];
  selected: string | undefined;
  onSelect: (subject: string | undefined) => void;
  isLoading: boolean;
  q: string;
  onQuery: (q: string) => void;
  missing: boolean;
}) {
  const { subjects, selected, onSelect, isLoading, q, onQuery, missing } = props;
  return (
    <Card className="flex h-fit max-h-[70vh] flex-col overflow-hidden">
      <div className="border-b border-border p-3">
        <div className="relative">
          <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={q}
            onChange={(e) => onQuery(e.target.value)}
            placeholder="Filter subjects\u2026"
            className="h-8 pl-7"
            disabled={missing}
          />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {missing ? (
          <div className="p-4 text-sm text-muted-foreground">
            Backend not configured.
          </div>
        ) : isLoading ? (
          <div className="p-4 text-sm text-muted-foreground">Loading\u2026</div>
        ) : subjects.length === 0 ? (
          <div className="p-4 text-sm text-muted-foreground">
            No subjects match.
          </div>
        ) : (
          <ul className="divide-y divide-border">
            {subjects.map((s) => (
              <li key={s}>
                <button
                  type="button"
                  onClick={() => onSelect(selected === s ? undefined : s)}
                  className={
                    selected === s
                      ? "block w-full truncate bg-accent px-3 py-2 text-left font-mono text-xs"
                      : "block w-full truncate px-3 py-2 text-left font-mono text-xs hover:bg-accent/50"
                  }
                  title={s}
                >
                  {s}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Detail (right pane) -- versions + selected schema + config
// ---------------------------------------------------------------------------

function EmptyDetail() {
  return (
    <Card className="flex h-full min-h-[16rem] items-center justify-center p-6 text-sm text-muted-foreground">
      <div className="flex items-center gap-2">
        <BookOpen className="h-4 w-4" />
        Select a subject on the left to view its versions.
      </div>
    </Card>
  );
}

function SubjectDetailCard({ subject }: { subject: string }) {
  const search = useSearch({ from: "/schemas" });
  const navigate = useNavigate({ from: "/schemas" });
  const versionsQ = useSchemaVersions(subject);
  const configQ = useSchemaConfig(subject);

  const versions = versionsQ.data ?? [];
  const selectedVersion: number | "latest" =
    typeof search.version === "number" && versions.includes(search.version)
      ? search.version
      : versions.length > 0
        ? "latest"
        : "latest";

  const versionQ = useSchemaVersion(subject, selectedVersion);

  const setVersion = (v: number | "latest" | undefined) =>
    navigate({
      search: (prev) => ({ ...prev, version: v }),
      replace: true,
    });

  const missing =
    isEndpointMissing(versionsQ.error) ||
    isEndpointMissing(versionQ.error) ||
    isEndpointMissing(configQ.error);

  return (
    <Card className="space-y-4 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0">
          <p className="text-xs text-muted-foreground">Subject</p>
          <p className="truncate font-mono text-sm">{subject}</p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          {configQ.data ? (
            <Badge variant="outline" className="gap-1">
              <Layers className="h-3 w-3" />
              {configQ.data.compatibility}
            </Badge>
          ) : configQ.isLoading ? (
            <Badge variant="outline">Loading config\u2026</Badge>
          ) : null}
        </div>
      </div>

      {versionsQ.isError && !missing ? (
        <Alert variant="destructive">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>Could not load versions</AlertTitle>
          <AlertDescription>{versionsQ.error?.message}</AlertDescription>
        </Alert>
      ) : null}

      <VersionsBar
        versions={versions}
        selected={selectedVersion}
        onSelect={setVersion}
        isLoading={versionsQ.isLoading}
      />

      <SchemaBody
        subject={subject}
        version={selectedVersion}
        data={versionQ.data}
        isLoading={versionQ.isLoading}
        error={versionQ.error ?? null}
      />
    </Card>
  );
}


// ---------------------------------------------------------------------------
// Versions bar (row of chips + "latest")
// ---------------------------------------------------------------------------

function VersionsBar(props: {
  versions: number[];
  selected: number | "latest";
  onSelect: (v: number | "latest") => void;
  isLoading: boolean;
}) {
  const { versions, selected, onSelect, isLoading } = props;
  if (isLoading) {
    return (
      <div className="text-sm text-muted-foreground">Loading versions&hellip;</div>
    );
  }
  if (versions.length === 0) {
    return (
      <div className="text-sm text-muted-foreground">
        No versions registered yet.
      </div>
    );
  }
  // Server orders ascending; render newest-first for the human eye.
  const ordered = [...versions].sort((a, b) => b - a);
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <button
        type="button"
        onClick={() => onSelect("latest")}
        className={
          selected === "latest"
            ? "rounded-md border border-primary bg-primary/10 px-2 py-0.5 text-xs font-medium"
            : "rounded-md border border-border px-2 py-0.5 text-xs hover:bg-accent"
        }
      >
        latest
      </button>
      {ordered.map((v) => (
        <button
          key={v}
          type="button"
          onClick={() => onSelect(v)}
          className={
            selected === v
              ? "rounded-md border border-primary bg-primary/10 px-2 py-0.5 font-mono text-xs font-medium"
              : "rounded-md border border-border px-2 py-0.5 font-mono text-xs hover:bg-accent"
          }
        >
          v{v}
        </button>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Schema body -- pretty JSON of the selected version.
// ---------------------------------------------------------------------------

function SchemaBody(props: {
  subject: string;
  version: number | "latest";
  data:
    | { subject: string; version: number; schema_type: string; schema: Record<string, unknown> }
    | undefined;
  isLoading: boolean;
  error: ApiError | null;
}) {
  const { subject, version, data, isLoading, error } = props;

  const pretty = useMemo(() => {
    if (!data) return "";
    try {
      return JSON.stringify(data.schema, null, 2);
    } catch {
      return "// (schema is not JSON-serializable)";
    }
  }, [data]);

  const copy = async () => {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard) {
        await navigator.clipboard.writeText(pretty);
        toast.success("Schema copied to clipboard");
      } else {
        toast.info("Clipboard access is restricted; copy manually.");
      }
    } catch (cause) {
      toast.error("Could not copy", {
        description: cause instanceof Error ? cause.message : String(cause),
      });
    }
  };

  if (isLoading) {
    return (
      <div className="text-sm text-muted-foreground">Loading schema&hellip;</div>
    );
  }
  if (error && !isEndpointMissing(error)) {
    return (
      <Alert variant="destructive">
        <AlertTriangle className="h-4 w-4" />
        <AlertTitle>Could not load schema version</AlertTitle>
        <AlertDescription>{error.message}</AlertDescription>
      </Alert>
    );
  }
  if (!data) return null;

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="secondary">{data.schema_type}</Badge>
        <span className="font-mono text-xs text-muted-foreground">
          {subject} · v{data.version}
          {version === "latest" ? " (latest)" : ""}
        </span>
        <Button
          variant="outline"
          size="sm"
          onClick={copy}
          className="ml-auto"
        >
          <Copy className="mr-1.5 h-3.5 w-3.5" />
          Copy JSON
        </Button>
      </div>
      <pre className="max-h-[42vh] overflow-auto rounded-md border border-border bg-muted/40 p-3 font-mono text-xs">
        {pretty}
      </pre>
    </div>
  );
}
