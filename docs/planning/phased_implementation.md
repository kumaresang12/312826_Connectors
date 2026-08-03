# Phased Implementation Plan — Python Connector Framework

> **Scope.** This document translates `docs/architecture/deep-research-report.md` into an executable, phased engineering plan. Per project decision, **the entire stack is Python** — no Java, no Go — across the control plane, runtime workers, and northbound exposure. All architectural decisions from the research (four-plane split, canonical runtime contract, at-least-once + idempotent sinks, MCP as one northbound facade among several) are preserved; only the implementation languages/frameworks change.

## 0. Guiding constraints

- **Language.** Python 3.12+ everywhere. No JVM services, no Go services.
- **Delivery semantics.** At-least-once with idempotent sinks by default; exactly-once is a per-capability opt-in (transactional outbox + CDC, or Kafka EOS within a Kafka-only flow).
- **Canonical runtime contract.** Every connector implements `spec`, `validate`, `discover`, `plan`, `execute`, `checkpoint`, `health`, `upgrade`, `teardown`, plus optional traits (`pagination`, `cdc`, `batching`, `streaming`, `chunking`).
- **Four planes.** Control plane, runtime plane, schema/data plane, northbound exposure plane — deployed and scaled independently.
- **Concurrency model.** `asyncio` first (I/O-bound connectors dominate); a `ProcessPoolExecutor` escape hatch for CPU-bound transforms; workers scale horizontally under Kubernetes rather than by thread count.
- **Async backbone target.** **NATS JetStream** is the target event backbone for connector-emitted events (subjects `conn.<connector>.<tenant>.<event>`, `Nats-Msg-Id` dedup, per-subject ordering, per-connector DLQ streams) per `docs/connectors-requirement/connector_build_requirements.md` §0. Kafka remains in place for the internal DLQ and telemetry topics landed in Phases 2–5 and is migrated to JetStream in **Phase 7**.

## 0a. Reconciliation with `connector_build_requirements.md`

> **Source of truth for connectors.** `docs/connectors-requirement/connector_build_requirements.md` is the authoritative specification for the ~40 connectors this framework must eventually support. It was written after Phases 0–6 landed and reveals ten deltas between what the framework provides today and what those connectors demand. This section enumerates the deltas; new **Phases 7–14** below deliver the missing subsystems in wave order. **No connector scaffolding proceeds until the phase that owns the subsystem it depends on has shipped.**

| # | Delta | Roadmap today | Requirements doc | Closed by |
|---|---|---|---|---|
| 1 | Async backbone | Kafka + `aiokafka` | **NATS JetStream** subjects, dedup, per-subject ordering, DLQ streams | Phase 7 |
| 2 | MCP tool plane | Curated whitelist facade (Phase 5.5) | **Primary agent surface**: streamable HTTP, OAuth 2.1 RS against Keycloak, tools namespaced `<connector>__<tool>` | Phase 8 |
| 3 | Policy plane | OPA only (egress / PII / rate-limit) | **OPA + OpenFGA** (ReBAC `tenant→connector→tool`); Rego bundles for SoD, residency, blast-radius, ring rollout, change windows | Phase 9 |
| 4 | Auth broker | Vault via `hvac`, per-run resolution | **Vault engines**: `oauth2_client_credentials`, `aws_iam_sts` (STS/IRSA), `vault_dynamic` (DB/PKI), KV; **anti-token-passthrough** rule; JIT credential mint | Phase 10 |
| 5 | Approvals & JIT | Absent | **Teams Adaptive Card** approval + short-TTL Vault credential mint gated on approval token | Phase 11 |
| 6 | DLP / residency (P-16) | Absent | Residency-pinned egress pools per manifest; inline PII scanner on ingestion **and** on tool outputs entering agent context; cross-border block as OPA data | Phase 12 |
| 7 | Enterprise Memory ingestion | Absent | Temporal-orchestrated backfill+delta → parse → layout-aware chunk (384/64) → sensitivity classify → **ACL capture per document** → embed → upsert with citation | Phase 13 |
| 8 | Wave-graduation workflow | Absent | Foundation → W1 → W2 → W3 graduation gated by eval-harness | Phase 14 |
| 9 | Metadata schema | `Capability` / `ConnectorPackage` lacked classification, blast, gate, hints, SoD, residency, wave | Every register entry declares these | **This commit** (`cf_core` extension; see §3.0a below) |
| 10 | Model gateway (LiteLLM) | Out of scope for this repo | Residency-pinned routing, in-region models, per-tenant budgets | Adjacent platform team; framework consumes via northbound |

**Metadata additions in this commit** (`libs/cf-core`, backwards-compatible; all fields optional with lowest-privilege defaults):

- `Capability`: `classification` (`READ` / `WRITE` / `ACTION` / `EVENT`), `blast_radius`, `gate` (`AUTO` / `POLICY` / `HUMAN` / `JIT`), `hints`, `sod_tags`, `wave_target`.
- `ConnectorPackage`: `domain`, `residency` (`ResidencyPolicy` with data classes, egress pools, cross-border block), `wave_target`.
- Invariant enforced at model construction: `classification == ACTION` requires `gate ∈ {HUMAN, JIT}`.
- Pre-reconciliation connectors and test fixtures keep validating unchanged (`classification` defaults to `None`, which bypasses the invariant).

## 1. Canonical Python stack

| Concern | Python choice | Notes |
| --- | --- | --- |
| Control plane API | **FastAPI** + **Uvicorn** (Gunicorn workers in prod) | OpenAPI generation is free; matches our "OpenAPI is a first-class contract" principle. |
| Northbound REST facade | **FastAPI** | Reuses the same server framework; separate service, separate deploy. |
| Northbound MCP facade | **`mcp`** (official Python SDK) | Exposes selected capabilities as MCP tools/resources/prompts. |
| Internal RPC (scheduler ↔ workers) | **grpc.aio** + **`protobuf`** / **`grpcio-tools`** | Preserves the `ConnectorRuntime` proto contract from the report. |
| Runtime workers | **asyncio** + **`httpx`** (REST), **`asyncpg`** (DB), **`aiokafka`** (Kafka), **`aiofiles` / `asyncssh`** (files/SFTP) | Uniform `async def` capability implementations. |
| Task orchestration | **Celery** (Redis or RabbitMQ broker) for coarse-grained jobs; **`arq`** as a lightweight asyncio-native alternative for high-throughput inner loops | Two-tier: Celery for scheduling, arq for hot paths. Decision recorded per-connector-family, not platform-wide. |
| Workflow durability | **Temporal Python SDK** (`temporalio`) for long-running, checkpointed workflows | Replaces bespoke saga code; interoperates with our checkpoint store. |
| Metadata store | **PostgreSQL 16** via **SQLAlchemy 2.x** (async) + **Alembic** migrations | System of record for catalog, versions, tenants, RBAC, checkpoints. |
| Async backbone | **Kafka** via **`aiokafka`** (pure Python) or **`confluent-kafka-python`** (librdkafka, higher throughput) | Choice per workload; both wire-compatible. |
| Schema registry | **Confluent Schema Registry** accessed via **`confluent-kafka[avro,json,protobuf]`** | Avro/Protobuf/JSON Schema all supported. |
| Secrets | **HashiCorp Vault** via **`hvac`** | AppRole or Kubernetes auth; short-TTL dynamic secrets preferred. |
| Identity | **SPIFFE/SPIRE** via **`py-spiffe`** for workload SVIDs and mTLS between planes | |
| Orchestration | **Kubernetes** (Helm charts per plane); HPA on queue depth / RPS | |
| Observability | **OpenTelemetry Python SDK** (traces, metrics, logs) → **Prometheus** + **Jaeger** + **Loki** | `structlog` for structured logs; auto-instrumentation for FastAPI, httpx, SQLAlchemy, aiokafka, grpc. |
| Validation / models | **Pydantic v2** everywhere — manifests, capability I/O, config, API bodies | Single source of truth for schemas. |
| Manifest & config | YAML (Pydantic-parsed); `pyproject.toml` for connector packages | |
| Packaging | Connector packages = Python wheels + a `connector.yaml` manifest, distributed via a private index (**devpi** or a plain S3-backed PEP 503 repo) | Signed with **Sigstore** (`sigstore-python`) for provenance. |
| Testing | **pytest** + **pytest-asyncio** + **Testcontainers-Python** + **respx** (HTTPX mocking) + **schemathesis** (contract fuzzing against OpenAPI) | |
| CI | GitHub Actions matrix (Python × connector × target-system versions) | |
| Lint / format / types | **Ruff**, **Black**, **Mypy** (strict on core, gradual on connectors) | |

