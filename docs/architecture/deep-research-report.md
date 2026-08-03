# Next-Generation Connector Framework Blueprint Inspired by Pinkfish

## Executive summary

Pinkfish’s connector model already points to a strong foundation for a modern integration framework: it distinguishes **Connections** from **Custom MCP Servers**, lets teams create **custom integrations** with supported auth modes, can generate MCP tools from an uploaded **OpenAPI** specification, runs **persistent, versioned workflows**, and exposes post-run observability through **Monitor** with timing, inputs, outputs, and logs. Official MCP guidance also formalizes the northbound surface area as **tools, resources, and prompts**, while OpenAPI provides a machine-readable contract for HTTP APIs. That combination is powerful, but it leaves room for a more rigorous connector platform that separates **control plane**, **execution plane**, **schema/data plane**, and **AI exposure plane** into independently scalable subsystems. citeturn2view0turn2view1turn2view2turn2view3turn3search0turn3search3

The recommended architecture is a **two-plane framework**: a **control plane** for connector packaging, governance, schemas, secrets policy, publishing, compatibility, tenancy, and deployment orchestration; and a **runtime plane** for actual connector execution, backpressure, batching, retries, checkpoints, dead-letter handling, transformations, and protocol adaptation. A separate **northbound compatibility layer** should expose runtime capabilities as MCP tools/resources for AI systems, while keeping the southbound runtime protocol-agnostic so the same connector can serve workflows, APIs, streaming jobs, or agents. This design preserves what Pinkfish gets right while making the connector stack materially easier to operate at enterprise scale. citeturn2view1turn2view3turn3search0turn3search6turn24search0turn24search1

The strongest default implementation choice, given no fixed language or budget constraint, is a **JVM-led control plane** with either **Spring Boot** or **Quarkus**, a **Go-based execution runtime** for lightweight stateless workers, **PostgreSQL** as the control-plane system of record, **Kafka** as the default asynchronous backbone, **OpenTelemetry + Prometheus + Alertmanager + Loki + Jaeger** for observability, **Vault** for secrets, **Kubernetes** for orchestration, and optional **SPIFFE/SPIRE** for workload identity and mTLS. This stack is not the only viable answer, but it offers the best balance of ecosystem maturity, operational leverage, and deployment flexibility across on-premises, cloud, and hybrid environments. citeturn29search18turn29search1turn29search2turn5search5turn5search0turn15search6turn16search2turn3search2turn19search0turn19search10turn19search23turn10search17turn9search12turn28search0turn28search2

For delivery semantics, the framework should treat **exactly-once** as a scoped capability rather than a blanket promise. PostgreSQL offers strong transactional isolation and logical replication; Kafka offers idempotent producers and exactly-once processing support within Kafka-based flows; Pulsar offers transactions for atomic consume-process-produce flows across partitions; Cassandra offers tunable consistency and high availability, but not relational ACID semantics. In practice, a connector framework should standardize on **at-least-once with idempotent sinks** as the default, using **transactional outbox + CDC** for database-originated events and reserving stricter semantics for the subsets of the system that truly require them. citeturn5search5turn5search15turn16search2turn16search3turn15search6turn18search0turn18search6turn5search1turn5search4turn15search4

The implementation roadmap should start with a **compatibility-first migration path from Pinkfish**: preserve service keys and tool names, ingest existing OpenAPI-based custom integrations, dual-run selected connectors in shadow mode, compare outputs and operational metrics, then progressively move execution and governance into the new framework. Because Pinkfish explicitly notes that deleting a custom MCP server leaves workflow references intact but failing at call time, alias stability and usage auditing should be built into migration planning from the beginning. citeturn2view1turn2view2turn31view0

## Pinkfish baseline and design principles

Pinkfish’s official documentation suggests a clear architectural baseline. It exposes **Connections** for third-party apps, **Embedded Services** for built-in capabilities, and **Custom MCP Servers** for externally registered or generated tool surfaces. Connections represent credentials bound to one concrete app instance; custom MCP servers represent reusable server definitions; workflows are persistent and versioned; and Monitor provides runtime diagnostics. That is already a meaningful separation of concerns, and it is the right model to preserve conceptually. citeturn2view1turn2view2turn2view3turn31view0

Pinkfish also documents a **three-step custom integration flow**: basic metadata and auth choice, auth configuration, and MCP server setup. Supported auth types include **OAuth 2.0 authorization code**, **OAuth 2.0 client credentials**, **API key**, and **Basic auth**. In addition, Pinkfish can generate a new MCP server from an uploaded **OpenAPI** specification, and admins can also register remote MCP servers manually via API. That matters because it shows Pinkfish already treats API descriptions as **connector source artifacts**, not just runtime documentation. citeturn2view0turn2view1turn3search4turn10search1

