# Welcome to the Connectors Module of ReInvention.AI Platform

Connectors is a standalone connector execution boundary product that provides:
•	Safe, repeatable connectivity to external systems and partner MCP servers.
•	Safe, repeatable connectivity to internal tool servers when they are onboarded and governed as if they were external systems.
•	A connector gateway that enforces authentication, authorization, audit, and policy controls at the boundary.
  - connector capabilities
  - supported operations/resources
  - schema contracts and versioning
•	Request/response filtering and data minimization to prevent exfiltration and leakage.
This product is independently marketable as:
•	“Enterprise integration gateway for AI workflows”
•	“Governed connector plane with audit and compliance evidence”
•	“Partner MCP connectivity boundary”

## Repository Overview
This repository is structured to ensure efficient navigation and quick access to relevant production code. It is maintained with a focus on clarity, organization, and adherence to best practices.

### Key Features:
- **Source Code Only**: This repository is strictly for source code. Please avoid committing any artifacts.
- **Branching Strategy**: We follow a structured branching model with the following branches ([DevOps principles](https://acn-reinvention-ai.atlassian.net/wiki/spaces/RIAI/pages/51183640/DevOps+principles)):
  - `dev`: For ongoing development.
  - `release`: For preparing production-ready releases.
  - `main`: The stable branch for production.
  - Additional version-related branches may be introduced post-General Availability (GA).
- **Code Ownership**: The `CODEOWNERS` file defines the responsible individuals or teams for maintaining the repository and ensuring compliance with established rules.
- **Dynamic Application Scans**: Bruno collections are maintained in a dedicated folder to support dynamic application scanning needs.

## Codebase

Python 3.11+ across every plane, with a TypeScript web console. The stack choice
is locked in [ADR-0001](docs/adr/0001-python-only-stack.md).

```
libs/          14 shared packages — contracts (cf-core), the connector SDK
               (cf-sdk), and the cross-cutting planes: auth, authz, policy,
               DLP, bus, telemetry, parsing, approvals, HTTP, gRPC protos
connectors/    35 connector packages — ServiceNow, SAP, GitHub, S3, Slack,
               Confluence, Entra ID, Intune, Genesys and more
services/      17 runnable services (see below)
web-console/   TanStack Start SPA — catalogue, connections, runs, approvals
deploy/        local (Docker Compose), k8s (kind), keda, prometheus, client-aws
docs/          architecture, ADRs, deployment, per-connector guides, runbooks
tests/         cross-package integration tests
```

The services divide into six groups:

| Group | Services |
| --- | --- |
| Control plane | `control-plane-api` — governance backbone, console gateway, pipeline engine |
| Northbound (consumer surfaces) | `northbound-rest`, `northbound-events`, `northbound-webhooks`, `northbound-mcp` |
| Southbound (inbound intake) | `southbound-events` |
| Runtime | `runtime-worker`, `retry-orchestrator`, `scheduler` |
| Governance satellites | `approvals`, `policy-plane`, `dlp`, `dlq-replay`, `schema-registry-proxy` |
| Supporting | `ingestion` (Temporal-durable Enterprise Memory lane), `package-seeder`, `eval-harness` |

A capability is declared in a connector's manifest with a classification
(`READ`/`WRITE`/`ACTION`/`EVENT`) and a gate (`AUTO`/`POLICY`/`HUMAN`/`JIT`).
The gate is what the runtime enforces: anything gated `HUMAN` or `JIT` is
refused on the direct `:execute` path and must travel the pipeline lane, where
the approval is durable. See [docs/connectors/pipelines.md](docs/connectors/pipelines.md).

## Quick start

```bash
uv sync --all-extras
uv run pytest
uv run ruff check .
uv run mypy libs services
```

Bring up the whole stack locally — every service, Keycloak, Vault, Kafka,
Temporal and the memory sink — with one command:

```bash
./deploy/local/up.sh      # Docker Compose
./deploy/local/down.sh
```

Or on Kubernetes, which creates its own `kind` cluster and installs everything
into a single namespace on the same ports:

```bash
./deploy/k8s/up.sh        # creates the cluster + installs everything
./deploy/k8s/down.sh      # stop; --volumes to wipe data, --cluster to remove
```

Either way the console lands on <http://localhost:8091> and the control-plane
API on <http://localhost:8080/docs>. The two stacks bind the same host ports, so
run one at a time.

## Documentation

| Topic | Start here |
| --- | --- |
| Architecture | [`docs/architecture/deep-research-report.md`](docs/architecture/deep-research-report.md) — the blueprint |
| Decisions | [`docs/adr/`](docs/adr/) — 8 Architecture Decision Records |
| Delivery guarantees | [`docs/architecture/delivery-semantics.md`](docs/architecture/delivery-semantics.md) |
| Security model | [`docs/architecture/security-model.md`](docs/architecture/security-model.md) — SPIFFE / Vault / RBAC |
| Deployment | [`docs/deployment/`](docs/deployment/) — [Docker](docs/deployment/docker.md), [Kubernetes](docs/deployment/kubernetes.md), [connections](docs/deployment/connections.md), [users & auth](docs/deployment/users-and-auth.md) |
| Connectors | [`docs/connectors/`](docs/connectors/) — per-connector guides, pipelines, sinks |
| Integration status | [`docs/master-records/`](docs/master-records/) — what is built per integration, and what is not |
| Operations | [`docs/runbooks/`](docs/runbooks/), [`docs/operations/`](docs/operations/) |
| Roadmap | [`docs/planning/production_implementation.md`](docs/planning/production_implementation.md) |

### Local credentials

Three files carry live credentials and are deliberately gitignored:
`deploy/local/.env`, `deploy/local/fixtures/vault-secrets.local.env`, and
`docs/connectors/credentials/s3_connectors.md`. Copy the `.example` templates
next to the first two and fill in your own. A credential-free boot is valid —
the stack comes up and the read lanes that need no secret still work.

## Development Guidelines
- Follow the [DevOps principles of the ReInvention.AI platform](DevOps principles - Reinvention_AI - Confluence).
- Keep the repository clean and organized for efficient collaboration.
- Leverage templates and actions from the following resources:
  - [Architecture Blueprints](https://github.com/Accenture-NEU/312826_architecture_blueprints)
  - [CI/CD Actions](https://github.com/Accenture-NEU/312826_ci-cd)

## Continuous Integration (CI) Pipeline
As a contributor, you are responsible for the CI pipeline. Ensure that all changes are matching the guidelines in each static branch. Inform the `neu.riai.devops` team about any newly added artifacts that require deployment pipelines into environments.

---

Thank you for contributing to the Connectors Module! Your efforts help us build a connected and efficient ecosystem.