## 2. Repository / service layout

A single monorepo with per-service Python packages; each service is independently deployable.

```
connector-framework/
  pyproject.toml                    # workspace root, uv/hatch workspaces
  libs/
    cf-core/                        # shared: manifest models, contracts, errors, telemetry helpers
    cf-sdk/                         # ConnectorPlugin base class, capability traits, test harness
    cf-proto/                       # generated grpc stubs from connectors/runtime/v1
    cf-schemas/                     # Pydantic + Avro/JSON Schema for canonical records
  services/
    control-plane-api/              # FastAPI: catalog, packages, tenants, RBAC, policy
    schema-registry-proxy/          # thin FastAPI wrapper enforcing our compat rules
    scheduler/                      # asyncio + Temporal worker; dispatches ExecuteRequests
    runtime-worker/                 # grpc.aio server implementing ConnectorRuntime
    northbound-rest/                # FastAPI: /v1/connections/{id}/actions/{cap}
    northbound-mcp/                 # MCP server exposing selected capabilities
    dlq-replay/                     # consumer of DLQ topics with replay endpoints
  connectors/
    salesforce-orders/              # example declarative REST connector
    postgres-cdc/                   # example CDC adapter connector
    ...
  deploy/
    helm/                           # one chart per service
    k8s/                            # kustomize overlays per env
  tests/
    conformance/                    # runs the canonical contract against any connector
    e2e/
```

## 3. Phased roadmap

The phases below map 1:1 to the roadmap table in the research report; each phase lists concrete Python deliverables, exit criteria, and the primary risks to watch.

---

### Phase 0 — Foundation (weeks 1–4)

**Objective.** Freeze the contracts before writing the platform.

**Deliverables.**
- ADRs (Architecture Decision Records) under `docs/adr/` covering: language = Python, four-plane split, at-least-once default, canonical runtime contract, package format (wheel + `connector.yaml`), signing (Sigstore).
- `libs/cf-core`: Pydantic v2 models for `ConnectorPackage`, `Capability`, `ConnectionConfig`, `ExecutionPlan`, `Checkpoint`, `HealthReport`, `RuntimeState`, `UpgradePlan`.
- `libs/cf-proto`: `connectors/runtime/v1/runtime.proto` (from the report) + generated `grpc.aio` stubs.
- Delivery-semantics matrix (Markdown table in `docs/`) mapping each capability trait to its guarantee.
- Security model doc: SPIFFE identities per plane, Vault paths, RBAC roles.

**Exit criteria.** ADR set approved; `cf-core` and `cf-proto` published to the internal index; a stub `ConnectorPlugin` abstract base class in `cf-sdk` compiles and its 9 lifecycle methods are covered by type tests.

**Risks.** Over-designing the manifest. Mitigation: lock v1 to what one REST and one DB connector actually need; version the schema.

---

### Phase 1 — Core control plane (weeks 5–12)

**Objective.** Governance backbone that can register, version, sign, and policy-check connector packages.

**Deliverables.**
- `services/control-plane-api` (FastAPI):
  - `POST /v1/packages` — upload wheel + manifest; validates against `cf-core` models; SemVer + backward-compat check against previous version.
  - `GET /v1/packages/{name}/versions` — catalog listing with lifecycle state (`draft`/`verified`/`published`/`deprecated`/`retired`).
  - `POST /v1/tenants`, `/v1/rbac/*` — tenant + role management.
  - `POST /v1/policies/evaluate` — thin wrapper around **OPA** (via `opa-python-client`) evaluating egress, PII, and rate-limit profiles.
  - `POST /v1/secrets/refs` — registers a `vault://...` reference; never stores the secret itself.
- SQLAlchemy 2.x async models + Alembic migrations for: `packages`, `package_versions`, `tenants`, `roles`, `policies`, `secret_refs`, `audit_log`.
- Publishing pipeline (GitHub Actions reusable workflow): build wheel → run conformance tests → `sigstore-python` sign → push to private index → register with control plane.
- **`cf-schemas`** wired to the schema-registry-proxy for Avro/JSON Schema registration with compatibility enforcement (`BACKWARD` by default).

**Exit criteria.** A connector package can be built, signed, uploaded, versioned, policy-checked, and listed via the API. Attempting to publish a breaking change without a major version bump is rejected. All endpoints have OpenAPI-driven contract tests via **schemathesis**.

**Risks.** Policy engine sprawl. Mitigation: OPA-only; no bespoke policy DSL.

---

### Phase 2 — Core runtime plane (weeks 9–18, overlaps Phase 1)

**Objective.** A general execution engine that runs any conforming connector.

**Deliverables.**
- `libs/cf-sdk`:
  - `ConnectorPlugin` ABC with the 9 lifecycle methods.
  - Trait mixins: `SupportsPagination`, `SupportsCDC`, `SupportsBatching`, `SupportsStreaming`, `SupportsChunking`.
  - Retry / backoff helper built on **`tenacity`** with jittered exponential backoff; retryable-vs-terminal error taxonomy.
  - Rate-limit / connection-pool helpers on top of `httpx.AsyncClient` and `asyncpg.Pool`.
  - `RunContext` object carrying tenant id, trace id, idempotency key, secret resolver, checkpoint handle, OTel span.
- `services/runtime-worker`:
  - `grpc.aio` server implementing `ConnectorRuntime.Execute` (unary) and, in a follow-up, a streaming variant.
  - Loads connector wheels dynamically via **`importlib.metadata`** entry points (`connector_framework.plugins`); no service restarts to add a connector.
  - Ephemeral secret resolution: on each `Execute`, calls Vault via `hvac` with the worker's SPIFFE SVID; caches per-run only.
  - Checkpoint store: writes `next_checkpoint` blobs to PostgreSQL (`checkpoints` table, keyed by `(tenant, connector, capability, partition)`).
  - DLQ: on terminal failure, produces to a Kafka topic `cf.dlq.{connector}` with the original input, error, and trace id.
  - OTel auto-instrumentation for `grpc.aio`, `httpx`, `asyncpg`, `aiokafka`.
- `services/scheduler`:
  - Temporal workflow (`temporalio`) per run, calling the runtime worker via gRPC activities.
  - Backpressure: token-bucket per `(tenant, connector)` in Redis (**`redis.asyncio`**).
- Conformance test suite (`tests/conformance/`) that any connector wheel must pass: contract shape, idempotency under retry, checkpoint resumability, health-probe truthfulness, teardown cleanliness.