Pinkfish’s orchestration features further clarify the target operating model. Workflows are **persistent, versioned automations** that can be triggered by schedule, API webhook, email, application events, or web forms. The Monitor tab shows **execution timing**, **node-level inputs and outputs**, **streaming logs**, and even **tool calls** for agent-driven steps. Batch execution breaks large jobs into queued work items with concurrency controls and completion actions. These are not incidental UI conveniences; they imply requirements for the underlying connector runtime: checkpointing, queuing, replay, parallelism controls, and durable execution records. citeturn2view2turn31view0turn31view1turn31view2

The main design principle for a next-generation framework is therefore: **keep Pinkfish’s usability model, but harden and generalize the runtime model**. In practice, that means preserving the Pinkfish concepts of connection, server, tool, trigger, and monitor, while introducing stronger internals for packaging, versioning, compatibility, tenancy, schema evolution, protocol abstraction, and operational policy. The MCP layer should remain available, but it should become just one northbound projection of a more general connector runtime rather than the runtime itself. MCP explicitly supports tools, resources, and prompts, which makes it a good external surface but not a sufficient internal execution substrate for all connector classes. citeturn2view1turn2view3turn3search0turn3search6

A second design principle is to support **three implementation tiers** for connectors. Pinkfish already hints at declarative generation from OpenAPI specs. The new framework should formalize this into a tiered model: **declarative connectors** for REST-style APIs and common patterns, **adapter-based connectors** for messaging, CDC, databases, and file systems, and **full-code connectors** for advanced or proprietary systems. This mirrors the practical lessons from Airbyte’s Python and low-code CDKs, Kafka Connect’s reusable source/sink connector model with transforms, and Apache Camel’s Kamelets and route model. citeturn2view0turn24search0turn24search1turn24search2turn24search5turn24search14

A third design principle is to separate **operator-facing governance** from **developer-facing ergonomics**. Governance needs provenance, publication workflows, version gates, RBAC, auditability, and schema compatibility enforcement. Developer ergonomics needs local testing, generated SDKs, low-boilerplate manifests, standard health checks, and stable abstractions for retries, pagination, state, and mapping. Those two goals are often conflated; they should not be. Pinkfish gives a useful operator view through Monitor and server registration. The next framework should build on that and add software supply chain controls around connector artifacts themselves. citeturn31view0turn10search4turn10search7turn25search0turn27search3turn27search19turn27search8

## Reference architecture

The most robust architecture is a **control plane / runtime plane / northbound exposure plane** design. The control plane owns package metadata, connector catalogs, version policies, CI artifact provenance, schema contracts, secret references, RBAC, tenancy, and deployment intent. The runtime plane owns connection pooling, paging, reads/writes, offsets, checkpoints, retries, DLQs, transforms, and protocol-specific execution. The northbound exposure plane turns selected capabilities into MCP tools/resources, REST endpoints, internal RPCs, or event producers. Pinkfish’s own distinction between connections, custom MCP servers, workflows, resources, and monitor maps naturally into this split. citeturn2view1turn2view2turn2view3turn31view0turn3search0

```mermaid
flowchart TD
    subgraph CP[Control Plane]
        API[API Gateway]
        Catalog[Connector Catalog & Package Registry]
        Builder[Connector Builder / Codegen]
        Policy[Policy & Governance Engine]
        Schemas[Schema Registry & Contract Manager]
        Secrets[Secrets Broker / Vault Integration]
        Deploy[Deployment Orchestrator]
        Tenant[Tenant & RBAC Manager]
    end

    subgraph RP[Runtime Plane]
        Scheduler[Run Scheduler]
        Workers[Connector Runtime Workers]
        Transforms[Transformation & Mapping Engine]
        Checkpoints[Checkpoint / Offset Store]
        DLQ[Dead Letter & Replay Service]
        Cache[Connection Pool / Rate Limit Cache]
        OTel[Metrics / Tracing / Logging Exporters]
    end

    subgraph NP[Northbound Exposure Plane]
        MCP[MCP Gateway]
        REST[REST API]
        GRPC[gRPC API]
        Events[Streaming/Event API]
    end

    subgraph Ext[External Systems]
        SaaS[REST / SaaS APIs]
        RPC[gRPC Services]
        MQ[JMS / MQ / RabbitMQ]
        DB[Databases / CDC]
        File[Files / Object Stores / SFTP]
        Stream[Kafka / Pulsar]
    end

    API --> Catalog
    API --> Policy
    API --> Schemas
    API --> Secrets
    Catalog --> Builder
    Catalog --> Deploy
    Policy --> Deploy
    Deploy --> Scheduler
    Scheduler --> Workers
    Workers --> Transforms
    Workers --> Checkpoints
    Workers --> DLQ
    Workers --> Cache
    Workers --> OTel
    Workers --> SaaS
    Workers --> RPC
    Workers --> MQ
    Workers --> DB
    Workers --> File
    Workers --> Stream

    Catalog --> MCP
    Catalog --> REST
    Catalog --> GRPC
    Catalog --> Events
```

