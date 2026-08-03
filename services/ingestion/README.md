# ingestion

Phase 13: Enterprise Memory ingestion plane.

## Shape

The service owns the backfill/delta workflow for every corpus that a
connector declares under its manifest's ``ingestion:`` block. It does
**not** own embedding or vector storage -- those are routed via
LiteLLM to whichever Enterprise Memory pool the tenant's residency
policy pins.

## Modules

- ``ingestion.source`` -- ``Source`` protocol: what a connector
  supplies at the ingestion boundary (paged records + cursor state).
- ``ingestion.record`` -- the ``IngestedRecord`` / ``IngestedChunk``
  models with ACL + citation metadata.
- ``ingestion.memory`` -- ``EnterpriseMemoryPort`` protocol + an
  in-memory fake used by tests and integration harnesses.
- ``ingestion.workflow`` -- ``backfill_workflow`` and
  ``delta_workflow`` as plain async functions. A future
  ``ingestion.adapters.temporal`` module will register them as
  activities/workflows; for now the plain-function shape keeps them
  testable without a Temporal server.
- ``ingestion.acl`` -- ACL scope translation (source-native strings to
  a normalised principal set) and query-time enforcement helpers.

## Workflow id

``ingest.{tenant}.{connector}.{corpus}`` -- per roadmap. The workflow
id is deterministic so restarts idempotently resume from the last
checkpointed cursor.