**Exit criteria.** One connector each in the REST, DB, queue, file, and stream classes passes conformance and runs end-to-end via the scheduler. p99 dispatch overhead (scheduler → worker → return) under 50 ms with no external system in the loop.

**Risks.** Python cold-start / import overhead when loading connector wheels. Mitigation: pre-warm worker pods with the packages they're pinned to; one connector per worker deployment when hot-path latency matters.

---

### Phase 3 — Northbound interfaces (weeks 15–22, overlaps Phase 2)

**Objective.** Expose the runtime to workflows, humans, and AI systems without leaking runtime internals.

**Deliverables.**
- `services/northbound-rest` (FastAPI):
  - `POST /v1/connections/{connectionId}/actions/{capability}` with `Idempotency-Key` header enforcement (idempotency table in Postgres with 24 h TTL).
  - Response envelope matching the report: `runId`, `status`, `deliverySemantics`, `traceId`, `result`.
  - Sync and async execution modes; async returns `202` + `runId`; `GET /v1/runs/{runId}` for polling.
- `services/northbound-mcp` (using the official **`mcp`** Python SDK):
  - Auto-generates MCP tools from the capability catalog.
  - Preserves Pinkfish-style **service-key tool-name prefixes** (`{serviceKey}.{capability}`) via an alias table so migrated workflows keep working.
  - Exposes selected artifacts as MCP **resources** (e.g. schemas, run logs) and prompt templates.
- Streaming/event API: a Kafka producer facade for capabilities whose `mode` is `stream` or `webhook`.

**Exit criteria.** A workflow tool in Pinkfish-compatible form can call a migrated capability through the MCP gateway with the original tool name and get the same response shape.

**Risks.** MCP spec drift. Mitigation: pin the `mcp` SDK version; wrap it behind our own `cf-mcp-adapter` module.

---

### Phase 4 — Migration wave from Pinkfish (weeks 20–30)

**Objective.** Land a compatibility path so existing Pinkfish integrations dual-run and can be cut over one family at a time.

**Deliverables.**
- **Inventory tool** (`tools/pinkfish-inventory/`, Python CLI): pulls service keys, tool names, connections, workflows, triggers, and Monitor baselines from Pinkfish APIs into a normalized JSON report.
- **OpenAPI importer**: converts a Pinkfish custom-integration OpenAPI spec into a declarative `ConnectorPackage` manifest (`spec.type: rest`, `source.openapiRef: ...`) and pushes it through the publishing pipeline.
- **Alias table** in the control plane: maps `{legacyServiceKey}.{legacyTool}` → `{newConnector}@{version}.{capability}`; enforced by the MCP gateway.
- **Shadow-mode runner**: given a connection, runs each invocation against both the Pinkfish endpoint and the new runtime in parallel, records both outputs, and produces a diff report (payload, latency, error class, checkpoint behavior). Uses `asyncio.gather` and a `difflib`-based structured comparator (JSON-aware).
- **Monitor comparison dashboards** in Grafana (Loki + Prometheus data sources).

**Exit criteria.** At least one production-equivalent Pinkfish integration family dual-runs cleanly with < 0.1 % payload divergence over a 7-day window.

**Risks.** Silent divergence on tokenized fields (timestamps, ids). Mitigation: field-level ignore rules in the comparator; explicit allow-list per capability.

---

### Phase 5 — Hardening and scale (weeks 28–38)

**Objective.** Production readiness under multi-tenant load.

**Deliverables.**
- **SLOs** per plane in Prometheus + Alertmanager:
  - Control plane API: 99.9 % availability, p99 < 300 ms.
  - Runtime dispatch overhead: p99 < 50 ms.
  - End-to-end run success rate: ≥ 99.5 % excluding external-system failures.
- **Autoscaling**: HPA on `kafka_consumer_lag` and `grpc_server_active_requests`; **KEDA** for queue-driven scaling.
- **Multi-tenant quotas**: enforced at the scheduler via Redis token buckets; visible in the control plane API.
- **Chaos tests** using **`chaos-toolkit`**: kill worker pods mid-run, revoke Vault leases, delay Kafka brokers; verify checkpoint resume and DLQ correctness.
- **Deprecation workflow**: automated notice on `deprecated` state; blocks new deployments on `retired`; audit log entries on every state transition.
- **Runbooks** for the top 15 alerts.

**Exit criteria.** Platform meets latency and error-budget targets in a staged load test at 3× projected peak; recovery-time objective (RTO) for a single-AZ failure ≤ 5 min.

**Risks.** Python GIL / event-loop starvation under bursty CPU work. Mitigation: `ProcessPoolExecutor` offload for known-heavy transforms; per-worker connector affinity.

---

### Phase 5.5 — Complete the promised surface (weeks 38–42)

**Objective.** Close the gap between the §2 monorepo diagram and what actually
ships. Phases 1–5 delivered the platform's control, runtime, northbound, and
hardening planes, but four boxes in the layout are still empty:
`services/schema-registry-proxy`, `services/dlq-replay`, `services/northbound-mcp`,
and the first concrete `connectors/` example. This slice lands them so the
tree matches the architecture before we pivot to developer acceleration.

Phase 5.5 is deliberately narrow — it adds *no* new capabilities to the
platform. Every service here is a thin façade over primitives that already
exist (schema registry client, DLQ topics, capability registry, ConnectorPlugin
base class). The value is surface completeness and a real end-to-end example
against which Phase 6's codegen and templates can be measured.

**Deliverables.**

- **`services/schema-registry-proxy`** — FastAPI service in front of the
  Confluent-compatible schema registry. Enforces our compatibility rules
  (`BACKWARD_TRANSITIVE` for canonical records, `FULL` for public event
  envelopes), stamps `tenant_id` on subject names, and refuses writes that
  would break a currently-`PUBLISHED` connector version. Reads are
  pass-through with a small in-process TTL cache. Metrics and audit-log
  hooks reuse `cf-telemetry` and the Phase 4 `AuditLog`.
- **`services/dlq-replay`** — aiokafka consumer of the `*.dlq` topics with a
  small FastAPI admin surface: `GET /v1/dlq` (list, filter by
  connector/tenant/reason), `POST /v1/dlq/{id}/replay` (re-emit onto the
  original topic with a `replayed_from` header), `POST /v1/dlq/{id}/discard`
  (tombstone with an audit entry). RBAC-gated through the control plane's
  existing policy engine; every action produces an `AuditLog` record.
- **`services/northbound-mcp`** — a Model Context Protocol server exposing a
  curated subset of connector capabilities as MCP tools. Tool descriptors
  are generated from the same capability registry the REST plane uses, so a
  capability marked `northbound: ["rest", "mcp"]` in its manifest appears in
  both surfaces automatically. Authentication reuses the northbound OIDC
  flow; policy checks route through `/v1/policies/evaluate` unchanged.
- **`connectors/salesforce-orders`** — the first shipped connector: a
  declarative REST package covering `discover`, `plan`, `execute (read)`,
  and `checkpoint` against the Salesforce REST API v59 Orders object. Uses
  `SupportsPagination` and `SupportsBatching`; ships with recorded `respx`
  cassettes and passes the Phase 2 conformance suite unmodified. This is
  the reference implementation Phase 6's `cf new --from-openapi` template
  will target.

**Explicitly deferred to Phase 6.**

- `connectors/postgres-cdc` — the CDC reference connector lands alongside
  the `db-cdc` cookiecutter template so the two are designed together.