This diagram reflects the recommended extension of Pinkfish’s current model: Pinkfish already shows that **connections point at MCP servers**, that custom integrations can generate those servers from **OpenAPI**, and that monitoring is a first-class concern. The proposed blueprint keeps that developer-facing surface while adding explicit schema, governance, and runtime services under it. MCP’s formal separation of tools/resources/prompts and OpenTelemetry’s unified telemetry model make this layering especially clean. citeturn2view0turn2view1turn2view3turn31view0turn3search0turn3search2

Connector packages should be treated as first-class artifacts. Each package should contain a **manifest**, one or more **capability descriptors**, protocol-specific **adapter configuration**, **schema references**, **auth policy references**, compatibility metadata, and optional **code modules**. Publication should require semantic versioning, compatibility checks, signature/provenance generation, and owner assignment. SemVer provides the versioning contract; Cosign and SLSA provide signing and provenance patterns; OpenSSF Scorecard can be used as a security quality signal for open-source dependencies or connector templates. citeturn25search0turn27search3turn27search19turn27search8

The framework should also define a clear **connector lifecycle state machine**: **draft**, **verified**, **published**, **deprecated**, and **retired**. Draft packages can be used in test namespaces. Verified packages have passed schema, auth, and connectivity validation along with integration tests. Published packages are tenant-consumable. Deprecated packages stay runnable but emit policy warnings. Retired packages are blocked from new deployments and require explicit override for legacy workloads. This is a governance recommendation, but it follows directly from the need for durable versioned workflows and safe server references that Pinkfish’s docs already imply. citeturn2view2turn2view1turn25search0

The runtime should be built around a **canonical execution contract** rather than a giant inheritance tree. Every connector capability should implement a small set of standard operations such as **validate**, **discover**, **plan**, **execute**, **checkpoint**, **health**, and **teardown**. Optional capability traits can then layer in pagination, CDC, batching, streaming, file chunking, or two-phase handoff. This is the same general lesson seen in Kafka Connect’s source/sink contract, Airbyte CDK’s stream abstractions, and Camel’s route/component separation: keep the core small and push specialization into pluggable traits. citeturn24search0turn24search2turn24search11turn24search4

A practical data-flow sequence for a synchronous invocation looks like this:

```mermaid
sequenceDiagram
    participant C as Client / Workflow / Agent
    participant G as Gateway
    participant P as Policy Engine
    participant R as Runtime Worker
    participant S as Secrets Broker
    participant X as External System
    participant T as Transform Engine
    participant O as Checkpoint & Observability

    C->>G: Execute connector action
    G->>P: Authorize tenant, connector, capability
    P-->>G: Permit + policy bundle
    G->>R: Dispatch execution plan
    R->>S: Resolve secret refs / tokens
    S-->>R: Ephemeral credentials
    R->>X: Call API / DB / queue / stream
    X-->>R: Response or event batch
    R->>T: Validate + map + enrich + redact
    T-->>R: Canonical record(s)
    R->>O: Emit trace, metrics, logs, checkpoint
    O-->>R: Ack persisted
    R-->>G: Result / status / replay metadata
    G-->>C: Response + correlation identifiers
```

That sequence bakes in four requirements that should be non-negotiable in the new design: **policy before execution**, **ephemeral secret resolution at runtime**, **transformation after protocol handling but before delivery**, and **checkpoint/telemetry emission as part of the normal happy path**. Those are the building blocks that let one framework support synchronous APIs, queued work, or streaming without inventing different reliability models for each path. Pinkfish’s run logs, batch execution, and persistent workflows all point in this direction, even if the underlying platform details are abstracted away in the product. citeturn31view0turn31view1turn31view2turn10search0turn10search17turn3search2

## Runtime semantics and data contracts

A next-generation connector framework should standardize on a **canonical internal data model** and treat protocol payloads as boundary formats. REST payloads should be described with **OpenAPI** and JSON Schema-compatible objects; internal RPCs should use **Protocol Buffers**; streaming contracts should use **Avro**, **Protobuf**, or JSON Schema registered in a schema registry; and human/audit payloads can remain JSON. OpenAPI is the right contract for HTTP API discovery, Protobuf is built for compact typed service contracts, and Avro plus a schema registry gives strong evolution support for event streams. citeturn3search4turn7search0turn7search3turn6search1turn6search3turn6search2

