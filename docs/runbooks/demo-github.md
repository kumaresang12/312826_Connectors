# Demo: github end-to-end (API-tool lane)

**Goal:** prove the reference `github` connector reading *real* data from a
*real* repository, end to end through the runtime plane — both
unauthenticated (public repo) and authenticated (fine-grained PAT via
Vault).

This is a **real** integration: the runtime worker runs the `github`
connector, which calls `api.github.com` over HTTPS, paginates GitHub's
`Link` response header, and emits one record per issue / PR / commit (or
a single object for `get_repo` / `get_issue`). Auth is **optional** — with
no token the connector reads public repos; with a PAT (resolved from
Vault at run time) it reads private repos and gets the higher rate limit.

---

## What the harness gives you

| Piece | Where |
|---|---|
| Package in the catalogue | `package-seeder` with `CF_SEED_GITHUB=1` (on by default in compose) |
| Worker subscription | `runtime-worker` `CF_WORKER_KAFKA_CONNECTORS` includes `github` |
| Results → run status | `control-plane-api` results consumer (`CF_CONTROL_KAFKA_CONNECTORS` includes `github`) |
| Tenant + (optional) Vault PAT + config | `deploy/local/fixtures/github/register.sh` |
| Connector | `connectors/github` `GitHubConnector` |

## Capabilities

| Capability | Mode | Endpoint |
|---|---|---|
| `list_issues` | batch (paginated) | `GET /repos/{owner}/{repo}/issues` (PRs filtered out) |
| `list_pull_requests` | batch (paginated) | `GET /repos/{owner}/{repo}/pulls` |
| `list_commits` | batch (paginated) | `GET /repos/{owner}/{repo}/commits` |
| `get_issue` | request/response | `GET /repos/{owner}/{repo}/issues/{number}` |
| `get_repo` | request/response | `GET /repos/{owner}/{repo}` |

---

## 1. Register the demo

The package is already published + the tenant already exists on a default
`docker compose up`. To (re)register and print the connection config:

```bash
# Public repo, unauthenticated (default owner/repo = octocat/hello-world):
deploy/local/fixtures/github/register.sh

# Authenticated against a private repo (seeds the PAT into Vault + registers
# the secret ref so it shows in the console Secrets section):
OWNER=my-org REPO=my-repo \
  GITHUB_TOKEN=ghp_xxx_or_github_pat_xxx \
  CREATE_INSTANCE=1 \
  deploy/local/fixtures/github/register.sh
```

`CREATE_INSTANCE=1` also creates the connector instance via the API;
otherwise paste the printed config into the console's **New connection**
wizard (Connectors → GitHub → New connection).

> **Credential:** create a **fine-grained PAT** scoped to the target
> repo(s) with **read-only** *Issues* (and *Contents* if you later add file
> reads). The value is written to Vault at
> `secret/data/tenants/<tenant>/connectors/github/<connection>#token`; only
> the `vault://` *reference* is stored on the connection.

## 2. Trigger a run

Use the console's **Trigger run** button on the connection detail page, or
the control-plane `:execute` endpoint (it forwards to northbound-rest with
the `Idempotency-Key` header for you). `:execute` takes the instance **id**
(UUID), not the name:

```bash
IID=$(curl -s 'http://localhost:8080/v1/connectors?package_name=github' \
  -H 'x-cf-principal: spiffe://local/demo' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)[0]["id"])')

curl -s -X POST "http://localhost:8080/v1/connectors/${IID}:execute" \
  -H 'content-type: application/json' \
  -H 'x-cf-principal: spiffe://local/demo' \
  -d '{"capability":"get_repo","input":{}}'

# List-style capabilities accept state / since / per_page / max_events;
# list_commits also accepts sha (branch/ref).
curl -s -X POST "http://localhost:8080/v1/connectors/${IID}:execute" \
  -H 'content-type: application/json' \
  -H 'x-cf-principal: spiffe://local/demo' \
  -d '{"capability":"list_commits","input":{"max_events":5}}'
```

## 3. See the result

The run flips `pending → succeeded` in the console (the control-plane
results consumer bridges `cf.results.github` back into the run store), and
the emitted records show on the run's **Records** panel. From the API:

```bash
curl -s "http://localhost:8080/v1/runs/<run_id>" \
  -H 'x-cf-principal: spiffe://local/demo'
```

You can also read the results topic directly:

```bash
docker compose exec kafka kafka-console-consumer \
  --bootstrap-server localhost:9092 \
  --topic cf.results.github --from-beginning --timeout-ms 6000
```

---

## Notes / known gaps

- **`get_repo` / `list_commits` return data even when the repo has no
  issues.** `list_issues` / `list_pull_requests` can legitimately return
  **0 records** (a repo with no issues/PRs) — that is still a successful
  run.
- **Rate limits.** Unauthenticated calls use GitHub's low anonymous budget
  (60/hr). A `403` with `X-RateLimit-Remaining: 0` is surfaced as a
  retryable `RateLimitedError` (not an auth failure).
- **Version pin.** New capabilities landed in `github@0.2.0`. Upgrading an
  existing connection via `:upgrade` re-registers it with the runtime
  plane at the new version (there is no separate northbound `/upgrade`
  hook).
