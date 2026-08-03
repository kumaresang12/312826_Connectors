# Prioritized Hardening Plan — Resilience & Fault Tolerance at TB Scale

> **Question that prompted this:** *"We need to be resilient and fault tolerant — there
> might be terabytes of data requested and brought in via connectors. Are we resilient?"*

**Short verdict.** The resilience *primitives* are strong (durable cursors, DLQ, at-least-once
Kafka, rate-limit backoff, idempotent upserts). But there are **two distinct data paths**, and
only one is built for volume. Bounded on-demand reads/events are resilient today; **terabyte
bulk ingestion needs the hardening below before we can claim TB-scale fault tolerance.**

---

## The critical distinction: two data paths

### Path A — runtime `:execute` path (tool calls / on-demand reads)
Used by MCP `tools/call` and the console "run capability". It **buffers the entire result set in
memory** and ships it as a *single* Kafka message.

```text
services/runtime-worker/src/runtime_worker/executor.py  (~L258–281)
    records: list[dict[str, object]] = []
    async for record in plugin.execute(context, config, plan):
        records.append(record)
    ... RunResult(records=records) -> cf.results.<connector>
```

- **Correct only for bounded reads** (a page of issues, one S3 object, one incident).
- **Breaks at TB scale**: OOMs the worker and exceeds Kafka `max.message.bytes` (~1 MB default).
- **Risk today**: nothing prevents someone triggering a bulk capability (e.g. `sync_documents`)
  through this path.

### Path B — ingestion workflow (bulk → Enterprise Memory)
Built for volume. Streams page-by-page, never holds the corpus in memory.

```text
services/ingestion/src/ingestion/workflow.py  (~L198–211)
    async for page in source.pages(since=since):
        for record in page.records:
            await _process_record(record, ...)   # parse->chunk->classify->DLP->upsert
        if page.next_cursor is not None:
            outcome.last_cursor = page.next_cursor
```

- Memory-bounded (one page at a time), idempotent upserts (by `doc_id`/`chunk_id`),
  cursor checkpointed at page boundaries.
- **This is the correct TB lane** for SharePoint / ServiceNow / S3 batch connectors.

---

## What is genuinely resilient today (verified in code)

| Capability | Where | Notes |
|---|---|---|
| Durable cursors / resume | each connector + `runtime_worker/checkpoints/store.py` | slot LSN, Graph `@odata.deltaLink`, S3 continuation token, `sys_updated_on`. Crash resumes from last checkpoint. |
| Error taxonomy → DLQ | `runtime_worker/executor.py`, `kafka.py` | `RetryableError`=external (excluded from SLO burn); `TerminalError`/unknown → `cf.dlq.<connector>` with original request; `dlq-replay` service exists. |
| At-least-once Kafka | `runtime_worker/kafka.py` | manual commit *after* processing, `auto_offset_reset=earliest`; idempotent producer + `acks=all` for results/DLQ. |
| Rate-limit backoff | `cf_sdk/retry.py`, `scheduler/service.py` | `RateLimitedError.retry_after_seconds` honored by full-jitter `RetryPolicy`; per-`(tenant,connector)` token bucket. |
| Bounded memory per record | S3 connector, `max_events` caps | S3 body caps at 1 MiB w/ truncation; pagination streamed, not slurped. |
| Horizontal scale + lag signal | worker replicas | Kafka consumer-group scaling; `cf_kafka_consumer_lag` exported per partition. |
| Defense-in-depth | `executor.py` | token-passthrough scrub, policy gate, JIT credentials, per-run deadline in context. |

---

## Gaps that matter for TB scale (ranked)

### P0 — Bulk must never use Path A (buffering `:execute`)
- **Problem:** buffers all records + single Kafka message → OOM + oversize message.
- **Fix:** guardrail on the executor/plan that refuses "bulk" capabilities on the `:execute`
  path, plus a **streaming sink** (emit incrementally to object store / Enterprise Memory
  instead of one `RunResult`). Route bulk exclusively through Path B.
- **Targets:** `services/runtime-worker/src/runtime_worker/executor.py`,
  `runtime_worker/bus.py` (Sink), capability spec (`bulk`/`streaming` hint).