The most maintainable mapping pipeline is: **ingest raw payload → validate source schema → normalize to canonical model → enrich and redact → validate target schema → emit**. Kafka Connect’s transform model, Camel’s route composition, and Airbyte’s CDK patterns all reinforce the value of a staged pipeline rather than embedding mapping logic ad hoc inside each connector. Pinkfish’s OpenAPI-based generation model is a good on-ramp for the first and last stages, but a next-gen framework should make the middle stages independently configurable and testable. citeturn24search0turn24search9turn24search4turn24search1turn24search2turn2view0

Schema management should be explicit, not optional. A registry should track schema versions, ownership, compatibility mode, deprecation state, and migration notes. Confluent Schema Registry documents backward, forward, and full compatibility modes; Avro’s specification defines the authoritative schema behavior; Protobuf’s official guidance emphasizes safe field evolution practices. For a connector framework, the right default is usually **backward compatibility** for events, **tolerant readers** for upstream APIs, and **versioned endpoint aliases** for northbound public contracts. citeturn6search0turn6search3turn6search1turn6search2

Protocol and adapter strategy should be standardized in the SDK. **REST adapters** should derive models, pagination, and auth from OpenAPI when possible. **gRPC adapters** should use `.proto` contracts and expose unary and streaming methods where appropriate. **JMS adapters** should use Jakarta Messaging abstractions for loosely coupled asynchronous messaging. **Database adapters** should support both query/write patterns and CDC-style capture using logical replication or source-specific streams. **Streaming adapters** should support Kafka, RabbitMQ, and Pulsar semantics through a common abstraction that separates producer/consumer mechanics from application-level delivery guarantees. Pinkfish’s OpenAPI-to-MCP generation is a strong proof point for the REST path; the next framework should simply generalize the same generator pattern to more protocol families. citeturn2view0turn3search4turn7search0turn32search1turn8search8turn5search0turn15search4turn15search18turn4search0turn4search4turn18search2

The default consistency model should be **at-least-once delivery with explicit idempotency**. HTTP already defines idempotent semantics for methods such as GET, PUT, and DELETE, while POST/PATCH can be made fault-tolerant using an idempotency key pattern. Kafka documents idempotent producers and exactly-once support within Kafka-centric flows; Pulsar documents transactions for atomic streaming operations; PostgreSQL provides strong transaction isolation for control-plane operations; Cassandra gives tunable consistency for large-scale distributed state. The connector framework should therefore expose delivery semantics per capability and runtime path, instead of trying to pretend the whole platform has one global guarantee. citeturn7search6turn11search16turn11search1turn16search2turn16search3turn15search6turn18search0turn18search6turn5search5turn5search1turn5search4

For **transactionality**, three patterns matter most. First, use **local ACID transactions** where the connector and its state live in the same database boundary; PostgreSQL is ideal here. Second, use a **transactional outbox plus CDC** when you must publish changes out of a database without dual-write bugs; Debezium explicitly documents the outbox pattern and its reliable, eventually consistent semantics. Third, use **broker-native idempotence or transactions** only where the underlying broker truly supports them and the scope is well understood. This limits false guarantees while still enabling strong correctness where it matters. citeturn5search5turn15search4turn15search1turn16search2turn16search3turn18search6

Performance should be designed around explicit **latency/throughput modes**. Synchronous REST and unary gRPC are best for low-latency command-style integrations. gRPC streaming helps when repeated request/response overhead would dominate. Brokered messaging and event streaming absorb burst load and raise throughput, but they add coordination, storage, and replay concerns. Kafka’s producer batching parameters explicitly trade waiting time for larger batches; RabbitMQ’s confirms and acknowledgements trade overhead for stronger data-safety signals; Reactive Streams formalizes non-blocking backpressure as a first-class primitive. The runtime should expose these as configurable execution policies, not hidden implementation details. citeturn32search3turn32search1turn32search17turn17search1turn17search4turn17search0turn17search3

Backpressure, batching, retries, and rate control should be implemented together. If a connector supports bulk reads, the runtime should apply bounded buffers, demand-aware pagination, adaptive batch sizing, and per-target retry budgets. Istio and Envoy both document retry and circuit-breaking controls designed specifically to stop retries from exploding into cascading failures. In other words, backpressure is not just about queues; it is also about **retry discipline**, **concurrency limits**, and **fast failure** when downstream saturation is already evident. citeturn17search0turn23search2turn23search10turn23search15

