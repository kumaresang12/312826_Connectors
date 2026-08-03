# GitHub over MCP

MCP exposes GitHub's read capabilities as agent-callable tools. The dispatch path
is identical to every connector: `tools/call` → control plane → `cf.runs.github`
→ `runtime-worker` → `GitHubConnector` → GitHub REST, with records polled back and
returned to the caller.

Service: `northbound-mcp` (`http://localhost:8084`, env prefix `CF_MCP_`).

## Tool names

Tools are named `<connector>__<capability>`. All five GitHub capabilities are
read-mode, so all are eligible:

| MCP tool | Capability |
|---|---|
| `github__list_issues` | `list_issues` |
| `github__list_pull_requests` | `list_pull_requests` |
| `github__list_commits` | `list_commits` |
| `github__get_issue` | `get_issue` |
| `github__get_repo` | `get_repo` |

## Exposure is opt-in and read-only

Nothing is exposed by default. List the capabilities you want in `CF_MCP_EXPOSURE`
(JSON); titles/descriptions come from the published manifest:

```json
[
  {
    "connector": "github",
    "tenant": "dev",
    "connections": "cf-repo",
    "capabilities": ["list_issues", "list_pull_requests", "list_commits", "get_issue", "get_repo"]
  }
]
```

The exposure guard would reject any `webhook`/`stream` mode or
`write`/`action`/`event` classification, but GitHub declares none of those — every
capability is a plain read.

## Full path — how CF connects to GitHub via MCP

```
Agent (LLM)
  │  MCP tools/call  { name: "github__list_issues", arguments: {state: "open"} }
  ▼
northbound-mcp            ── looks up tool in ToolCatalog (operator allowlist)
  │                          strips `connection` handle, builds a RunRequest
  ▼
ControlPlaneBridgeDispatcher   (control_plane_dispatch.py:91)
  │  GET  /v1/connectors?package_name=github&tenant_id=<t>   (pick instance)
  │  POST /v1/connectors/{instance_id}:execute
  ▼
control-plane-api → scheduler → Kafka topic  cf.runs.github
  ▼
runtime-worker            ── loads GitHubConnector plugin (worker.py:113,135)
  │                          runs Executor: validate → plan → execute → checkpoint
  ▼
GitHubConnector.execute()  ── _headers: optional Bearer PAT from Vault (connector.py:464)
  │  (connector.py:383)        GET api.github.com/repos/{owner}/{repo}/issues
  │                            walks Link header (rel="next"), drops PRs
  ▼
records → cf.results.github → control-plane run store
  ▲
northbound-mcp polls GET /v1/runs/{run_id} until terminal, returns records
```

Whitelist-first; the routing `connection` arg is stripped before the input is
forwarded; the bridge goes through the control plane (only place records are
HTTP-observable) and polls to completion. Failures become `TOOL_DISPATCH_FAILED`.

## Example tool arguments

`github__list_issues`:

```json
{ "state": "open", "since": "2026-01-01T00:00:00Z", "per_page": 100, "max_events": 200 }
```

`github__list_commits`:

```json
{ "sha": "main", "since": "2026-06-01T00:00:00Z", "max_events": 100 }
```

`github__get_issue`:

```json
{ "number": 1234 }
```

`github__get_repo` takes no arguments (owner/repo come from the connection).

Multi-connection tenants add a routing handle: `{ "connection": "cf-repo", … }`.

## Rate-limit behaviour worth knowing

If the connection has no `token`, calls run unauthenticated against GitHub's low
anonymous rate limit — an agent doing repeated `list_*` calls can exhaust it and
see `RateLimitedError` (surfaced as a failed dispatch). Provision a fine-grained
PAT (see [connection.md](./connection.md)) for anything beyond light demo use.