- Additional connectors beyond the Salesforce example.

**Exit criteria.**

- All three services expose `/healthz` + `/readyz`, publish Prometheus
  metrics via `cf-telemetry`, and are covered by the Phase 1 Schemathesis
  contract tests where they expose HTTP.
- `connectors/salesforce-orders` passes `tests/conformance/` against a
  cassette-backed fake and is publishable via the existing
  `tools/publish_connector.py` pipeline.
- The §2 layout diagram matches the on-disk tree with no empty boxes
  except those explicitly deferred above.
- One end-to-end test drives Salesforce Orders through the runtime worker,
  observes an intentional poison record land in the DLQ, replays it via
  `dlq-replay`, and asserts success on the second attempt.

**Risks.** MCP is a young protocol; pin to a specific spec revision and
treat the northbound-mcp service as replaceable. Salesforce's sandbox rate
limits make live integration flaky; conformance runs against cassettes, and
live smoke tests are gated behind an opt-in CI job.

---

### Phase 5.6 — Web console goes live end-to-end (weeks 42–44)

**Objective.** Close the last gap between the shipped surface and a
usable console: seed a published connector package on stack boot,
rewire the remaining mock-backed pages to real gateway calls, and
prove the sign-in → create-connection → validate → discover → save
→ run → observe path against `deploy/local/`. Adds **no** new
gateway endpoints — every call it needs landed in Phase A–D of the
web-console API plan.

**Deliverables (summary).** `services/package-seeder` (one-shot init
that publishes `connectors/salesforce-orders` on compose up); a
real four-step "New connection" wizard in `web-console`; deletion
of `web-console/src/lib/mock/` with a lint rule to keep it gone;
SSE-driven runs detail; a compose-driven E2E smoke test
(`tests/e2e/test_phase56_console_happy_path.py`).

**Exit criteria.** Fresh `docker compose up --wait` yields a stack
where the wizard completes end-to-end without touching a mock
module; `rg "lib/mock" web-console/src` is empty; the E2E smoke
test is green in CI.

**Slice 5.6.5 — E2E smoke wiring.** The compose file now exports
every reverse-proxy upstream on `control-plane-api`
(`CF_CONTROL_APPROVALS_URL`, `CF_CONTROL_DLQ_REPLAY_URL`,
`CF_CONTROL_SCHEMA_PROXY_URL`, `CF_CONTROL_WEBHOOKS_URL`,
`CF_CONTROL_DLP_URL`, `CF_CONTROL_NORTHBOUND_REST_URL`), so the
`Upstream for '/v1/…' is not configured` 503 banner the console
showed on Approvals and DLQ is gone. `tests/e2e/test_phase56_console_happy_path.py`
brings the full stack up under a unique compose project, asserts
the seeder published `salesforce-orders`, drives
`POST /v1/connectors` the same way the wizard does, and confirms
`/v1/approvals` and `/v1/dlq` answer 200 through the gateway. The
test is opt-in via `CF_E2E_COMPOSE=1` and runs in the dedicated
`e2e-compose` CI job so the default matrix stays hermetic.

Full plan: [`docs/planning/phase-5.6-plan.md`](phase-5.6-plan.md).

---

### Phase 6 — Developer acceleration (weeks 34–44)

**Objective.** Reduce connector authoring cost so new connectors are days, not weeks.

**Deliverables.**
- **`cf` CLI** (Typer-based): `cf new`, `cf validate`, `cf test`, `cf publish`, `cf run --local`.
- **Codegen** from OpenAPI: `cf new --from-openapi spec.yaml` produces a declarative package skeleton.
- **Low-code templates**: cookiecutter templates for `rest-pull`, `rest-webhook`, `db-cdc`, `sftp-batch`, `kafka-stream`.
- **Golden-test fixtures**: recorded HTTP interactions via `respx` / VCR-style cassettes checked into each connector.
- **Starter repos** and a **developer docs site** built with **MkDocs Material**; auto-published from the monorepo.
- **Local dev harness**: `docker-compose` bundle with Postgres, Kafka, Vault-dev, Jaeger, and a single-worker runtime, plus a `cf run --local` command that talks to it.

**Exit criteria.** A new REST-style connector goes from `cf new --from-openapi` to a signed, published, policy-checked v0.1.0 in under one working day, with conformance tests passing.

**Delivered in Phase 6 round 1 (Reading A — postgres-cdc lands here).**
- `connectors/postgres-cdc` reference CDC connector (9-method contract + `SupportsCDC`,
  LSN-based checkpoints, injectable `ReplicationClient`, poison-record path). Co-designed
  with the `db-cdc` cookiecutter template so the two share their shape.
- `tools/cf` — the `cf` CLI as an argparse app (stdlib-only, offline-installable) with
  `new`, `validate`, `test`, and `publish` subcommands. `cf run --local` is deferred to
  round 2 with the docker-compose harness.
- All five cookiecutter templates under `tools/cf/src/cf_cli/_templates/`
  (`rest-pull`, `rest-webhook`, `db-cdc`, `sftp-batch`, `kafka-stream`). Each generates a
  package whose plugin class subclasses `ConnectorPlugin` with every abstract method
  implemented (loader-accepted at boot) and whose smoke test compiles.
- `cf new --from-openapi spec.json` — codegen path that seeds `rest-pull` from an
  OpenAPI 3 document's `info` and `servers` blocks.

**Delivered in Phase 6 round 2.**
- Golden-test cassette machinery in `cf_sdk.cassettes` (record/replay against the
  reference connectors' `HTTPClient` Protocol, zero non-stdlib deps in place of
  `respx`). Live demo wired into `salesforce-orders` via
  `tests/test_cassette_golden.py` + `tests/cassettes/list_orders_two_pages.json`.
- MkDocs Material docs site under `docs/site/` with `index`, `connector-authoring`,
  `cli-reference`, and `template-catalogue` pages. A structural test
  (`docs/site/tests/test_site_structure.py`) validates the config and asserts every
  nav-linked page exists on disk, without requiring `mkdocs` to be installed for CI.
- Local dev harness at `deploy/local/docker-compose.yaml` (Postgres with logical
  replication enabled, Zookeeper + Kafka, Vault-dev, Jaeger with OTLP, and a
  runtime-worker placeholder). A structural test (`deploy/local/tests/`) validates
  services, ports, healthchecks, and the worker's `depends_on` gating without
  requiring Docker.
- `cf run --local` subcommand: parses the compose file, extracts the wiring
  (`CF_RUNTIME_*` env vars, Jaeger UI URL), prints it, and either `exec`s
  `docker compose up -d` or exits cleanly under `--dry-run`. Docker-less environments
  (including CI) get a clear error message instead of a crash.

---

### Phase 7 — NATS JetStream backbone (weeks 44–52) — **delivered**

**Objective.** Replace Kafka as the connector-facing event backbone with NATS JetStream, matching §0 of `connector_build_requirements.md`. Kafka remains in place for internal DLQ/telemetry topics until every connector family has cut over.

**Status.** Landed via `libs/cf-bus` + a per-service feature flag (`CF_WORKER_BUS_BACKEND`, `CF_SCHEDULER_BUS_BACKEND`, values `memory | kafka | nats`). The Kafka backend is preserved as the default so no existing deployment regresses; JetStream is opt-in per deployment. Existing runtime-worker Kafka code (`services/runtime-worker/src/runtime_worker/kafka.py`) is retained as the aiokafka wire; the new `AiokafkaBus` in `libs/cf-bus` matches its wire format. `services/dlq-replay` gained a `BusEmitter` that publishes replays through the same abstraction.

