# dlq-replay

Consumer of the runtime plane's `cf.dlq.*` topics with a small FastAPI
admin surface to inspect, replay, and discard poison records.

## Wire compatibility

Every DLQ message is a JSON envelope of the exact shape
`runtime_worker.kafka.encode_dlq` produces:

```json
{
  "request": { ... full RunRequest ... },
  "result":  { ... failed RunResult ... }
}
```

`dlq-replay` imports `runtime-worker`'s serialisation helpers directly,
so it will never drift from the producer format.

## Endpoints

- `GET  /v1/dlq`                          list DLQ entries with filters
- `GET  /v1/dlq/{id}`                     read one entry
- `POST /v1/dlq/{id}/replay`              re-emit onto `cf.runs.{connector}`
                                          with a `replayed_from` marker
- `POST /v1/dlq/{id}/discard`             mark an entry as discarded
- `GET  /v1/dlq/healthz`                  liveness

`id` is stable per envelope (`{connector}:{run_id}`), so operators can
safely bookmark and reference entries in tickets.

## Backends

Slice 5.5 ships:

- **In-memory backend** (default). Perfect for tests and the e2e that
  drives a poison record through `runtime-worker` -> DLQ -> `dlq-replay`.
- **Kafka backend** behind the `[kafka]` extra. A single `aiokafka`
  consumer subscribes to `cf.dlq.*` and pushes each envelope through
  the same in-memory store, so admin routes are identical either way.
