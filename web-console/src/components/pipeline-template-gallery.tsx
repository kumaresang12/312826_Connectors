/**
 * The pipeline template gallery — Pipeline plane P7.
 *
 * A template is a pre-wired starting point: trigger, source capability,
 * governed steps and sinks already chosen, with the tenant-specific fields
 * left blank. Clicking one opens `/pipelines/new?template=<id>` with the
 * builder pre-filled; nothing is created until the operator saves, so a
 * template is a shortcut through the canvas rather than a second way to write
 * a pipeline.
 *
 * Presentational: the catalogue is fetched by the parent so this renders the
 * same whether it is the hero of an empty `/pipelines` or a strip above a
 * tenant's existing pipelines.
 */

import { Link } from "@tanstack/react-router";
import {
  ArrowRight,
  Clock,
  Database,
  MousePointerClick,
  Network,
  Radio,
  ShieldCheck,
  Sparkles,
  Webhook,
  Zap,
  type LucideIcon,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import type { PipelineTemplate, SinkType } from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

const TRIGGER_ICON: Record<string, LucideIcon> = {
  manual: MousePointerClick,
  schedule: Clock,
  event: Zap,
};

const SINK_KIND_ICON: Record<string, LucideIcon> = {
  memory: Database,
  stream: Radio,
  push: Webhook,
  bridge: Network,
};

export interface PipelineTemplateGalleryProps {
  templates: PipelineTemplate[];
  sinkTypes?: SinkType[];
  loading?: boolean;
  /** Emphasised copy + a wider grid, for a tenant with no pipelines yet. */
  prominent?: boolean;
  className?: string;
}

export function PipelineTemplateGallery({
  templates,
  sinkTypes = [],
  loading = false,
  prominent = false,
  className,
}: PipelineTemplateGalleryProps) {
  if (!loading && templates.length === 0) {
    return null;
  }

  return (
    <section className={cn("space-y-3", className)}>
      <div className="flex items-baseline justify-between gap-3">
        <div className="space-y-1">
          <h2 className="flex items-center gap-2 font-display text-lg font-semibold">
            <Sparkles className="h-4 w-4 text-brand" />
            Start from a template
          </h2>
          <p className="text-sm text-muted-foreground">
            {prominent
              ? "Pre-wired trigger, governed steps, and sinks. Pick one, choose the connection it should read from, and save."
              : "Opens the builder pre-filled — you supply the connection."}
          </p>
        </div>
      </div>

      {loading ? (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: prominent ? 3 : 2 }).map((_, i) => (
            <Skeleton key={i} className="h-[168px] rounded-xl" />
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {templates.map((template) => (
            <TemplateTile
              key={template.id}
              template={template}
              sinkTypes={sinkTypes}
            />
          ))}
        </div>
      )}
    </section>
  );
}

function TemplateTile({
  template,
  sinkTypes,
}: {
  template: PipelineTemplate;
  sinkTypes: SinkType[];
}) {
  const TriggerIcon = TRIGGER_ICON[template.trigger.type] ?? MousePointerClick;
  const byId = new Map(sinkTypes.map((s) => [s.id, s]));
  const governed = template.steps.length > 0;

  return (
    <Link
      to="/pipelines/new"
      search={{ template: template.id }}
      className="group"
    >
      <Card className="h-full min-h-[168px] border-dashed border-brand/30 bg-brand-soft/10 transition hover:border-brand hover:bg-brand-soft/20 hover:shadow-[var(--shadow-glow)]">
        <CardContent className="flex h-full flex-col gap-3 p-4">
          <div className="flex items-start gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-brand/30 bg-background/60 text-brand">
              <TriggerIcon className="h-4 w-4" />
            </div>
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium leading-tight">
                {template.display_name}
              </div>
              <div className="text-[11px] text-muted-foreground">
                {template.category}
              </div>
            </div>
            {governed && (
              <span
                className="shrink-0 text-success/70"
                title={`${template.steps.length} governed step(s) run before any sink`}
              >
                <ShieldCheck className="h-4 w-4" />
              </span>
            )}
          </div>

          <p className="line-clamp-3 text-xs text-muted-foreground">
            {template.description}
          </p>

          <div className="mt-auto space-y-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge variant="outline" className="text-[10px] capitalize">
                {template.trigger.type}
                {template.trigger.type === "schedule" &&
                template.trigger.schedule
                  ? ` · ${template.trigger.schedule}`
                  : ""}
              </Badge>
              {template.steps.map((step, index) => (
                <Badge
                  key={`${step.type}-${index}`}
                  variant="secondary"
                  className="text-[10px]"
                >
                  {step.type}
                </Badge>
              ))}
              {template.sinks.map((sink, index) => {
                const meta = byId.get(sink.sink_type);
                const Icon = SINK_KIND_ICON[meta?.kind ?? ""] ?? Webhook;
                return (
                  <Badge
                    key={`${sink.sink_type}-${index}`}
                    variant="outline"
                    className="gap-1 text-[10px]"
                  >
                    <Icon className="h-3 w-3" />
                    {meta?.display_name ?? sink.sink_type}
                  </Badge>
                );
              })}
            </div>
            <div className="flex items-center gap-1 text-[11px] font-medium text-brand opacity-0 transition-opacity group-hover:opacity-100">
              Use this template
              <ArrowRight className="h-3 w-3" />
            </div>
          </div>
        </CardContent>
      </Card>
    </Link>
  );
}
