/**
 * "Where this output went" — the sinks a finished run lands in, and how
 * to read each one.
 *
 * A run has three destinations and the console only ever showed the
 * first, which made the other two easy to forget:
 *
 *   1. The run record in the control-plane database. That is what the
 *      rest of the run page renders.
 *   2. An `EventEnvelope` on the tenant's durable Kafka topic
 *      `cf.events.{tenant}.{connector}`, published by the results
 *      bridge in northbound-events.
 *   3. An HMAC-signed POST to every webhook subscription matching this
 *      tenant + connector.
 *
 * Everything here is derived from data the page already has — no extra
 * API call. The topic name mirrors `northbound_events.bus
 * .tenant_events_topic` and the dedupe key mirrors
 * `northbound_events.results_bridge.to_envelope`; both are pinned by
 * tests on the server, so if they ever diverge that is a bug there.
 */

import { Check, Copy, Database, Radio, Send } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

/** Mirrors `tenant_events_topic()` in northbound-events. */
export function eventTopic(tenantId: string, connector: string): string {
  return `cf.events.${tenantId}.${connector}`;
}

/**
 * Mirrors the dedupe key in `results_bridge.to_envelope`.
 *
 * The attempt is part of the key on purpose: the retry orchestrator
 * re-enqueues a failed run under its original id, so keying on the id
 * alone would collapse a later success into the earlier failure.
 */
export function eventDedupeKey(
  externalRunId: string,
  attempts: number,
): string {
  return `run:${externalRunId}:${attempts}`;
}

const TERMINAL = new Set(["succeeded", "failed", "cancelled"]);

type SnippetKey = "kafka" | "webhook" | "api";

