# cf-connector-github

Declarative REST connector for **GitHub issues** — the reference
implementation for the P1 *API-tool* lane.

## Capabilities

| Capability    | Mode             | Traits      | Endpoint |
|---------------|------------------|-------------|----------|
| `list_issues` | `BATCH`          | `PAGINATION`| `GET /repos/{owner}/{repo}/issues` |
| `get_issue`   | `REQUEST_RESPONSE` | —         | `GET /repos/{owner}/{repo}/issues/{number}` |

`list_issues` walks GitHub's **`Link` response header** (`rel="next"`) to
paginate and drops pull requests (a PR is an "issue" in GitHub's data
model, but this capability returns issues). It honours `since`, `state`,
`per_page`, and an optional `max_events` cap.

## Configuration

| Field      | Required | Default                  | Notes |
|------------|----------|--------------------------|-------|
| `base_url` | no       | `https://api.github.com` | Set to a GHE Server `…/api/v3` URL for Enterprise. |
| `owner`    | yes      | —                        | Repository owner (user or org). |
| `repo`     | yes      | —                        | Repository name. |
| `token`    | no       | —                        | Fine-grained PAT (read-only Issues). Omit to read public repos unauthenticated. |

Auth is **optional**: without a token the connector reads public repos
unauthenticated (subject to GitHub's low anonymous rate limit); with a
fine-grained PAT it sends `Authorization: Bearer <token>` for higher
limits and private-repo access.

## Credential (when you're ready to authenticate)

Create a **fine-grained personal access token** scoped to the target
repo(s) with **read-only** access to *Issues* (and *Contents* if you
later add file reads), then store it in Vault:

```bash
vault kv put secret/tenants/<tenant>/github token=<PAT>
```

and reference it from the connection config as
`vault://kv/data/tenants/<tenant>/github#token`.

## Error taxonomy

HTTP status is mapped to the SDK taxonomy (ADR-0003): `401`/`403` →
`AuthError` (a `403` with `X-RateLimit-Remaining: 0` is treated as a
retryable `RateLimitedError`), `404` → `NotFoundError`, `429` →
`RateLimitedError` (honours `Retry-After` / `X-RateLimit-Reset`), `5xx`
→ `TransientTargetError`, other `4xx` → `TerminalError`.