Error handling should separate **transient**, **semantic**, and **permanent** failures. Transient failures are retried with bounded backoff and budget controls. Semantic failures, such as schema mismatches or authorization changes, should fail fast into a quarantine or dead-letter path with full trace context. Permanent misconfiguration should fail preflight validation before execution starts. Pinkfish’s Auto-heal-on-failure feature is a useful product idea here, but in a connector framework it should be implemented as **diagnostic assistance**, not as silent mutation of a production connector. Operators need deterministic replay and auditable change management more than magic. citeturn31view1turn11search8turn11search2turn19search23

## Deployment, security, and operations

The framework should support **on-premises, cloud, hybrid, and Kubernetes-first** topologies from the outset. Kubernetes is the best common denominator for portable packaging because Deployments fit stateless services, StatefulSets fit stateful components, and Horizontal Pod Autoscaling can scale supported workloads based on metrics. Health must be surfaced through readiness and liveness probes so orchestration can shed traffic before killing workloads. OpenTelemetry’s vendor-neutral model also makes it practical to keep one observability design across on-prem, hybrid, and multi-cloud installations. citeturn9search12turn9search0turn9search1turn9search2turn9search5turn3search5

A solid deployment pattern is to run the **control plane centrally** and the **execution plane close to the data**. In cloud-first environments, both planes can live in one managed Kubernetes estate. In regulated or data-residency-sensitive environments, the control plane can remain centralized while tenant-specific runtime workers run on-premises or in regional enclaves, pulling signed connector packages and policy bundles but keeping credentials and data movement local. This hybrid split is usually the best answer for enterprises with both SaaS-heavy and internally hosted estates because it reduces cross-boundary data movement without giving up centralized governance. That architectural inference is strongly aligned with Kubernetes portability and OpenTelemetry’s ability to run across deployment environments. citeturn9search12turn9search22turn3search5

Security should begin with **auth type abstraction** at the connector definition level and **ephemeral execution credentials** at runtime. Pinkfish already supports OAuth 2.0 authorization code, client credentials, API key, and Basic Auth for custom integrations. OAuth 2.0 formally defines authorization code and client credentials grants. The next-generation framework should preserve those patterns, but add a stricter secret model: packages name **secret references**, not secret values; runtime workers resolve them just-in-time from Vault or a cloud secret backend; long-lived tokens are minimized; and token refresh is centralized. citeturn2view0turn10search1turn10search17turn10search8

For transport and identity, the strongest default is **TLS everywhere**, **mTLS for service-to-service traffic**, and **workload identity** based on SPIFFE/SPIRE where available. SPIFFE documents workload identity for authenticating workloads to one another, and SPIRE documents runtime attestation plus short-lived, automatically rotated certificates suitable for establishing mTLS. In a connector framework, that eliminates a large class of static credential leakage between internal services. citeturn28search0turn28search2turn28search3

RBAC should be enforced at three layers: **platform**, **tenant**, and **connector capability**. Kubernetes RBAC defines Role, ClusterRole, RoleBinding, and ClusterRoleBinding objects, and Kubernetes guidance explicitly emphasizes least privilege and prevention of privilege escalation. Those same principles should apply inside the connector framework. A user should not merely “have access to Salesforce”; they should have access to a specific connector, version, connection profile, capability subset, and environment scope. Pinkfish’s distinction between server definitions and per-account connections is helpful here and should be preserved. citeturn10search4turn10search7turn2view1

Observability should be standardized around **OpenTelemetry signals**. OTel defines traces, metrics, and logs as a unified telemetry model. For alerting, Prometheus alerting rules plus Alertmanager give a mature path for rule evaluation, deduplication, grouping, and routing. Loki provides cost-effective log aggregation by indexing labels rather than full log bodies, and Jaeger provides the tracing backend for visualization and analysis. Together they give a very practical open stack for connector operations. citeturn3search2turn3search11turn19search3turn19search0turn19search10turn19search2turn19search23

Monitoring and alerting should focus on **golden signals plus connector-specific SLOs**. Google’s SRE workbook calls out latency, traffic, errors, and saturation as the four golden signals. For integration platforms, those should be complemented by connector-health metrics such as token refresh failures, schema compatibility failures, per-target rate-limit events, checkpoint lag, dead-letter growth, retry budget exhaustion, and per-connector freshness lag for CDC or polling flows. That combination detects both infrastructure failures and business-integration regressions. citeturn11search12turn11search3turn19search0turn19search9

Governance should extend beyond runtime access into the connector software supply chain. Use **SemVer** for package compatibility, **Cosign** for artifact signing, **SLSA provenance** for build transparency, and **OpenSSF Scorecard** for dependency and project-health assessment. Publication gates should require signed artifacts, provenance, test evidence, owner metadata, and an explicitly declared compatibility contract. For enterprise connector frameworks, that is the difference between “a plugin library” and “an operable platform.” citeturn25search0turn27search3turn27search19turn27search1turn27search8

