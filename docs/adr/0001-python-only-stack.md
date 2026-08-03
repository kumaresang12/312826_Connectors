# ADR-0001: Python-only implementation stack

- **Status:** Accepted
- **Date:** 2025-01-15
- **Deciders:** Platform architecture

## Context

The blueprint in `docs/architecture/deep-research-report.md` originally suggested a
polyglot stack (Java Spring Boot for the control plane, Go for hot-path
workers, Python only for ML-adjacent tooling). That maximises per-plane
performance but triples the build, dependency, packaging, and hiring
surface for a team that already writes Python for its data and AI work.

Two forces override the polyglot argument:

1. Every connector author on the platform will already be writing Python.
   Forcing them to jump into a Java control plane or a Go runtime shim to
   debug end-to-end issues creates a cliff that a single-language stack
   removes.
2. Modern async Python (`asyncio`, `httpx`, `asyncpg`, `aiokafka`,
   `grpc.aio`) closes most of the throughput gap for the I/O-bound work
   connectors actually do; the remaining CPU-bound cases (compression,
   hashing, parquet) are handled by C-extension libraries.

## Decision

The entire framework is implemented in **Python 3.11+**, across all four
planes: control plane, runtime plane, schema/data plane, and northbound
exposure plane. No Java, no Go, no Node in first-party services.

Concrete stack choices that follow from this:

- **Control / northbound APIs:** FastAPI + Pydantic v2.
- **Runtime workers:** `asyncio` + `grpc.aio`.
- **Async backbone:** Kafka via `aiokafka` (Phase 2 default) and, from
  Phase 7 onward, **NATS JetStream** via `nats-py` — both sit behind the
  same `cf_bus.Bus` abstraction (`libs/cf-bus`) so deployments switch
  by flipping `CF_..._BUS_BACKEND`. `confluent-kafka-python` remains an
  option where librdkafka features are required.
- **Persistence:** PostgreSQL via SQLAlchemy 2.x async + Alembic.
- **Orchestration:** Kubernetes; workflows via `temporalio` Python SDK.
- **Secrets:** HashiCorp Vault via `hvac`.
- **Identity:** SPIFFE / SPIRE with the Python workload API bindings.
- **Observability:** OpenTelemetry Python + Prometheus client + Loki
  (via structured JSON logs) + Jaeger.

Third-party binaries we operate but do not write (Kafka, Vault, SPIRE
server, Temporal server, Postgres) are exempt — this ADR governs
first-party code only.

## Consequences

- **Pro:** Single toolchain (`uv`), single test framework (`pytest`),
  single lint/format story (`ruff` + `mypy`), single mental model for
  contributors.
- **Pro:** Connector authors can step-debug from their capability into
  the runtime and, if needed, into the control plane without changing
  languages.
- **Con:** Some raw throughput ceilings will be lower than a Go worker.
  Mitigation is architectural: horizontal scale-out, one connector per
  worker deployment on hot paths, and offloading CPU-heavy transforms to
  C-extension libraries or to a sidecar.
- **Con:** GIL-bound CPU work in a single worker process. Mitigation:
  the runtime is I/O-bound by design; genuine CPU work uses process
  pools or moves to a dedicated capability.

Revisit this ADR only if a measured hot path proves un-fixable inside
Python; write a new ADR that supersedes this one rather than adding a
second language ad hoc.