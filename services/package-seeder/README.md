# package-seeder

Phase 5.6.1 — one-shot init container that publishes a reference
connector package on local-stack boot.

## Why

`POST /v1/connectors` (create connection) hard-requires a package
version in state `PUBLISHED`. A fresh `docker compose up` on
`deploy/local/` has zero packages, so the web console's "New
connection" wizard fails on step 1 with `no published package for
<slug>`. This service closes that gap.

## What it does

On start, the seeder:

1. Loads the manifest for `salesforce-orders` from the bundled
   connector's `spec()` (single source of truth — the same manifest
   the runtime would return live).
2. `POST`s the manifest to the control plane's `POST /v1/packages`
   JSON dry-run path (no wheel bytes; the local stack uses
   `AllowAllVerifier` and does not require a signed artifact for a
   `PUBLISHED` version row).
3. Transitions the version DRAFT -> VERIFIED -> PUBLISHED via
   `POST /v1/packages/{name}/versions/{version}/lifecycle`.
4. Exits 0 on success, non-zero on unrecoverable failure.

It is idempotent: a re-run against a control plane that already has
the version returns 409 on step 2 and the seeder resumes from the
current lifecycle state instead of failing.

It retries on transient failures (connection refused, 5xx) with
jittered backoff for up to 30 seconds — the control-plane pod may
take a moment past `service_healthy` to actually accept the first
request.

## Non-goals

- Not a long-running service. `main()` returns; the container exits.
- Does not sign the wheel. Local dev only; production seeding is
  handled by the reusable publish pipeline in
  `.github/workflows/publish-connector.yml`.
- Does not touch `northbound-rest` or any other plane. It only writes
  to `control-plane-api`.

## Configuration

Environment variables (with defaults, all prefixed `CF_SEEDER_`):

| Variable                       | Default                          | Meaning                                             |
| ------------------------------ | -------------------------------- | --------------------------------------------------- |
| `CF_SEEDER_CONTROL_PLANE_URL`  | `http://control-plane-api:8080`  | Base URL of the target control plane.               |
| `CF_SEEDER_PRINCIPAL`          | `spiffe://local/package-seeder`  | Value for the `X-CF-Principal` header.              |
| `CF_SEEDER_MAX_ATTEMPTS`       | `30`                             | Maximum retry attempts against transient failures.  |
| `CF_SEEDER_BACKOFF_SECONDS`    | `1.0`                            | Base delay between retries (jittered).              |
| `CF_SEEDER_TIMEOUT_SECONDS`    | `10.0`                           | Per-request HTTP timeout.                           |

## Entry point

Runnable as `python -m package_seeder`. Supports `--check` for the
Docker healthcheck contract (exits 0 without touching the network).