**Deliverables.**
- `libs/cf-bus`: pluggable bus abstraction with two backends (`aiokafka`, `nats.py`). Publishing side exposes `publish(subject, payload, *, msg_id, headers)`; consuming side yields typed `EventEnvelope`s. Third backend (`InMemoryBus`) is always available for tests and local dev.
- JetStream stream layout in `cf_bus.layout`: one stream per connector (`CONN_{connector}` with subjects `conn.{connector}.>`), retention `interest`, deduplication window 2 min, `Nats-Msg-Id` populated by producers. Idempotent `provision(js, specs)` helper for GitOps rollout.
- Per-connector **DLQ streams** `CONN_{connector}_DLQ` on subject `conn.{connector}.dlq` with a 14-day retention.
- `services/scheduler` and `services/runtime-worker` teach `cf-bus` alongside their existing Kafka path; `CF_..._BUS_BACKEND` picks the backend at deploy time.
- Migration playbook (`docs/runbooks/jetstream-migration.md`): connector-by-connector cutover, dual-publish window, telemetry parity checks.

**Exit criteria.** Every event-emitting reference connector (`postgres-cdc`, plus the ServiceNow / Salesforce webhook receivers when they land) publishes to JetStream; DLQ replay works end-to-end; `cf-bus` conformance suite passes on both backends.

**Risks.** Operational muscle for JetStream is thinner than for Kafka in most SRE teams. Mitigation: run JetStream and Kafka side-by-side for one full quarter; keep the Kafka backend as a rollback target.

---

### Phase 8 — MCP tool-plane hardening (weeks 48–56, overlaps Phase 7)

**Objective.** Turn `services/northbound-mcp` from the curated whitelist facade shipped in Phase 5.5 into the primary agent surface the requirements doc assumes, without changing the whitelist model.

**Deliverables.**
- **Streamable HTTP transport** wired through the FastAPI ASGI app (SSE + POST), preserving the existing stdio transport for local tools.
- **OAuth 2.1 resource server** against **Keycloak** (`python-keycloak`): audience check, scope-to-capability mapping, per-tenant realms.
- **Anti-token-passthrough** enforcement: inbound Keycloak tokens are validated and consumed at the MCP edge; downstream calls always mint a fresh Vault-brokered credential.
- Tool naming convention `<connector>__<tool>` enforced by the catalog validator; existing `{connector}.{capability}` names remain as aliases for a full deprecation cycle.
- MCP **resources** for schemas and run logs; MCP **prompts** for a curated set of workflow starters.
- Contract tests using the `mcp` Python SDK client against the running server.

**Exit criteria.** An LLM client using the official `mcp` SDK completes `initialize` → `tools/list` → `tools/call` → `resources/read` against a running northbound-mcp with a Keycloak-issued token; unauthenticated and out-of-scope calls are rejected with the correct MCP error codes.

**Risks.** MCP spec drift again; pin the SDK version, gate upgrades on a compatibility matrix test.

**Status.** Landed. `libs/cf-auth` added (`TokenVerifier`, `VerifiedPrincipal`, `AllowAllVerifier`, `KeycloakOIDCVerifier` with JWKS caching). `services/northbound-mcp` extended with OAuth 2.1 RS wiring (`auth_mode="dev"|"keycloak"`), scope gate on `tools/call` (`mcp:call:<connector>__<capability>` plus wildcards), anti-token-passthrough guard on `secret_refs`, streamable-HTTP `GET /mcp` with `Mcp-Session-Id` header, `resources/list|read` for `cf://schema/*` and `cf://run/*`, `prompts/list|get` with three curated starters, and `-32003 UNAUTHORIZED` / `-32004 FORBIDDEN` JSON-RPC codes. Tool names now emit the `<connector>__<capability>` form; legacy `.` names remain aliases for a deprecation cycle. Contract test using the official `mcp` SDK skips cleanly when the SDK isn't installed. Full suite: 721 passed, 24 skipped.

---

### Phase 9 — Policy plane: OPA + OpenFGA (weeks 52–62) — **delivered**

**Status.** Landed. `libs/cf-authz` ships an OpenFGA-compatible `FGAClient` protocol with an in-memory relationship walker (union / computed_userset / tuple_to_userset / userset direct types, JIT contextual tuples, cycle protection) plus an `HTTPOpenFGAClient` behind the `[http]` extra and a minimal `.fga` DSL parser. `libs/cf-policy` gains `PolicyBundle.load_dir()` and five typed evaluators (`SoDEvaluator`, `ResidencyEvaluator`, `BlastRadiusEvaluator`, `WaveEvaluator`, `ChangeWindowEvaluator`) over the safe-Rego engine (extended with numeric `< <= > >=` comparisons). `deploy/policy/openfga/model.fga` and five `deploy/policy/opa/*.rego` bundles are checked in. `services/policy-plane` exposes `POST /v1/authz/check`, `POST /v1/policy/evaluate`, `/healthz`, `/metrics`. `cf-sdk` adds `PolicyGuard` + `GuardInputs` + `PolicyDenied`, wired into `runtime-worker`'s `Executor` (skipped when `RunRequest.guard_inputs` is absent — backwards compatible with every Phase 2..8 producer). Control-plane wheel upload gains `assert_wave_coherent` to refuse a manifest whose capabilities target a wave beyond the package's. `cf policy sync` previews / applies the artifacts. Full suite: 786 passed, 24 skipped.

**Objective.** Deliver the two-tier authorization model the requirements doc mandates: OpenFGA for relationship-based entitlement (`tenant → connector → tool`) and OPA for rule-based policy (SoD, residency, blast-radius graduation, ring rollout, change windows).

**Deliverables.**
- `services/policy-plane`: FastAPI facade with `POST /v1/authz/check` (OpenFGA) and `POST /v1/policy/evaluate` (OPA). Replaces the Phase 1 `AllowAllOPAClient` stub in the control plane.
- OpenFGA authorization model checked into `deploy/policy/openfga/model.fga`; store bootstrapper CLI (`cf policy sync`) applies it per environment.
- Rego bundles under `deploy/policy/opa/`:
  - `sod.rego` — uses `Capability.sod_tags` against caller's session-held duties.
  - `residency.rego` — uses `ResidencyPolicy` and tenant residency tag.
  - `blast_radius.rego` — gates by `Capability.blast_radius` + tenant risk tier.
  - `wave.rego` — gates by `Capability.wave_target` and per-tenant wave enrolment.
  - `change_window.rego` — blocks W2/W3 actions outside declared change windows.
- `cf-sdk` policy middleware: every `execute()` goes through `check + evaluate` at the runtime worker edge before invoking the plugin.
- Policy contract tests (`tests/policy/`): given a manifest and a caller, assert allow/deny for a full matrix per rule.

**Exit criteria.** No `ACTION`-classified capability can execute without a matching OpenFGA tuple **and** an OPA allow decision; every deny produces an audit record; the Phase 1 upload path rejects a wheel whose manifest metadata is inconsistent with its declared wave.

**Risks.** Rego + FGA sprawl. Mitigation: bundle policy as versioned artifacts with their own conformance suite; a manifest never inlines policy.

---

### Phase 10 — Vault auth broker & credential engines (weeks 58–66, overlaps Phase 9) — **Complete**

