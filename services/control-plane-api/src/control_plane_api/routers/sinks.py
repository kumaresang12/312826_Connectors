"""Sink registry (``GET /v1/sinks/types``) — Pipeline plane, phase P0.

Static, tenant-independent catalogue of the sink *types* a pipeline can
write to. It is the sink counterpart of the connector package registry
(``GET /v1/packages``): metadata the console's pipeline canvas renders as
a sink node + its config form, and that the (future) pipeline orchestrator
uses to resolve + invoke a sink at run time.

Source of truth for the taxonomy is ``docs/connectors/sink.md`` §2 (the four
kinds) and §3-4 (available + candidate sinks). The design lives in
``docs/connectors/pipelines.md`` (P0) and ``docs/connectors/connector-sink.md`` §3.1
(the ``SinkType`` shape this endpoint returns).

There is no server-side *instance* store yet — a pipeline declares its sink
steps inline (P1). This endpoint only serves the type catalogue, so like
``/v1/templates`` it is read-only, needs no tenant, and re-scans a constant
on every call. When durable sink instances land, this stays the palette.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

# The blast-radius cap the ``connection.write`` executor enforces (P4). Read
# from the executor rather than restated here so the number the palette
# advertises and the number a delivery obeys cannot drift — the pipelines
# router imports it from the same place for its create-time check.
from control_plane_api.pipeline_write import MAX_WRITES_CEILING

router = APIRouter(prefix="/v1/sinks", tags=["sinks"])

# The bi-directional "run another connection's write/action capability" sink
# (pipelines.md §3.4, executed in :mod:`pipeline_write`). Unlike every other
# entry it resolves per-pipeline against a target connection, so its
# ``config_schema`` describes a *reference* rather than an endpoint — but it is
# a real, available sink and the console palette has to offer it.
CONNECTION_WRITE_SINK = "connection.write"

SinkKind = Literal["memory", "stream", "push", "bridge"]
SinkStatus = Literal["available", "planned"]


class SinkTypeOut(BaseModel):
    """One sink-type catalogue entry (see connector-sink.md §3.1)."""

    id: str = Field(..., description="Stable sink-type id, e.g. 'cognee'.")
    kind: SinkKind = Field(
        ...,
        description="memory | stream | push | bridge (sink.md §2).",
    )
    display_name: str
    description: str = ""
    governed: bool = Field(
        ...,
        description=(
            "True when the governed transform (chunk · DLP · classify · cite · "
            "ACL) runs before the write. Kind memory/bridge are governed; "
            "stream/push hand raw records to a consumer that owns governance."
        ),
    )
    status: SinkStatus = Field(
        ...,
        description="'available' (wired today) or 'planned' (roadmap, sink.md §4).",
    )
    config_schema: dict = Field(
        default_factory=dict,
        description="JSON Schema for the node's config form (non-secret fields).",
    )
    secret_fields: list[str] = Field(
        default_factory=list,
        description="Fields written to Vault and referenced by vault:// in the pipeline.",
    )
    runtime: str = Field(
        ...,
        description="How a run resolves + invokes the sink (memory_backend, "
        "northbound_webhooks, ingestion_webhook_sink, event_bus, stream_consumer).",
    )


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    """Small JSON-Schema object helper."""
    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


# ---------------------------------------------------------------------------
# The catalogue — seeded from docs/connectors/sink.md §3 (available) + §4
# (candidates). Keep in sync with web-console/src/routes/sinks.tsx (the two
# should agree until the console swaps its static list for this endpoint, P6).
# ---------------------------------------------------------------------------

_SINKS: list[SinkTypeOut] = [
    # --- Available today (§3) ---
    SinkTypeOut(
        id="cognee",
        kind="memory",
        display_name="Cognee (knowledge graph)",
        description=(
            "Knowledge-graph + vector memory. Governed chunks are stored and the "
            "graph is built for retrieval."
        ),
        governed=True,
        status="available",
        config_schema=_obj(
            {
                "corpus": {
                    "type": "string",
                    "description": "Target corpus, e.g. '<tenant>/<name>'.",
                },
                "base_url": {
                    "type": "string",
                    "description": "Cognee service URL (default from deployment).",
                },
                "cognify": {
                    "type": "boolean",
                    "default": True,
                    "description": "Run graph extraction after upsert.",
                },
            },
            required=["corpus"],
        ),
        secret_fields=["api_key"],
        runtime="memory_backend",
    ),
    SinkTypeOut(
        id="inmemory",
        kind="memory",
        display_name="In-memory",
        description=(
            "Default hermetic backend for tests and credential-free boots. "
            "Deterministic and fast, but not durable."
        ),
        governed=True,
        status="available",
        config_schema=_obj({}),
        secret_fields=[],
        runtime="memory_backend",
    ),
    SinkTypeOut(
        id="event-topic",
        kind="stream",
        display_name="Tenant event topic",
        description=(
            "northbound-events republishes every run outcome as an EventEnvelope "
            "on cf.events.{tenant}.{connector}. Subscribe any Kafka consumer."
        ),
        governed=False,
        status="available",
        config_schema=_obj({}),
        secret_fields=[],
        runtime="event_bus",
    ),
    SinkTypeOut(
        id="outbound-webhook",
        kind="push",
        display_name="Outbound webhook",
        description=(
            "A northbound-webhooks subscription delivers signed EventEnvelopes to "
            "an HTTPS endpoint, with retries and a dead-letter queue."
        ),
        governed=False,
        status="available",
        config_schema=_obj(
            {
                "url": {
                    "type": "string",
                    "format": "uri",
                    "description": "HTTPS endpoint to deliver signed envelopes to.",
                }
            },
            required=["url"],
        ),
        secret_fields=["secret"],
        runtime="northbound_webhooks",
    ),
    SinkTypeOut(
        id="webhook-memory",
        kind="bridge",
        display_name="Webhook → memory receiver",
        description=(
            "ingestion-webhook-sink accepts a signed delivery and re-runs the "
            "governed pipeline into the configured memory sink."
        ),
        governed=True,
        status="available",
        config_schema=_obj(
            {
                "corpus": {
                    "type": "string",
                    "description": "Target corpus for the governed ingest.",
                }
            },
            required=["corpus"],
        ),
        secret_fields=["secret"],
        runtime="ingestion_webhook_sink",
    ),
    SinkTypeOut(
        id=CONNECTION_WRITE_SINK,
        kind="push",
        display_name="Write to a connection",
        description=(
            "Invoke another connection's write or action capability once per "
            "record — the bi-directional sink (pipelines.md P4). Interpolates "
            "{{field}} placeholders from each record into the capability input, "
            "and honours the target connector's approval gates."
        ),
        # The pipeline's own dlp/classify steps (P5) still run before the
        # records are mapped, but the *ingestion* transform (chunk · cite ·
        # ACL) does not — this writes into a live system, not into memory.
        governed=False,
        status="available",
        config_schema=_obj(
            {
                "connection_id": {
                    "type": "string",
                    "description": "Target connection to write to.",
                },
                "capability": {
                    "type": "string",
                    "description": (
                        "Write or action capability to invoke on the target. "
                        "A read-only capability is rejected at save time."
                    ),
                },
                "map": {
                    "type": "object",
                    "description": (
                        "Capability input, with {{field}} placeholders resolved "
                        'per record, e.g. {"short_description": "{{title}}"}.'
                    ),
                },
                "max_writes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_WRITES_CEILING,
                    "description": (
                        "Cap on records written per run — the blast-radius "
                        "limit for a source that suddenly returns thousands."
                    ),
                },
            },
            required=["connection_id", "capability"],
        ),
        secret_fields=[],
        runtime="connection_write",
    ),
    # --- Candidate memory sinks (§4.1) ---
    SinkTypeOut(
        id="pgvector",
        kind="memory",
        display_name="pgvector",
        description="Vectors in Postgres — zero new infra; a strong default durable memory sink.",
        governed=True,
        status="planned",
        config_schema=_obj(
            {"dsn": {"type": "string", "description": "Postgres DSN / host."}},
            required=["dsn"],
        ),
        secret_fields=["password"],
        runtime="memory_backend",
    ),
    SinkTypeOut(
        id="qdrant",
        kind="memory",
        display_name="Qdrant",
        description="Dedicated vector DB with rich payload filtering and hybrid search.",
        governed=True,
        status="planned",
        config_schema=_obj(
            {
                "url": {"type": "string"},
                "collection": {"type": "string"},
            },
            required=["url", "collection"],
        ),
        secret_fields=["api_key"],
        runtime="memory_backend",
    ),
    SinkTypeOut(
        id="weaviate",
        kind="memory",
        display_name="Weaviate",
        description="Vector DB with hybrid (keyword + vector) search and modules.",
        governed=True,
        status="planned",
        config_schema=_obj({"url": {"type": "string"}}, required=["url"]),
        secret_fields=["api_key"],
        runtime="memory_backend",
    ),
    SinkTypeOut(
        id="pinecone",
        kind="memory",
        display_name="Pinecone",
        description="Managed vector DB; per-namespace isolation maps to (tenant, corpus).",
        governed=True,
        status="planned",
        config_schema=_obj(
            {
                "index": {"type": "string"},
                "environment": {"type": "string"},
            },
            required=["index"],
        ),
        secret_fields=["api_key"],
        runtime="memory_backend",
    ),
    SinkTypeOut(
        id="opensearch",
        kind="memory",
        display_name="OpenSearch / Elasticsearch",
        description="Full-text + vector — good when keyword search matters as much as semantic.",
        governed=True,
        status="planned",
        config_schema=_obj(
            {
                "url": {"type": "string"},
                "index": {"type": "string"},
            },
            required=["url", "index"],
        ),
        secret_fields=["password"],
        runtime="memory_backend",
    ),
    SinkTypeOut(
        id="neo4j",
        kind="memory",
        display_name="Neo4j",
        description=(
            "A graph sink for entity/relationship retrieval — an alternative "
            "to Cognee's graph."
        ),
        governed=True,
        status="planned",
        config_schema=_obj({"uri": {"type": "string"}}, required=["uri"]),
        secret_fields=["password"],
        runtime="memory_backend",
    ),
    SinkTypeOut(
        id="redis",
        kind="memory",
        display_name="Redis (RediSearch)",
        description="Low-latency vector cache tier for hot corpora.",
        governed=True,
        status="planned",
        config_schema=_obj({"url": {"type": "string"}}, required=["url"]),
        secret_fields=["password"],
        runtime="memory_backend",
    ),
    # --- Candidate stream sinks (§4.2) ---
    SinkTypeOut(
        id="snowflake",
        kind="stream",
        display_name="Snowflake",
        description="Land records in the warehouse for analytics.",
        governed=False,
        status="planned",
        config_schema=_obj(
            {
                "account": {"type": "string"},
                "database": {"type": "string"},
                "table": {"type": "string"},
            },
            required=["account", "table"],
        ),
        secret_fields=["password"],
        runtime="stream_consumer",
    ),
    SinkTypeOut(
        id="bigquery",
        kind="stream",
        display_name="BigQuery",
        description="Serverless warehouse landing zone for records.",
        governed=False,
        status="planned",
        config_schema=_obj(
            {
                "project": {"type": "string"},
                "dataset": {"type": "string"},
                "table": {"type": "string"},
            },
            required=["project", "dataset", "table"],
        ),
        secret_fields=["service_account_json"],
        runtime="stream_consumer",
    ),
    SinkTypeOut(
        id="s3-parquet",
        kind="stream",
        display_name="S3 / GCS (Parquet)",
        description="Cheap, replayable data-lake landing zone in columnar files.",
        governed=False,
        status="planned",
        config_schema=_obj(
            {
                "bucket": {"type": "string"},
                "prefix": {"type": "string"},
            },
            required=["bucket"],
        ),
        secret_fields=["access_key_id", "secret_access_key"],
        runtime="stream_consumer",
    ),
    SinkTypeOut(
        id="iceberg",
        kind="stream",
        display_name="Iceberg / Delta Lake",
        description="Lakehouse tables with schema evolution and time travel.",
        governed=False,
        status="planned",
        config_schema=_obj(
            {
                "catalog": {"type": "string"},
                "table": {"type": "string"},
            },
            required=["table"],
        ),
        secret_fields=[],
        runtime="stream_consumer",
    ),
    # --- Candidate push / SaaS sinks (§4.3) ---
    SinkTypeOut(
        id="slack",
        kind="push",
        display_name="Slack / Teams",
        description="Notify a channel on run outcomes or new records via a thin receiver.",
        governed=False,
        status="planned",
        config_schema=_obj(
            {"channel": {"type": "string"}}, required=["channel"]
        ),
        secret_fields=["bot_token"],
        runtime="northbound_webhooks",
    ),
    SinkTypeOut(
        id="servicenow-out",
        kind="push",
        display_name="ServiceNow / Jira",
        description=(
            "Create or update records downstream — often via the connector's own "
            "write capability (see the connection.write sink, pipelines.md P4)."
        ),
        governed=False,
        status="planned",
        config_schema=_obj({"table": {"type": "string"}}, required=["table"]),
        secret_fields=[],
        runtime="northbound_webhooks",
    ),
]


def sink_type_ids() -> set[str]:
    """Valid ``sink_type`` values a pipeline may reference.

    Used by the pipelines router to reject unknown sink refs at write time.
    """

    return {s.id for s in _SINKS}


@router.get(
    "/types",
    response_model=list[SinkTypeOut],
    summary="List sink types a pipeline can write to (the sink palette).",
)
async def list_sink_types(
    kind: str | None = Query(
        default=None, description="Filter by sink kind (memory|stream|push|bridge)."
    ),
    status: str | None = Query(
        default=None, description="Filter by availability (available|planned)."
    ),
) -> list[SinkTypeOut]:
    """Static catalogue; a cheap re-scan on every call is fine.

    Filters are lenient plain strings (not enums) so the param serialises to
    a nullable string in OpenAPI — an unknown value simply matches nothing
    rather than 422-ing, matching the runs router's filter convention.
    """

    out = _SINKS
    if kind is not None:
        out = [s for s in out if s.kind == kind]
    if status is not None:
        out = [s for s in out if s.status == status]
    return out


__all__ = [
    "CONNECTION_WRITE_SINK",
    "SinkKind",
    "SinkStatus",
    "SinkTypeOut",
    "router",
    "sink_type_ids",
]