## Technology options and tradeoffs

The tables below summarize the most credible stack choices under the user’s unconstrained assumptions. The effort and cost labels are synthesis estimates based on ecosystem maturity, operational surface area, and managed-service availability.

| Choice | Why it fits | Main drawbacks | Build effort | Ops cost |
| --- | --- | --- | --- | --- |
| **Java + Spring Boot / Quarkus** | Best overall control-plane choice. Spring Boot is production-oriented; Kafka Connect, Camel, Resilience4j, and Testcontainers are strongly JVM-oriented; Quarkus adds Kubernetes-native and OpenTelemetry-friendly paths. citeturn29search18turn24search3turn24search4turn23search0turn25search10turn29search1turn29search4 | Higher memory footprint than Go; native-image optimization adds build complexity. citeturn29search0 | **Medium** | **Medium** |
| **Go + standard library / ConnectRPC** | Excellent for execution workers: static binaries, strong built-in concurrency support, simple operational model, and efficient network services. ConnectRPC adds browser- and gRPC-compatible APIs with generated clients. citeturn29search2turn12search5turn30search2turn30search5 | Weaker off-the-shelf enterprise integration ecosystem than the JVM; fewer mature connector frameworks to reuse directly. citeturn24search3turn24search4 | **Low–Medium** | **Low** |
| **Rust + axum / tonic** | Best fit when runtime efficiency, memory safety, and safe concurrency matter most. Official Rust materials emphasize fearless concurrency; tonic and axum provide strong HTTP/gRPC building blocks. citeturn13search1turn30search1turn30search3 | Highest team learning curve; enterprise integration tooling is thinner than Java or Go. citeturn13search1turn30search3 | **High** | **Low–Medium** |

**Recommendation.** Use **Java for the control plane** and either **Java or Go for the runtime plane**. A pure-Java platform is the quickest path to shipping because the strongest integration ecosystem is on the JVM; a Java-control-plane plus Go-runtime split is usually the best long-term balance of ecosystem leverage and runtime efficiency. citeturn24search3turn24search4turn29search18turn29search2

| Broker | Why it fits | Main drawbacks | Build effort | Ops cost |
| --- | --- | --- | --- | --- |
| **Kafka** | Strongest general-purpose event backbone for high-throughput data pipelines, durable topic storage, idempotent producers, and exactly-once support within Kafka-based processing. citeturn4search0turn15search6turn16search2turn16search3 | More operationally heavy than RabbitMQ for simple work queues; exactly-once boundaries are narrower than many teams assume. citeturn16search3turn16search4 | **Medium** | **Medium–High** |
| **RabbitMQ** | Best when the core problem is reliable queueing, routing, work distribution, and fast team adoption. Official docs emphasize maturity, reliability, easy deployment, standard protocols, and safety features like confirms and acknowledgements. citeturn4search4turn4search13turn17search1turn17search7 | Less compelling than Kafka or Pulsar for large-scale retained event streams and replay-heavy analytics. citeturn4search4turn4search10 | **Low** | **Low–Medium** |
| **Pulsar** | Best when multi-tenancy, geo-replication, low latency, and topic scale are primary requirements. Official docs emphasize native multi-tenancy, geo-replication, very low latency, and transactions. citeturn4search14turn4search5turn4search2turn18search0turn18search6 | Operational model is more complex than RabbitMQ and less ubiquitous than Kafka in enterprise integration tooling. citeturn4search14turn18search10 | **High** | **High** |

**Recommendation.** Default to **Kafka** unless the platform is primarily queue-centric, in which case choose **RabbitMQ**, or primarily geo-distributed multi-tenant streaming, in which case choose **Pulsar**. citeturn4search0turn4search4turn4search14

| State store | Why it fits | Main drawbacks | Build effort | Ops cost |
| --- | --- | --- | --- | --- |
| **PostgreSQL** | Best default control-plane store. Strong transactional isolation, logical replication, and mature operational footprint make it ideal for metadata, policies, schemas, package catalog, checkpoints, and audit state. citeturn5search5turn5search0turn5search15 | Horizontal write scaling is more constrained than a wide-column store for very large append-heavy workloads. | **Low–Medium** | **Low–Medium** |
| **Cassandra** | Best for very large-scale, highly available distributed state with tunable consistency and multi-master replication. citeturn5search1turn5search7turn5search4 | Poor fit for rich relational control-plane data and strict multi-step transactional workflows. citeturn5search1turn5search4 | **Medium–High** | **Medium–High** |