> **Landed.** `libs/cf-auth` gained the broker plane (`AuthBroker` protocol,
> `BrokeredCredential`, `MintRequest`, `InMemoryAuthBroker`, `VaultAuthBroker`
> for all four engines, `BrokerBackedSecretResolver`). `cf-core.SecretRef`
> and `ConfigField` gained the `auth_profile` discriminator (validated at
> publish). Runtime worker wires the broker via `WorkerSettings`
> (`vault_broker_url`, `vault_broker_token`, `vault_broker_skew_seconds`)
> and enforces an **anti-token-passthrough** guard in `Executor.run_once`.
> Telemetry: `cf_vault_lease_count`, `cf_vault_lease_ttl_seconds`,
> `cf_vault_mint_failures_total`. Chaos exit criterion met by
> `chaos/tests/test_lease_revocation_recovers.py`: mid-run revocation is
> transparently recovered by a re-mint. See ADR-0007 and runbooks
> `secret-lease-revoked.md` + `vault-lease-storm.md`.

### Phase 10 — Vault auth broker & credential engines (weeks 58–66, overlaps Phase 9)

**Objective.** Upgrade the Phase 2 Vault client from a KV secret reader to a full brokered-auth surface implementing the four engines the requirements doc names.

**Deliverables.**
- `libs/cf-auth`: `AuthBroker` protocol + Vault-backed implementation supporting:
  - `oauth2_client_credentials` — dynamic mint against Vault OAuth engine; refresh handled by the broker; connectors never see the token lifecycle.
  - `aws_iam_sts` — STS assume-role via IRSA on the worker pod's SPIFFE identity.
  - `vault_dynamic` — dynamic DB (`asyncpg`) and PKI credentials with short TTLs.
  - `api_key` — KV-backed static keys (last resort; flagged in the manifest).
- Manifest change: `ConfigField.secret_ref` gains an `auth_profile` discriminator; validated at publish time against the broker's supported profiles.
- **Anti-token-passthrough** invariant enforced in the runtime worker: no inbound Keycloak token is ever forwarded to a downstream call; every credential is broker-minted per run.
- Lease-monitoring metrics (`cf_vault_lease_count`, `cf_vault_lease_ttl_seconds`) fed into Phase 5's Prometheus stack.

**Exit criteria.** All existing connectors migrated onto `AuthBroker`; the Phase 2 direct-`hvac` code path removed; chaos test that revokes a live Vault lease mid-run passes (broker re-mints and the run continues).

**Risks.** Broker becomes a runtime SPOF. Mitigation: co-locate broker with runtime worker as a sidecar; Vault HA + short circuit breaker with cached leases for the last-known-good credential.

---

### Phase 11 — Approvals & JIT elevation (weeks 62–70) ✅

**Objective.** Land the human-in-the-loop and JIT-credential surfaces the register requires for `WRITE` and `ACTION` capabilities.

**Deliverables.**
- `services/approvals`: FastAPI service that renders **Teams Adaptive Cards** via Microsoft Graph, tracks approval state in Postgres, and produces `approval.granted` / `approval.denied` events on JetStream.
- Runtime-worker integration: when `Gate.HUMAN` or `Gate.JIT` is selected, the worker suspends the run, publishes an approval request, and resumes on the corresponding event (Temporal signal).
- **JIT credential minting**: `Gate.JIT` runs mint a Vault short-TTL credential *only after* the approval token is present; credential TTL is bounded by the capability's declared max run duration.
- Approval audit: every granted/denied decision produces an `AuditLog` row with the approver's identity, SoD tags evaluated, and the credential lease id.
- **Dry-run mode**: `WRITE` capabilities that declare `hints={"dryRunSupported"}` execute their `validate` + `plan` steps without calling `execute`, and return a diff report; enforced by the runtime worker regardless of what the plugin does.

**Exit criteria.** A `Gate.JIT` capability run:
1. Publishes a Teams card and blocks.
2. Mints a Vault lease only after approval.
3. Executes with the leased credential.
4. Revokes the lease on completion.
5. Produces a full audit chain.

**Risks.** Teams / Graph availability drops the whole W3 path. Mitigation: pluggable approval channel (Slack as a secondary implementation); explicit degraded-mode runbook.

---

### Phase 12 — DLP & residency enforcement (P-16) (weeks 66–76, overlaps Phase 11) ✅

**Objective.** Deliver the platform-level P-16 subsystem the requirements doc names: residency-pinned egress and inline sensitive-data scanning on both ingestion and tool outputs.

**Deliverables.**
- `services/dlp`: gRPC service exposing `Scan(payload, data_classes)` returning verdict + redactions. Backed by pluggable scanners (regex baseline, ML classifier optional).
- **Residency-pinned runtime pools**: Kubernetes node pools tagged by region; scheduler consults `ConnectorPackage.residency.egress_pools` and dispatches to a matching pool. Runs that cannot be placed fail closed with a residency-violation error.
- **Inline DLP on two paths**:
  1. Ingestion — every record entering Enterprise Memory (Phase 13) or a DLQ topic is scanned; `restricted`/`pii`/`phi`/`gxp` hits force the appropriate sensitivity tag.
  2. Tool outputs — every response leaving the northbound MCP or REST plane is scanned; hits trigger redaction or refusal per the tenant's DLP profile.
- **Cross-border block** as OPA data: OPA denies any egress whose target region is outside the source pool when `ResidencyPolicy.cross_border_block == True`.
- Grafana dashboard for DLP verdicts, redactions, and refusals per tenant.

**Exit criteria.** A GxP-tagged tenant's connector cannot run outside its residency pool; a PII-classified record cannot leave the platform without a redaction pass; residency-violation refusals produce actionable audit records.

**Status.** Delivered. `libs/cf-dlp` ships the scanner primitives (regex baseline, `RegexScanner` / `CompositeScanner`, three shipped profiles: strict / permissive / shadow), the ASGI `DlpMiddleware`, and typed errors (`DlpRefusedError`, `ResidencyViolationError`). `services/dlp` exposes `POST /v1/scan` as a FastAPI service backed by `cf-dlp`. The scheduler grew a `PoolSelector` protocol + `InMemoryPoolSelector` and `ResidencyLookup` hook that fail closed with `SchedulerResidencyViolation` before the token bucket even runs; accepted requests are stamped with `target_pool` for the runtime plane to forward as a k8s node-selector. Northbound REST and MCP both wire the DLP middleware in opt-in via `create_app(..., dlp_scanner=..., dlp_profile_for=...)`. `services/dlq-replay` scans every ingested envelope through `scan_dlq_records` and stamps `DLQEntry.dlp_action` + `dlp_data_classes`. `deploy/policy/opa/residency.rego` was extended to cover GXP + RESTRICTED and the `cross_border_block` flag; `deploy/policy/opa/data/residency_pools.json` ships the pool→region catalogue for the scheduler-side derivation. `deploy/grafana/dashboards/dlp.json` renders scans, hits, refusals, per-tenant refusal-rate, and scheduler residency-violation counters. Tests: 43 new (cf-dlp unit, cf-dlp middleware, services/dlp handler, scheduler pool routing, DLQ scan, Phase 12 residency matrix, and an end-to-end GxP exit-criteria suite); repo-wide `pytest` is 959 passed / 25 skipped / 0 failed.

---

### Phase 13 — Enterprise Memory ingestion plane (weeks 72–84)

**Objective.** Land the ingestion pipeline the requirements doc references throughout (§13 and per-connector "Ingestion" blocks): Temporal-orchestrated backfill + delta workers with layout-aware chunking, ACL capture, and citation metadata.

