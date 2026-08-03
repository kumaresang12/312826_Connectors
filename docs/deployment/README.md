# Deployment guide

End-to-end instructions for standing up the connector framework, creating
users, and creating connections — from a laptop to a Kubernetes cluster.

Read the pages in order the first time; each builds on the previous one.

| # | Page | What it covers |
|---|------|----------------|
| 1 | [`local-development.md`](./local-development.md) | The single-command local harness (`up.sh`): prerequisites, bring-up, profiles, memory backend, the webhook sink, ports, verification, troubleshooting. |
| 2 | [`docker.md`](./docker.md) | Running with plain Docker Compose (no `up.sh`), how the images are built, environment layering, and what to change for a self-hosted Docker deployment. |
| 3 | [`kubernetes.md`](./kubernetes.md) | A production Kubernetes blueprint: namespace, infra, secrets/Vault, migration Jobs, per-service Deployments, Services/Ingress, and KEDA autoscaling. |
| 4 | [`users-and-auth.md`](./users-and-auth.md) | Auth modes (`dev` vs `keycloak`), the seeded Keycloak realm, **creating users**, tenants, Personal Access Tokens (PATs), and RBAC bindings. |
| 5 | [`connections.md`](./connections.md) | **Creating a connection** three ways (web console, `northbound-rest`, `control-plane`), Vault secret refs, and copy-paste payloads for S3 / ServiceNow / GitHub. |

## The 60-second mental model

The platform is a set of small Python services on a Kafka bus, fronted by a
control plane and a web console. There are two data planes:

- **Tool plane** — an agent (or REST/MCP client) asks a connector to *do*
  something. The request becomes a `RunRequest` on Kafka, a `runtime-worker`
  picks it up, runs the connector against the vendor API, and the result comes
  back on a results topic.
- **Ingestion plane** — a connector's corpus is synced into Enterprise Memory
  (Cognee) for retrieval, either on a schedule (Temporal `ingestion-worker`) or
  via a signed webhook (`ingestion-webhook-sink`).

Everything a connector needs to reach a vendor — endpoints, regions, and
**secret references** — lives in a **connection**. Secrets themselves live in
**Vault**; the connection only stores `vault://…` pointers.

```
                        ┌───────────────┐
   web console  ───────▶│ control-plane │──▶ Postgres (state)
   REST / MCP   ───────▶│     API       │──▶ Kafka  (cf.runs.*)
                        └──────┬────────┘
                               │ registers
                               ▼
                        northbound-rest ──▶ runtime-worker ──▶ vendor API
                                                    │
                                                    ├─▶ Vault (resolve vault://)
                                                    └─▶ cf.results.* ──▶ control-plane
```

## Choosing a path

- **Just want to try it / develop a connector?** → [`local-development.md`](./local-development.md).
  One command, real OIDC, everything on your laptop.
- **Self-hosting on a VM with Docker?** → [`docker.md`](./docker.md).
- **Running in production on Kubernetes?** → [`kubernetes.md`](./kubernetes.md),
  then wire real Vault/Postgres/Kafka and the KEDA autoscaler.

Regardless of path, once services are up you follow the same two steps:
**[create a user / tenant](./users-and-auth.md)**, then
**[create a connection](./connections.md)**.

## Prerequisites (all paths)

| Tool | Version | Needed for |
|------|---------|-----------|
| Docker + Docker Compose v2 | recent | local + docker paths |
| `git`, `bash`, `curl`, `python3` | any | scripts, token minting, health checks |
| `uv` | ≥ 0.4 | running a service on the host (optional) |
| `kubectl` + a cluster, `helm`/`kustomize` | — | Kubernetes path |
| AWS credentials with `bedrock:InvokeModel` | — | only if Cognee should build the knowledge graph |

> **Security note.** The local harness ships public dev credentials (Vault root
> token `cf-dev-token`, Keycloak `admin/admin`, Postgres `cf/cf`). These are for
> laptops only. The Kubernetes and Docker pages call out every one of them and
> what to replace it with.