**Recommendation.** Use **PostgreSQL** for the control plane and checkpoints by default; add **Cassandra** only if the connector runtime must retain massive, geographically distributed state that is not well served by relational patterns. That is an inference from the official transactional and consistency characteristics of each database. citeturn5search5turn5search0turn5search1turn5search4

| Topology | Best use case | Main tradeoff | Build effort | Ops cost |
| --- | --- | --- | --- | --- |
| **On-prem VMs or bare metal** | Regulated environments, data gravity, existing enterprise middleware estates | Highest lifecycle and patching burden; slower elastic scaling | **High** | **High** |
| **Managed cloud Kubernetes** | Fastest path to production, best autoscaling and standardization | Potential cloud lock-in around surrounding services | **Medium** | **Medium** |
| **Self-managed Kubernetes on-prem** | Strong portability and internal platform governance | Highest platform engineering burden | **High** | **High** |
| **Hybrid split-plane** | Central governance with local data execution near sources | More network, tenancy, and policy complexity | **High** | **Medium–High** |

**Recommendation.** Prefer **managed Kubernetes** for greenfield deployments and **hybrid split-plane** for enterprises with sensitive on-prem data estates. Kubernetes deployments, StatefulSets, HPAs, and probes cover the core workload patterns required for a connector platform. citeturn9search12turn9search0turn9search1turn9search2

## Migration and implementation roadmap

The connector SDK should support **declarative**, **adapter**, and **code** modes under one manifest. A compact design is enough:

```yaml
apiVersion: connectors.platform/v1
kind: ConnectorPackage
metadata:
  name: salesforce-orders
  version: 1.3.0
  owner: revenue-platform
spec:
  type: rest
  northbound:
    exposeAs:
      - mcp
      - rest
  auth:
    kind: oauth2_client_credentials
    secretRef: vault://prod/connectors/salesforce
  source:
    openapiRef: registry://openapi/salesforce-orders/3.1.0
  capabilities:
    - name: listOrders
      mode: pull
      pagination: cursor
      outputSchema: registry://schemas/order.v3
    - name: orderEvents
      mode: webhook
      outputSchema: registry://schemas/order-event.v2
  policies:
    pii: moderate
    egressProfile: crm-saas
    rateLimitProfile: vendor-default
  compatibility:
    runtimeApi: v1
    backwardCompatibleWith:
      - 1.2.x
```

That manifest extends Pinkfish’s current “custom integration + auth + MCP server setup” model into something that is portable across runtime types and publication workflows. Pinkfish already proves the value of auth-aware declarative setup and OpenAPI-derived tool generation; the new design simply turns those into packageable, governed artifacts. citeturn2view0turn2view1turn3search4

A minimal runtime SDK can be expressed as a lifecycle interface:

```ts
interface ConnectorPlugin {
  spec(): ConnectorSpec
  validate(config: ConnectionConfig): ValidationResult
  discover(ctx: DiscoverContext): CapabilityCatalog
  plan(req: PlanRequest): ExecutionPlan
  execute(req: ExecuteRequest): ExecuteResult | AsyncHandle
  checkpoint(state: RuntimeState): Checkpoint
  health(): HealthReport
  upgrade(fromVersion: string, toVersion: string): UpgradePlan
  teardown(): void
}
```

The important design choice is that **specification, planning, execution, and checkpointing are separate hooks**. That keeps runtime policy and scheduling decisions outside connector business logic, which is essential for safe retries, backpressure, and version migration.

A useful northbound API contract should be explicit about correlation, idempotency, and compatibility:

```http
POST /v1/connections/{connectionId}/actions/{capability}
Idempotency-Key: 5a0fd6c2-9f3d-4dc9-b15b-b0b6a3b1f8aa
Content-Type: application/json

{
  "input": {
    "customerId": "C-10231",
    "updatedAfter": "2026-07-01T00:00:00Z"
  },
  "executionMode": "sync",
  "schemaVersion": "order.v3"
}
```

```json
{
  "runId": "run_01JZ...",
  "status": "accepted",
  "deliverySemantics": "at-least-once-idempotent",
  "traceId": "0af7651916cd43dd8448eb211c80319c",
  "result": {
    "records": 148,
    "nextCheckpoint": "eyJjdXJzb3IiOiI..."
  }
}
```

Using an idempotency key for unsafe verbs is consistent with the emerging HTTP pattern for making POST/PATCH fault-tolerant, while the framework-specific delivery semantics field prevents false assumptions about guarantees. citeturn11search1turn11search16turn7search6

A compact internal gRPC contract works well for scheduler-to-runtime traffic:

```proto
syntax = "proto3";

package connectors.runtime.v1;

message ExecuteRequest {
  string tenant_id = 1;
  string connector = 2;
  string version = 3;
  string capability = 4;
  bytes input = 5;
  string input_schema = 6;
  string checkpoint = 7;
  string idempotency_key = 8;
}

message ExecuteResponse {
  string run_id = 1;
  string status = 2;
  string output_schema = 3;
  bytes output = 4;
  string next_checkpoint = 5;
  repeated string warnings = 6;
}

service ConnectorRuntime {
  rpc Execute(ExecuteRequest) returns (ExecuteResponse);
}
```

This is a good fit because gRPC uses Protocol Buffers as its default IDL and supports both unary and streaming semantics, so the same model can evolve into stream delivery later if needed. citeturn7search0turn7search15turn32search17

Migration from Pinkfish should be done in five deliberate waves. First, **inventory** existing Pinkfish custom integrations, service keys, tool names, connections, workflows, trigger types, and monitor baselines. Second, **ingest** existing OpenAPI specs and auth definitions into the new package registry. Third, stand up an **MCP compatibility gateway** that preserves Pinkfish-style service-key prefixes and tool names so existing workflows do not break. Fourth, run **shadow executions** for selected connectors and compare payloads, latency, error rates, and checkpoint behavior. Fifth, cut over by connector family, not by all-at-once platform rewrite. Pinkfish explicitly notes that tool names are prefixed by service key and that deleting custom MCP servers can leave workflows failing at call time, so alias preservation and usage auditing are migration-critical. citeturn2view1turn2view2turn31view0

The connector development lifecycle should be standardized as follows. **Local development** uses declarative manifests or SDK skeletons plus live-sandbox credentials. **Validation** includes schema linting, auth linting, compatibility checks, and contract tests. **Integration testing** should use Testcontainers wherever realistic local dependencies are possible, because it provides real ephemeral services rather than mocks. **CI** should use matrix builds to test runtime versions, target versions, and connector variants; GitHub Actions’ matrix and reusable workflow capabilities are a good fit. **Publication** should sign artifacts and attach provenance. **Runtime promotion** should move through dev, staging, and production environments using immutable versions. **Deprecation** should follow SemVer and compatibility policy rather than silent replacement. citeturn25search4turn25search10turn26search0turn26search1turn26search4turn25search0turn27search3turn27search19

A phased implementation roadmap that is realistic and actionable looks like this:

| Phase | Objective | Key deliverables | Exit criteria | Effort |
| --- | --- | --- | --- | --- |
| **Foundation** | Define platform contracts and package model | Canonical manifest, runtime API, schema strategy, delivery semantics matrix, security model | Architecture decision record set approved | **Medium** |
| **Core control plane** | Build governance backbone | Catalog, package registry, secret refs, RBAC, schema registry integration, publishing pipeline | Connector packages can be registered, versioned, signed, and policy-checked | **High** |
| **Core runtime plane** | Build general execution engine | Worker runtime, retries, checkpoints, DLQ, backpressure, observability hooks | One connector each for REST, DB, queue, file, and stream classes passes conformance tests | **High** |
| **Northbound interfaces** | Expose connectors to workflows and AI tools | MCP gateway, REST facade, internal gRPC contract, service-key aliasing | Pinkfish-style tool exposure works end-to-end | **Medium** |
| **Migration wave** | Land compatibility path from Pinkfish | OpenAPI importers, alias mapping, shadow mode, monitor comparison dashboards | At least one production-equivalent Pinkfish integration family dual-runs cleanly | **High** |
| **Hardening and scale** | Production readiness | SLOs, alert rules, autoscaling, chaos tests, multi-tenant quotas, deprecation workflows | Platform meets latency, error-budget, and recovery targets in staged load tests | **High** |
| **Developer acceleration** | Reduce connector authoring cost | SDK generators, low-code templates, golden-test fixtures, starter repos, docs | New connector time-to-first-success materially reduced | **Medium** |

The best immediate blueprint, if starting now, is this: **control plane in Java**, **runtime workers in Go or Java**, **PostgreSQL for metadata**, **Kafka for asynchronous data plane**, **OpenAPI + Protobuf + schema registry for contracts**, **Vault for secrets**, **Kubernetes for orchestration**, **OpenTelemetry + Prometheus + Alertmanager + Loki + Jaeger for operations**, **SPIFFE/SPIRE where zero-trust workload identity is needed**, and an **MCP gateway** for AI-facing compatibility. That blueprint is the most practical synthesis of Pinkfish’s proven UX model and the best-supported capabilities in the official ecosystem sources reviewed here. citeturn2view0turn2view1turn2view2turn29search18turn29search2turn5search5turn15search6turn3search4turn6search3turn10search17turn9search12turn3search2turn19search0turn19search10turn19search23turn28search0turn3search0