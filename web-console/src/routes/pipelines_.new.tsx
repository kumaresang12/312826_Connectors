/**
 * Route: /pipelines/new — build a pipeline on the canvas (Pipeline plane P6).
 *
 * Thin: the builder owns the draft and its validation, this route owns the
 * tenant and the POST. The canvas can only produce a graph the server accepts
 * (see `pipeline-canvas.tsx`), so the only failures expected here are the ones
 * the server alone can judge — a sink whose target connection is gone, a cron
 * expression it cannot parse.
 *
 * `?template=<id>` pre-fills the draft from the P7 catalogue. A template is
 * only a starting draft: it is never created server-side, so what gets saved is
 * whatever the operator leaves on the canvas.
 */

import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { ArrowLeft, Sparkles } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { z } from "zod";

import {
  EMPTY_DRAFT,
  PipelineBuilder,
  type PipelineDraft,
} from "@/components/pipeline-builder";
import { Button } from "@/components/ui/button";
import { getActiveTenant } from "@/lib/api/client";
import {
  useConnectorInstances,
  useCreatePipeline,
  usePipelineTemplates,
} from "@/lib/api/hooks";
import type { PipelineTemplate } from "@/lib/api/schemas";
import { isOidcConfigured } from "@/lib/auth/session";

const searchSchema = z.object({
  template: z.string().optional(),
});

export const Route = createFileRoute("/pipelines_/new")({
  validateSearch: (raw) => searchSchema.parse(raw),
  head: () => ({
    meta: [
      { title: "New pipeline · plumbr" },
      {
        name: "description",
        content:
          "Wire a trigger, a source connection, governed steps, and one or more sinks.",
      },
    ],
  }),
  component: NewPipeline,
});

/** Fallback tenant matches package-seeder's default (see settings.py). */
const DEFAULT_TENANT_ID = "dev";

function resolveTenantId(): string {
  return getActiveTenant() ?? (isOidcConfigured() ? "" : DEFAULT_TENANT_ID);
}

/**
 * Turn a catalogue entry into a starting draft.
 *
 * `connection_id` stays blank — the whole point is that the operator chooses
 * it — and the slug comes from `name_hint`, which is only a suggestion: two
 * operators using one template would collide, so the create call may still
 * 409 and the name field stays editable.
 */
function draftFromTemplate(template: PipelineTemplate): PipelineDraft {
  return {
    name: template.name_hint || template.id,
    display_name: template.display_name,
    trigger: template.trigger,
    source: {
      connection_id: "",
      capability: template.source.capability ?? null,
      input: template.source.input ?? {},
    },
    steps: template.steps,
    sinks: template.sinks,
  };
}

function NewPipeline() {
  const navigate = useNavigate();
  const { template: templateId } = Route.useSearch();
  const [error, setError] = useState<string | null>(null);
  const create = useCreatePipeline();

  const templates = usePipelineTemplates(
    {},
    // No template requested: skip the fetch rather than pay for a catalogue
    // this render will not read.
    { enabled: Boolean(templateId) },
  );
  const template = useMemo(
    () => (templates.data ?? []).find((t) => t.id === templateId),
    [templates.data, templateId],
  );

  // Connections are already cached by the builder's source inspector; reading
  // them here only decides whether to warn that none of them fit the template.
  const instances = useConnectorInstances();
  const eligible = useMemo(() => {
    if (!template?.source_package) return null;
    return (instances.data ?? []).filter(
      (i) => i.package_name === template.source_package,
    );
  }, [instances.data, template?.source_package]);

  const initial = useMemo(
    () => (template ? draftFromTemplate(template) : EMPTY_DRAFT),
    [template],
  );

  const save = (draft: PipelineDraft) => {
    const tenant_id = resolveTenantId();
    if (!tenant_id) {
      setError("No active tenant. Pick one in the tenant switcher first.");
      return;
    }
    setError(null);
    create.mutate(
      {
        tenant_id,
        name: draft.name,
        display_name: draft.display_name || draft.name,
        trigger: draft.trigger,
        source: draft.source,
        steps: draft.steps,
        sinks: draft.sinks,
      },
      {
        onSuccess: (pipeline) => {
          toast.success(`Pipeline ${pipeline.name} created`);
          navigate({ to: "/pipelines/$id", params: { id: pipeline.id } });
        },
        onError: (err) => setError(err.detail || err.message),
      },
    );
  };

  // The builder seeds its state from `initial` on mount, so it must not mount
  // until the requested template has arrived — otherwise it starts empty and
  // the pre-fill is lost.
  const waiting = Boolean(templateId) && templates.isPending;

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <div className="space-y-3">
        <Button asChild variant="ghost" size="sm" className="-ml-2">
          <Link to="/pipelines">
            <ArrowLeft className="mr-1.5 h-4 w-4" /> Pipelines
          </Link>
        </Button>
        <div className="space-y-1">
          <h1 className="font-display text-3xl font-semibold leading-tight">
            New pipeline
          </h1>
          <p className="text-muted-foreground">
            Click a node to configure it. Steps run once, in order, before any
            sink sees a record.
          </p>
        </div>
      </div>

      {template && (
        <div className="space-y-2 rounded-lg border border-brand/30 bg-brand-soft/15 p-4 text-sm">
          <div className="flex items-center gap-2 font-medium">
            <Sparkles className="h-4 w-4 text-brand" />
            Pre-filled from {template.display_name}
          </div>
          <p className="text-muted-foreground">{template.description}</p>
          {template.requires.length > 0 && (
            <ul className="space-y-0.5 text-muted-foreground">
              {template.requires.map((r) => (
                <li key={r}>— {r}</li>
              ))}
            </ul>
          )}
          {eligible?.length === 0 && (
            <p className="text-warning">
              You have no{" "}
              <span className="font-mono">{template.source_package}</span>{" "}
              connection yet. Create one first, or point this pipeline at a
              different connector.
            </p>
          )}
        </div>
      )}

      {templateId && !templates.isPending && !template && (
        <div className="rounded-lg border border-warning/40 bg-warning/10 p-4 text-sm text-muted-foreground">
          No template called <span className="font-mono">{templateId}</span> —
          starting from an empty canvas.
        </div>
      )}

      {waiting ? (
        <div className="py-16 text-center text-sm text-muted-foreground">
          Loading template…
        </div>
      ) : (
        <PipelineBuilder
          initial={initial}
          saving={create.isPending}
          saveLabel="Create pipeline"
          error={error}
          onSave={save}
          onCancel={() => navigate({ to: "/pipelines" })}
        />
      )}
    </div>
  );
}