- **Effort:** M. **Impact:** prevents the single worst failure mode.

### P1 — Ingestion workflow is not Temporal-backed yet
- **Problem:** the workflow is a plain async runner (code says a Temporal adapter comes later).
  Cursor checkpoints give coarse resume, but there is **no durable orchestration, heartbeating,
  or activity-level retry** if the worker dies mid-page.
- **Fix:** register `backfill_workflow` / `delta_workflow` as Temporal workflow + activities;
  deterministic `workflow_id` already exists (`ingest.{tenant}.{connector}.{corpus}`).
- **Targets:** `services/ingestion/src/ingestion/workflow.py` (+ Temporal adapter/worker).
- **Effort:** L. **Impact:** true durable resume for long bulk runs.

### P2 — No automatic cross-run retry
- **Problem:** worker emits `retryable_error` and delegates re-enqueue to "the scheduler", but
  the `scheduler` service is a **token-bucket rate limiter, not a retry orchestrator**. Retry
  *within* a run works (`retry_async`); retry *of a whole failed run* does not.
- **Fix:** add a retry/re-enqueue consumer for `cf.results.<connector>` that re-publishes
  `retryable_error` runs with incremented `attempt`, exponential backoff, and a max-attempts cap
  before diverting to DLQ.
- **Targets:** new `retry-orchestrator` consumer (or extend scheduler), `RunRequest.attempt`.
- **Effort:** M. **Impact:** transient upstream outages self-heal.

### P3 — Run deadline is advisory
- **Problem:** `RunContext.deadline` is passed in but `execute()` isn't wrapped in a hard
  timeout; a hung upstream won't be force-cancelled.
- **Fix:** wrap `plugin.execute(...)` in `asyncio.wait_for` / deadline-aware cancellation in the
  executor; surface as `RetryableError` on timeout.
- **Targets:** `services/runtime-worker/src/runtime_worker/executor.py`.
- **Effort:** S. **Impact:** bounds worst-case run latency; frees stuck slots.

### P4 — Sequential per-record ingestion (throughput ceiling)
- **Problem:** records within a page are processed one-by-one; embeddings/upserts aren't batched
  or concurrent. Correct, but a throughput ceiling at TB scale.
- **Fix:** bounded-concurrency fan-out per page (`asyncio.Semaphore`) + batched embed/upsert.
- **Targets:** `services/ingestion/src/ingestion/workflow.py` (`_run`, `_process_record`).
- **Effort:** M. **Impact:** raises sustained ingest throughput.

### P5 — Partition fan-out isn't automatic
- **Problem:** plans carry `partitions`, but parallelism requires the scheduler to emit
  per-partition run requests; connectors mostly use `partitions[0]`.
- **Fix:** scheduler emits one `RunRequest` per partition; workers process partitions in
  parallel across replicas; checkpoint is already per-`partition_key`.
- **Targets:** scheduler dispatch, `ExecutionPlan.partitions` consumers.
- **Effort:** L. **Impact:** horizontal throughput for large corpora / tables.

---

## Suggested sequencing

1. **P0 + P3** (fast, highest safety) — stop the OOM footgun and bound run latency.
2. **P1** — durable orchestration for long bulk runs.
3. **P2** — self-healing retries for transient failures.
4. **P4 + P5** — throughput scaling once correctness/durability are locked.

## Definition of done ("resilient at TB scale")

- [ ] Bulk capabilities cannot execute on the buffering `:execute` path (P0).
- [ ] Bulk ingestion streams to a sink with no unbounded in-memory accumulation (P0).
- [ ] Long-running ingestion resumes automatically after worker death (P1).
- [ ] Retryable runs self-heal with capped exponential backoff before DLQ (P2).
- [ ] Every run honors a hard deadline (P3).
- [ ] Ingestion throughput scales via per-page concurrency + partition fan-out (P4/P5).
- [ ] Load test: sustained multi-TB corpus ingest with induced worker kills + upstream
      429/5xx, ending with zero data loss (at-least-once + idempotent upsert) and complete
      resume.