export function RunSinksCard(props: {
  tenantId: string;
  /** Connector package name, e.g. `github`. Absent if the instance is gone. */
  connector?: string;
  /** Connection name — the second half of the event's partition key. */
  connection?: string;
  externalRunId?: string | null;
  attempts: number;
  status: string;
  recordCount: number;
  apiBase: string;
  runId: string;
}) {
  const {
    tenantId,
    connector,
    connection,
    externalRunId,
    attempts,
    status,
    recordCount,
    apiBase,
    runId,
  } = props;

  const [tab, setTab] = useState<SnippetKey>("kafka");
  const [copied, setCopied] = useState(false);

  const isTerminal = TERMINAL.has(status);
  const topic = connector ? eventTopic(tenantId, connector) : null;
  const dedupe = externalRunId ? eventDedupeKey(externalRunId, attempts) : null;

  const snippets: Record<SnippetKey, string> = {
    kafka: topic
      ? `# Every event for this tenant + connector, oldest first.
# $KAFKA_BOOTSTRAP is kafka:9092 in the local stack.
kafka-console-consumer \\
  --bootstrap-server "$KAFKA_BOOTSTRAP" \\
  --topic ${topic} \\
  --from-beginning

# Locally, without a Kafka client on your machine:
docker exec local-kafka-1 kafka-console-consumer \\
  --bootstrap-server kafka:9092 \\
  --topic ${topic} \\
  --from-beginning`
      : "# Connector unknown — the parent connection no longer exists,\n# so the topic name can't be derived.",
    webhook: connector
      ? `# Push instead of pull: register an endpoint and every future
# event for this tenant + connector is POSTed to it, HMAC-signed.
# $CF_WEBHOOKS_URL is http://localhost:8083 in the local stack.
curl -X POST "$CF_WEBHOOKS_URL/v1/webhooks/subscriptions" \\
  -H 'content-type: application/json' \\
  -d '${JSON.stringify({
    tenant_id: tenantId,
    connector,
    url: "https://example.com/hooks/cf",
  })}'

# Verify X-CF-Signature over "{timestamp}.{body}" and dedupe on
# the X-CF-Event-Id header — delivery is at-least-once.`
      : "# Connector unknown — can't scope a subscription without it.",
    api: `# The run record itself, records included.
curl -H "Authorization: Bearer $CF_PLUMBR_TOKEN" \\
  ${apiBase}/v1/runs/${runId}`,
  };

  async function copy() {
    try {
      await navigator.clipboard.writeText(snippets[tab]);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      toast.error("Could not copy to clipboard.");
    }
  }

  return (
    <Card className="border-border/60">
      <CardContent className="space-y-4 p-5">
        <div className="flex items-center justify-between">
          <div className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            Where this output went
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={copy}
            className="h-7 px-2 text-xs"
          >
            {copied ? (
              <Check className="mr-1.5 h-3.5 w-3.5" />
            ) : (
              <Copy className="mr-1.5 h-3.5 w-3.5" />
            )}
            {copied ? "Copied" : "Copy"}
          </Button>
        </div>

        <div className="space-y-2">
          <Sink
            icon={<Database className="h-3.5 w-3.5" />}
            name="Run record"
            detail="Control-plane database — the rest of this page."
            value={`${recordCount} record${recordCount === 1 ? "" : "s"}`}
          />
          <Sink
            icon={<Radio className="h-3.5 w-3.5" />}
            name="Event stream"
            detail={
              isTerminal
                ? "Durable Kafka topic. Retained and replayable."
                : "Published once the run reaches a terminal state."
            }
            value={topic ?? "—"}
            mono
            dim={!isTerminal}
            extra={
              isTerminal && connection && dedupe ? (
                <>
                  <KeyVal
                    label="Partition key"
                    value={`${tenantId}:${connection}`}
                  />
                  <KeyVal label="Dedupe key" value={dedupe} />
                </>
              ) : isTerminal && !dedupe ? (
                <div className="text-[11px] text-muted-foreground">
                  This run has no runtime id, so it never reached the runtime
                  plane and produced no event.
                </div>
              ) : null
            }
          />
          <Sink
            icon={<Send className="h-3.5 w-3.5" />}
            name="Webhook subscribers"
            detail="Every subscription matching this tenant + connector, HMAC-signed."
            value={connector ? `${tenantId} / ${connector}` : "—"}
            mono
          />
        </div>

        <div className="space-y-2 pt-1">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
            How to consume it
          </div>
          <Tabs value={tab} onValueChange={(v) => setTab(v as SnippetKey)}>
            <TabsList className="h-8">
              <TabsTrigger value="kafka" className="text-xs">
                Kafka
              </TabsTrigger>
              <TabsTrigger value="webhook" className="text-xs">
                Webhook
              </TabsTrigger>
              <TabsTrigger value="api" className="text-xs">
                REST
              </TabsTrigger>
            </TabsList>
            {(["kafka", "webhook", "api"] as const).map((key) => (
              <TabsContent key={key} value={key} className="mt-3">
                <pre className="max-h-80 overflow-auto rounded-lg border border-border/60 bg-muted/30 p-3 font-mono text-[11px] font-medium leading-relaxed text-foreground">
                  {snippets[key]}
                </pre>
              </TabsContent>
            ))}
          </Tabs>
        </div>
      </CardContent>
    </Card>
  );
}

function Sink(props: {
  icon: React.ReactNode;
  name: string;
  detail: string;
  value: string;
  mono?: boolean;
  dim?: boolean;
  extra?: React.ReactNode;
}) {
  return (
    <div className="rounded-md border border-border/60 bg-muted/20 p-3">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-0.5">
          <div className="flex items-center gap-1.5 text-sm font-medium">
            <span className="text-muted-foreground">{props.icon}</span>
            {props.name}
          </div>
          <div className="text-[11px] text-muted-foreground">
            {props.detail}
          </div>
        </div>
        <div
          className={
            props.mono
              ? `shrink-0 font-mono text-[11px] ${props.dim ? "text-muted-foreground" : "text-foreground"}`
              : "shrink-0 text-[11px] text-muted-foreground"
          }
        >
          {props.value}
        </div>
      </div>
      {props.extra ? (
        <div className="mt-2 space-y-1 border-t border-border/60 pt-2">
          {props.extra}
        </div>
      ) : null}
    </div>
  );
}

function KeyVal(props: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 text-[11px]">
      <span className="text-muted-foreground">{props.label}</span>
      <span className="truncate font-mono text-foreground">{props.value}</span>
    </div>
  );
}
