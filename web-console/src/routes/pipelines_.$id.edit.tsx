/**
 * Route: /pipelines/$id/edit — edit a saved pipeline (Pipeline plane P6).
 *
 * Same builder as `/pipelines/new`, saving through `PATCH /v1/pipelines/{id}`.
 * The name is read-only: the server has no rename, and a slug is what run
 * history and audit records point at.
 *
 * The PATCH is sparse on the wire but this route sends the whole graph, since
 * the canvas edits it as one object. That is still meaningfully different from
 * a PUT: `name` and `tenant_id` are never sent, so an edit cannot move a
 * pipeline between tenants.
 */

import {
  createFileRoute,
  Link,
  useNavigate,
  useParams,
} from "@tanstack/react-router";
import { AlertTriangle, ArrowLeft } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import {
  PipelineBuilder,
  type PipelineDraft,
} from "@/components/pipeline-builder";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { usePipeline, useUpdatePipeline } from "@/lib/api/hooks";

export const Route = createFileRoute("/pipelines_/$id/edit")({
  head: () => ({
    meta: [{ title: "Edit pipeline · plumbr" }],
  }),
  component: EditPipeline,
});

function EditPipeline() {
  const { id } = useParams({ from: "/pipelines_/$id/edit" });
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);

  const pipeline = usePipeline(id);
  const update = useUpdatePipeline(id);

  const save = (draft: PipelineDraft) => {
    setError(null);
    update.mutate(
      {
        display_name: draft.display_name,
        trigger: draft.trigger,
        source: draft.source,
        steps: draft.steps,
        sinks: draft.sinks,
      },
      {
        onSuccess: () => {
          toast.success("Pipeline updated");
          navigate({ to: "/pipelines/$id", params: { id } });
        },
        onError: (err) => setError(err.detail || err.message),
      },
    );
  };

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
      <div className="space-y-3">
        <Button asChild variant="ghost" size="sm" className="-ml-2">
          <Link to="/pipelines/$id" params={{ id }}>
            <ArrowLeft className="mr-1.5 h-4 w-4" /> Back to pipeline
          </Link>
        </Button>
        <div className="space-y-1">
          <h1 className="font-display text-3xl font-semibold leading-tight">
            Edit{" "}
            {pipeline.data?.display_name || pipeline.data?.name || "pipeline"}
          </h1>
          <p className="text-muted-foreground">
            Changes take effect on the next run. Switching the trigger moves the
            pipeline into — or out of — the schedule.
          </p>
        </div>
      </div>

      {pipeline.isPending && <Skeleton className="h-[520px] rounded-xl" />}

      {pipeline.isError && (
        <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
          <div>
            <div className="font-medium text-destructive">
              Couldn’t load this pipeline
            </div>
            <div className="text-muted-foreground">
              {pipeline.error.message}
            </div>
          </div>
        </div>
      )}

      {pipeline.data && (
        <PipelineBuilder
          initial={{
            name: pipeline.data.name,
            display_name: pipeline.data.display_name,
            trigger: pipeline.data.trigger,
            source: pipeline.data.source,
            steps: pipeline.data.steps,
            sinks: pipeline.data.sinks,
          }}
          editableName={false}
          saving={update.isPending}
          saveLabel="Save changes"
          error={error}
          onSave={save}
          onCancel={() => navigate({ to: "/pipelines/$id", params: { id } })}
        />
      )}
    </div>
  );
}