**Deliverables.**
- `services/ingestion`: Temporal workers orchestrating a per-source workflow (`backfill → delta`); workflow id `ingest.{tenant}.{connector}.{corpus}`.
- **Parser service** (`libs/cf-parse`): HTML / docx / pdf → structured blocks with layout metadata. Non-Python parsers invoked as sidecars where necessary.
- **Layout-aware chunker**: default 384/64 (tokens / overlap); per-source overrides declared in the manifest under a new optional `ingestion` block.
- **Sensitivity classifier**: honours source labels first (MIP labels from SharePoint, `kb_knowledge_base` from ServiceNow); falls back to a classifier for unlabeled sources; verdict is an authoritative `DataClass` on the record.
- **ACL capture per document**: site/space/folder permissions carried into Enterprise Memory metadata for query-time enforcement; ACL vocabulary normalized across sources.
- **Citation metadata**: `url`, `title`, `section`, `updated_at`, `source_connector`, `source_version` attached to every embedded chunk.
- Embedding + upsert via the model gateway (LiteLLM) with residency-pinned routing (routed, not owned, by this repo).

**Exit criteria.** ServiceNow `kb_knowledge` (Foundation), SharePoint (W1), and Confluence (W1) all ingest through the pipeline with ACLs preserved and DLP verdicts recorded; query-time ACL enforcement demoable against a fixture user.

**Risks.** Parser quality on real-world documents. Mitigation: golden-corpus tests per source with a manually-labeled ground truth; chunker regression suite gated on layout metrics.

---

### Phase 14 — Wave-graduation workflow & eval harness (weeks 80–88)

**Objective.** Turn the Foundation → W1 → W2 → W3 wave model from a manifest field into an enforced release process.

**Deliverables.**
- `services/eval-harness`: capability-scoped test runner that exercises a connector against a recorded cassette suite and produces a scorecard (accuracy, latency, safety-refusal rate, SoD-violation attempts caught, dry-run parity).
- Control-plane state machine: a capability advances waves only when (a) its eval-harness scorecard clears the wave-specific threshold, (b) a documented blast-radius review is attached, (c) OPA `wave.rego` accepts the transition.
- **Manifest-side declaration**: connectors declare per-wave `Capability.wave_target`; the control plane rejects publish attempts where a capability's wave outruns its scorecard.
- **Ring rollout**: W2/W3 graduations roll out per-tenant ring (canary → early adopters → broad); ring config lives in the policy plane.
- Wave-graduation audit trail: every transition produces an `AuditLog` row with the scorecard hash, reviewer, and rollout ring.

**Exit criteria.** One connector family walks the full Foundation → W3 path with every gate enforced by the platform (no manual overrides); a synthetic "skip W2" attempt is rejected with a clear error citing the missing scorecard.

**Risks.** Eval-harness authoring cost. Mitigation: cassette-driven harness reuses the Phase 6 golden fixtures; a scorecard template lives with each cookiecutter template.

---

### Phase 15 — Durable state & SRE hardening (weeks 88–94)

**Objective.** Discharge the IOUs left by Phase 14 and by §4 ("audit log is append-only in Postgres, mirrored to an object store daily"): every piece of governance state the control plane serves must survive a pod restart, and every SLO alert must have a runbook.

**Deliverables.**
- **`PostgresGraduationStore`** replacing `InMemoryGraduationStore` behind the `GraduationStore` Protocol. New `graduation_records` table keyed on `id`, with a covering index on `(package, capability, state, target_wave, decided_at)` so `latest_approved()` (called by the wheel gate on every publish) is O(log n).
- **`PostgresRingRoster`** replacing `InMemoryRingRoster`. New `ring_assignments` table keyed on `(tenant_id, package, capability, wave)`.
- **Audit log durability** — the existing `SQLAlchemyRepository.append_audit` path (already backed by the `audit_log` table since the Phase 1 initial-schema migration) is confirmed as the single write path for every audit row; the in-memory fallback in `InMemoryRepository` is retained only for tests. The §4 "Postgres append-only" promise is now met by construction: no code path in the control-plane API writes an audit record without going through `Repository.append_audit`.
- **Wheel-gate durability** — `assert_manifest_matches_graduations` reads only through the `GraduationStore` Protocol; on Postgres deployments this now consults the persisted `graduation_records` table, so the §6 DoD clause "the control plane refuses to publish a wheel that advances a capability's wave beyond its eval-harness scorecard" survives a restart of the control-plane pod.
- **Alembic migration** `20250715_0003_phase15_graduation_state.py` creating `graduation_records` and `ring_assignments`; round-trip covered by `test_alembic_migrations.py`.
- **App-factory wiring** — `create_app` picks the Postgres-backed stores when `CF_CONTROL_DATABASE_URL` is set, and the in-memory ones otherwise. No test needs to know which backend is live.
- **Prometheus metrics** — `cf_graduation_state_total{state,wave}` (counter), `cf_graduation_apply_latency_seconds` (histogram), `cf_wheel_gate_rejections_total{reason}` (counter). Registered from `cf-telemetry` so the existing `/metrics` mount picks them up automatically.
- **Recording + alerting rules** — three new SLOs materialised as recording rules and paired with alerts:
  1. **Graduation apply availability** (99.9 % non-5xx on `POST /v1/graduation/{id}/apply` and `/reject`) — fast/medium/slow burn ladder.
  2. **Wheel-gate false-positive rate** — ticket alert when `cf_wheel_gate_rejections_total{reason="scorecard_missing"}` sustains > 0 per minute for 6 h (indicates operators are trying to publish without going through the harness).
  3. **Graduation store staleness** — page alert when the oldest `PROPOSED` record is older than 48 h (a proposal that has been sitting un-decided is a governance signal, not a runtime one).
- **Runbooks** — one runbook per new alert under `docs/runbooks/`, matching the existing shared-sections shape (`## Summary`, `## Symptoms`, `## First check`, `## References`). Inventory count in `test_runbooks.py` bumped from 17 to 20.
- **Grafana dashboard** — `deploy/grafana/dashboards/graduation.json` with the three SLI panels plus a per-wave graduation-state table.

**Exit criteria.** Boot the control plane against Postgres, promote a capability Foundation → W3 through the eval harness, then kill and restart the pod; a `GET /v1/graduation/{pkg}/{cap}/latest` still returns the W3 record and a wheel that outruns it is still rejected 409. Every alert defined in `alerting_rules.yml` has a matching runbook file; `test_runbooks.py` and `test_prometheus_rules.py` both pass.

**Risks.** SQLAlchemy async + Alembic + asyncpg trip-hazards under load. Mitigation: reuse the exact engine/sessionmaker helpers already covered by the Phase 1 SQL suite; the migration is additive (two new tables, no touch to existing columns) so downgrade is safe. The Postgres backend is opt-in via `CF_CONTROL_DATABASE_URL`; the in-memory path stays the default so unit tests remain hermetic.

### Phase 16 — v1.0 GA readiness (weeks 94–100)

**Objective.** Close the last four items of the §6 v1.0 Definition of Done that are *not* code-behaviour but *evidence-and-experience*: a docs site that covers every capability the platform actually has, starter repos any team can clone, on-call runbooks that have been *drilled* (not just written), and a single command an operator can run to prove the deployed control plane still satisfies the v1.0 DoD. Nothing in this phase adds runtime surface area — it makes the surface we already ship legible, exercised, and self-verifying.

