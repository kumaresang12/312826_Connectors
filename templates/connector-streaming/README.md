# Starter repo — Streaming connector family

This directory is the public entry point for building a v1.0
streaming (Kafka-shaped) connector on the connector framework.

One template covers the family:

| Template        | Mode   | Trait                | Pick when                                             |
|-----------------|--------|----------------------|-------------------------------------------------------|
| `kafka-stream`  | STREAM | `SupportsStreaming`  | The target is a Kafka topic (or Kafka-protocol source). |

The template is shipped with the `cf` CLI. This directory does not
duplicate it; it references it and runs a conformance smoke test
against the generated plugin so a regression is caught in CI.

## Quick start

```
cf new --template kafka-stream path/to/my-stream \
    --var connector_slug=acme-orders-stream \
    --var vendor=acme
cd path/to/my-stream
cf validate
cf test
```

## Governance requirements

Streaming connectors usually have `classification=READ` and
`gate=AUTO`, but their `blast_radius` should honestly reflect
consumer-group scope — a shared consumer group that reads a shared
topic is `blast_radius=MEDIUM` or `HIGH`, not `NONE`. The wheel gate
does not guess; whatever you declare is what the audit log will show.

## Runtime notes

The Phase 7 NATS JetStream backbone can front Kafka; the connector
still speaks Kafka-shaped traits (`SupportsStreaming`) and the
runtime worker adapts. See `docs/site/docs/connector-authoring.md`
for the delivery-semantic wiring.
