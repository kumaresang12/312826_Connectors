# GitHub connector

The `github` connector is a declarative **REST API-tool (P1) lane reference
implementation**. It reads issues, pull requests, commits, and repository
metadata via the GitHub REST API, paginating through the `Link` response header.

Source: [`connectors/github/src/cf_connector_github/connector.py`](../../../connectors/github/src/cf_connector_github/connector.py)
· Package README: [`connectors/github/README.md`](../../../connectors/github/README.md)

| Fact | Value |
|---|---|
| Entry-point / connector name | `github` (`connector_framework.plugins`) |
| Package (wheel) | `cf-connector-github` (dir `connectors/github/`) |
| Manifest `name` | `github`, version `0.2.0` |
| Auth model | **Optional** fine-grained PAT (bearer). Unauthenticated public reads allowed. |
| Runtime topic | `cf.runs.github` → `cf.results.github` (DLQ `cf.dlq.github`) |
| MCP tool prefix | `github__<capability>` |
| Ingestion corpus | **None** — no Enterprise Memory sync (see [ingestion.md](./ingestion.md)). |

## Documentation index

| Doc | What it covers |
|---|---|
| [connection.md](./connection.md) | Config fields, the optional PAT, unauthenticated reads, Vault paths, registration. |
| [mcp.md](./mcp.md) | Exposing the read capabilities as MCP tools. |
| [rest.md](./rest.md) | Driving reads over the northbound REST action API. |
| [webhook.md](./webhook.md) | Outbound HMAC webhooks for run results (and why the memory sink no-ops for GitHub). |
| [ingestion.md](./ingestion.md) | Why GitHub declares no ingestion corpus, and what adding one would take. |

## Capabilities

| Capability | Mode | Traits | Endpoint | Summary |
|---|---|---|---|---|
| `list_issues` | `BATCH` | `PAGINATION` | `GET /repos/{owner}/{repo}/issues` | Issues updated ≥ `since`, walking the `Link` header. PRs filtered out. |
| `list_pull_requests` | `BATCH` | `PAGINATION` | `GET /repos/{owner}/{repo}/pulls` | PRs; honours `state` (open/closed/all). |
| `list_commits` | `BATCH` | `PAGINATION` | `GET /repos/{owner}/{repo}/commits` | Commits on the default/given branch; honours `since` + `sha`. |
| `get_issue` | `REQUEST_RESPONSE` | — | `GET /repos/{owner}/{repo}/issues/{number}` | One issue by number. |
| `get_repo` | `REQUEST_RESPONSE` | — | `GET /repos/{owner}/{repo}` | Repository metadata object. |

All five are read capabilities → all are eligible as MCP tools. `discover(config)`
returns a **static** catalog (Issue, PullRequest, Commit, Repository).

Pagination note: GitHub paginates with the **`Link` response header**
(`rel="next"`), not a body cursor. The connector follows the absolute `next` URL
verbatim and stops when GitHub omits `rel="next"` (`SupportsPagination.paginate`
+ `_next_link`). The `/issues` listing includes PRs (a PR is an issue in GitHub's
model), so `list_issues` drops objects carrying a `pull_request` key.

## Routes into GitHub

```
 Agent ── tools/call ─────────▶┐
 REST  ── POST .../actions ────┤  control-plane / scheduler ─▶ cf.runs.github
                               │       runtime-worker ── GitHubConnector ── GitHub REST (bearer / anon)
                               │            │
                               │            ▼ cf.results.github ─▶ northbound-events ─▶ cf.events.*
                               │                                        │
                               │                                        ▼ northbound-webhooks
```

| Route | Trigger | Doc |
|---|---|---|
| MCP | Agent `tools/call` | [mcp.md](./mcp.md) |
| REST | `POST /v1/connections/{id}/actions/{cap}` | [rest.md](./rest.md) |
| Outbound webhook | Run result → `cf.events.*` → subscription | [webhook.md](./webhook.md) |
| Ingestion | **not applicable** | [ingestion.md](./ingestion.md) |

## Full path — the shared run lane (MCP and REST)

Both the MCP and REST routes converge on the same control-plane → Kafka → worker
→ plugin execution. The trigger differs; everything below the dispatcher is
identical.

```
Agent (tools/call)  ─┐
REST (POST .../actions)─┤
                     ▼
northbound-mcp / northbound-rest   ── build a RunRequest
  │                                   (MCP: ControlPlaneBridgeDispatcher, control_plane_dispatch.py:91)
  ▼
control-plane-api → scheduler → Kafka topic  cf.runs.github
  ▼
runtime-worker            ── loads GitHubConnector plugin (worker.py:113,135)
  │                          runs Executor: validate → plan → execute → checkpoint
  ▼
GitHubConnector.execute()  ── _headers: optional Bearer PAT from Vault (connector.py:464)
  │  (connector.py:383)        GET api.github.com/repos/{owner}/{repo}/... (Link-header paging)
  ▼
records → cf.results.github → control-plane run store
  ▲
caller polls GET /v1/runs/{run_id} until terminal, then reads records
```

Per-route detail: [mcp.md](./mcp.md), [rest.md](./rest.md).

## Error taxonomy

HTTP status → SDK taxonomy (ADR-0003), `_classify_http`:

| HTTP | SDK error | Runtime |
|---|---|---|
| `429`, or `403` with `X-RateLimit-Remaining: 0` | `RateLimitedError` (honours `Retry-After` / `X-RateLimit-Reset`) | retry |
| `401`, `403` (auth) | `AuthError` | DLQ |
| `404` | `NotFoundError` | DLQ |
| `5xx` | `TransientTargetError` | retry |
| other `4xx` | `TerminalError` | DLQ |

The `403`-with-zero-remaining special case matters: GitHub signals both auth
failures and rate-limit exhaustion with `403`, so the connector inspects
`X-RateLimit-Remaining` to decide retry vs DLQ.