**Deliverables.**
- **`docs/gameday/` exercise scripts** — one Markdown runbook per SLO alert defined in `deploy/prometheus/alerting_rules.yml`, each with a `## Preconditions`, `## Injection` (concrete command or fault-injection recipe — `chaos-toolkit` experiment file where applicable), `## Expected alert(s)`, `## Expected runbook step`, and `## Recovery` section. A `docs/gameday/README.md` indexes them and records the last-drilled date; the Phase 16 commit initialises the drill log with the first pass.
- **`test_gameday_coverage.py`** — parses `alerting_rules.yml` and asserts that (a) every `alert:` name has a matching `docs/gameday/<slug>.md` file, and (b) every gameday file's front-matter `alert:` name resolves to a real alert. This is the mechanical counterpart to the existing `test_runbooks.py` check and locks §6 DoD clause 5 ("a game-day exercise has been run against them") into CI.
- **Public template catalogue at `templates/`** — promote the five cookiecutter templates that today live under `tools/cf/src/cf_cli/_templates/` (`rest-pull`, `rest-webhook`, `db-cdc`, `sftp-batch`, `kafka-stream`) to a top-level `templates/` directory that ships in the repo tree, keyed by the three v1.0 connector families the DoD names: `templates/connector-rest/` (aggregates `rest-pull` + `rest-webhook`), `templates/connector-db-cdc/`, `templates/connector-streaming/` (aggregates `kafka-stream`). Each carries a `README.md`, a `manifest.yaml` proving the template renders a wave-target-compliant capability, and a `tests/test_conformance.py` that renders the template into a tmp dir and runs the `cf-sdk` conformance suite against it (contract shape, health truthfulness, idempotency, checkpoint resumability, teardown cleanliness). The CLI keeps its own copies under `_templates/`; the `templates/` tree is what humans clone and what CI attests to.
- **`test_template_conformance.py`** — parametrised over the three top-level template families, materialises each one into a `tmp_path`, invokes `python -m pytest` inside it, and asserts the conformance run exits 0. This is the executable form of §6 DoD clause 4 ("the `cf` CLI is publicly usable inside the org, with a docs site and starter repos").
- **mkdocs site polish** — extend `docs/site/mkdocs.yml` nav with four new pages that document the surfaces phases 6–15 added but which the current site does not yet cover: `capability-metadata.md` (classification / blast_radius / gate / wave_target fields and how the wheel gate reads them), `wave-graduation.md` (Foundation → W3 lifecycle, eval-harness scorecards, `POST /v1/graduation/*` walkthrough), `jit-approval.md` (the Phase 11 approvals plane), `dlp-residency.md` (the Phase 12 transform-engine hooks). Plus an **auto-generated runbook index** page: `docs/site/docs/runbooks-index.md` is rebuilt from `docs/runbooks/*.md` front-matter by a small tool in `tools/build_docs/runbook_index.py`, and the site-structure test asserts it is present and lists every runbook file.
- **`cf doctor` CLI command** — new subcommand in `tools/cf/src/cf_cli/app.py` that probes a live control plane (address via `--control-plane` or `CF_CONTROL_PLANE_URL`) and prints a table of §6 DoD clauses with per-clause pass/fail. Concretely it checks: `/healthz` and `/readyz` return 200; `/metrics` exports `cf_graduation_state_total`, `cf_wheel_gate_rejections_total`, and the control-plane availability SLIs; `GET /v1/packages` returns at least one package and every listed capability declares `classification`, `blast_radius`, `gate`, `wave_target`; `GET /v1/graduation/{pkg}/{cap}/latest` responds for at least one capability (proving Phase 14 state is live); the alerting-rules file bundled at `/v1/observability/alerting-rules` (new lightweight endpoint that returns the deployed rules digest) matches the repo copy. Exit code is 0 on all-pass, 1 on any failure. Output is `--format text` (default) or `--format json` for CI use.
- **Runtime-worker `cf doctor` counterpart** — the runtime-worker service exposes `GET /debug/dod` that returns the same clause list from its perspective (plugin loader accepts a signed wheel, checkpoint store is durable, secrets broker reachable). `cf doctor --runtime <url>` aggregates both surfaces so a single command answers "is this deployment v1.0-ready?".

**Exit criteria.** Fresh clone; `pytest` green including `test_gameday_coverage.py` and `test_template_conformance.py`; `mkdocs build --strict` produces a site whose nav includes the four new pages plus the auto-generated runbook index; `cf new --template rest-pull /tmp/x && cd /tmp/x && cf test` succeeds against a template promoted from `templates/`; `cf doctor --control-plane http://localhost:8080` against a locally-running control plane prints an all-green DoD table and exits 0. §6 clauses 4 and 5 flip from "asserted in prose" to "asserted in CI".

**Risks.** The gameday scripts are prose, not code — they can drift from the alerts they document. Mitigation: `test_gameday_coverage.py` is the enforcement mechanism, and the drill-log convention (last-drilled date in `docs/gameday/README.md`) makes staleness visible on every PR that touches an alert. The `cf doctor` command talks to a live service, so its own test suite mocks the HTTP surface rather than requiring a running control plane; the smoke test that a real deployment passes lives in the CI e2e job, not in unit tests.

---

## 4. Cross-cutting workstreams

Run continuously from Phase 1 onward, not as separate phases.

- **Security supply chain.** All wheels signed with `sigstore-python`; SBOMs via **CycloneDX**; dependency scanning via **`pip-audit`**; container images built with **`distroless`** or `python:3.12-slim` + `apko`; base images rebuilt weekly.
- **Compliance.** Audit log is append-only in Postgres, mirrored to an object store daily; PII redaction in the transform engine driven by manifest `policies.pii`.
- **Cost & capacity.** Per-tenant metrics (`cf_run_seconds_total{tenant=…}`) feeding a monthly report; Vault lease counts monitored.
- **Docs-as-code.** Every ADR, manifest field, and public API is documented in the same PR that ships it; CI fails on missing docstrings for public SDK symbols.

## 5. Team shape (indicative)

- **Platform core** (3–4 eng): `cf-core`, `cf-sdk`, `cf-proto`, runtime worker, scheduler.
- **Control plane** (2–3 eng): FastAPI service, RBAC, policy, publishing pipeline.
- **Northbound** (2 eng): REST facade, MCP gateway, streaming API.
- **Migration** (2 eng, time-boxed to Phase 4): inventory, importer, shadow runner.
- **SRE / platform ops** (1–2 eng from Phase 2 onward): Helm charts, observability, chaos, SLOs.
- **DevRel / DX** (1 eng from Phase 5 onward): CLI, templates, docs.

## 6. Definition of done for v1.0

The platform ships v1.0 when **all** of these are true:

1. Every phase 0–5 exit criterion is met.
2. At least three connector families (REST, DB/CDC, streaming) have production traffic on the new runtime.
3. One Pinkfish integration family is fully cut over (not just dual-running).
4. The `cf` CLI is publicly usable inside the org, with a docs site and starter repos.
5. On-call runbooks exist for every SLO alert, and a game-day exercise has been run against them.
6. Every publishable connector declares `classification`, `blast_radius`, `gate`, and `wave_target` on every capability; the control plane refuses to publish a wheel that violates the `classification=ACTION => gate ∈ {HUMAN, JIT}` invariant or advances a capability's wave beyond its eval-harness scorecard.

## 7. Explicitly out of scope for v1.0

- Non-Python connector SDKs (may come later via subprocess/`grpc` sidecars, but not now).
- A visual connector builder UI (the CLI + manifests are the v1 developer surface).
- Cross-region active-active for the control plane (single-region HA is the v1 target).
- Exactly-once semantics as a platform-wide default (remains per-capability opt-in per Phase 0 ADR).
