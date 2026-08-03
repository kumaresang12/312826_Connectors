# cf — connector-framework developer CLI

`cf` is the day-to-day CLI for authors of connector-framework plugins.
It is intentionally stdlib-only so it installs cleanly in any Python
3.11+ environment without pulling extra wheels.

## Subcommands

- `cf new <template> <path>` — scaffold a new connector from one of the
  built-in templates (`rest-pull`, `rest-webhook`, `db-cdc`,
  `sftp-batch`, `kafka-stream`).
- `cf validate <connector-dir>` — load the connector's plugin class
  and call `spec()` to catch obvious wiring problems.
- `cf test <connector-dir>` — run the connector's pytest suite.
- `cf publish <connector-dir>` — thin shim over
  `tools.publish_connector` (used in CI).
- `cf run --local` — resolve and print the local dev-harness wiring
  (`deploy/local/docker-compose.yaml`). With `--dry-run` it does not
  shell out to Docker.
- `cf doctor` — sanity-check the developer environment.
- `cf policy` — helpers for the policy plane (bundle sync, etc.).

Run `cf --help` for the authoritative list.

## Install

The CLI is a member of the repo's `uv` workspace. From the repo root:

```bash
uv sync --extra dev
```

That places a `cf` entry-point on `PATH` inside the workspace `.venv`.
