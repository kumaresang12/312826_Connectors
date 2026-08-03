# scheduler

Runtime-plane scheduler for the connector framework.

## What it does

- Accepts run submissions (`SchedulerService.submit`).
- Consults a token-bucket rate limiter per `(tenant, connector)` before
  enqueueing.
- Hands accepted runs to a `Sink`-shaped downstream (the runtime worker's
  ``Source`` in production; ``InMemoryBus`` in tests).
- Rejects overloads with a typed ``RateLimitedError`` so callers know
  to retry with backoff rather than treating the failure as terminal.

## Layout

    src/scheduler/
      buckets.py   # TokenBucket + BucketStore Protocol + InMemoryBucketStore
      service.py   # SchedulerService (submit + accept)
      settings.py  # SchedulerSettings (env-driven config)

## Status

- **Slice 2.8 (this commit).** In-memory token bucket + submit API.
- **Future.** Redis-backed bucket store (behind the ``[redis]`` extra),
  Kafka producer sink (uses ``runtime_worker.KafkaSink`` unchanged),
  northbound HTTP layer (Phase 3).
