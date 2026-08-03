# CI publish pipeline

> Phase 1 deliverable: **"Publishing pipeline (GitHub Actions reusable
> workflow): build wheel → run conformance tests → `sigstore-python`
> sign → push to private index → register with control plane."**
> Source: [`docs/planning/phased_implementation.md`](../planning/phased_implementation.md#phase-1--core-control-plane-weeks-512).

This document describes the reusable GitHub Actions workflow that
takes a connector source tree from lint through to a signed,
control-plane-registered release.

## Layout

```
.github/
  actions/
    setup-uv/action.yml            # composite: pinned uv + Python + optional `uv sync`
  workflows/
    ci.yml                         # monorepo lint + type-check + test matrix
    publish-connector.yml          # REUSABLE (workflow_call) publish pipeline
    example-connector-release.yml  # example caller: tag -> publish
tools/
  publish_connector.py             # multipart POST to /v1/packages (stdlib + httpx)
  tests/test_publish_connector.py  # covers manifest loading, multipart shape, CLI exit codes
```

## The reusable workflow

`publish-connector.yml` is invoked with `workflow_call` and takes five
jobs through in order:

1. **lint** — `uv run ruff check` and `ruff format --check` on the
   connector directory. Skippable via `run-lint: false`.
2. **test** — `uv run pytest -ra` inside the connector directory.
   Skippable via `run-tests: false`. Uses `always() && …` so a
   skipped lint doesn't cascade a skip through the rest of the graph.
3. **build** — `uv build --wheel` writes into `<connector>/dist/`, and
   the wheel + `connector.yaml` are uploaded as artifacts.
4. **sign** — [`sigstore/gh-action-sigstore-python@v3`](https://github.com/sigstore/gh-action-sigstore-python)
   runs Sigstore's keyless flow using the runner's OIDC token
   (`permissions: id-token: write`) and produces a `.sigstore` bundle
   next to the wheel.
5. **publish** — downloads the artifacts and calls
   `tools/publish_connector.py` to POST them to the control plane's
   `POST /v1/packages` endpoint in **multipart** mode. The helper
   sends exactly the three parts the router accepts today: `manifest`
   (JSON), `wheel` (file), `signature` (file).

The `publish` job exposes a `breaking` output so downstream jobs can
gate on whether the control plane classified the upload as a breaking
change; the CLI itself exits non-zero on a breaking response unless
`--allow-breaking` is passed (surfaced as the `allow-breaking:`
workflow input).

### Inputs

| Input | Default | Notes |
| --- | --- | --- |
| `connector-path` | — (required) | Directory containing `pyproject.toml` + `connector.yaml`. |
| `control-plane-url` | — (required) | Base URL of the control plane API. |
| `python-version` | `3.12` | Must satisfy `requires-python`. |
| `uv-version` | `0.5.11` | Pinned; bump both here and in `setup-uv`. |
| `run-lint` | `true` | Set false for hotfix branches. |
| `run-tests` | `true` | |
| `allow-breaking` | `false` | Set true for intentional major bumps. |
| `principal` | derived from GitHub context | `X-CF-Principal` header value. |
| `sigstore-identity-token-audience` | Sigstore default | Custom OIDC audience for Sigstore. |

### Secrets

| Secret | Notes |
| --- | --- |
| `control-plane-token` | Bearer token accepted by the control plane. |

### Outputs

`wheel-name`, `package-name`, `package-version`, `breaking`.

## Local dry-run

The publish helper is runnable outside GitHub Actions:

```bash
uv run --with httpx --with pyyaml python tools/publish_connector.py \
    --api-url http://localhost:8000 \
    --wheel dist/acme_crm-1.0.0-py3-none-any.whl \
    --manifest connector.yaml \
    --signature dist/acme_crm-1.0.0-py3-none-any.whl.sigstore \
    --principal spiffe://dev/local
```

Exit codes:

- `0` — accepted (and not breaking, or `--allow-breaking` was passed).
- `1` — server rejected, or server accepted but flagged the upload as
  breaking and `--allow-breaking` was not given.
- `2` — bad CLI arguments (missing files, missing `--api-url`, etc.).

## Caller pattern (downstream repo)

```yaml
name: release
on:
  push:
    tags: ["v*"]
permissions:
  contents: read
  id-token: write   # required by Sigstore keyless
jobs:
  publish:
    uses: <org>/connector-framework/.github/workflows/publish-connector.yml@main
    with:
      connector-path: .
      control-plane-url: https://control-plane.example.com
    secrets:
      control-plane-token: ${{ secrets.CF_CONTROL_PLANE_TOKEN }}
```

`example-connector-release.yml` in this repo shows the in-monorepo
variant, which parses `refs/tags/connectors/<name>/vX.Y.Z` to locate
the source directory automatically.

## Why the pieces look the way they do

- **`workflow_call`, not a plain `workflow_dispatch` script.**
  Reusable workflows are how GitHub Actions composes CI across repos
  without giving them shared write access to a shared runner. The
  caller repo keeps its own `permissions: id-token: write` — necessary
  for Sigstore's keyless flow — and passes exactly one secret in.
- **Composite `setup-uv` action.** `astral-sh/setup-uv` is called from
  three different jobs; wrapping it in a composite means the pinned
  version, cache glob, and `uv python install` incantation live in one
  place. Bumping `uv` is a one-line change.
- **`tools/publish_connector.py` instead of `curl`.** The multipart
  contract has three parts, a header, and a "breaking" flag in the
  response that we need to check to decide the exit code. That is
  awkward in shell but trivial in ~250 lines of Python, and — because
  the helper is unit-tested against `httpx.MockTransport` — every
  change to the router's contract fails the tests before it fails a
  release.
- **Sigstore keyless, not a stored key.** OIDC-derived certificates
  give us provenance (`workflow` / `sha` / `ref` are all baked into
  the certificate) without a long-lived signing key to rotate.

## What's NOT here yet

Two Phase 2/Phase 3 items are called out explicitly so we don't
mistake them for done:

- **Conformance tests** — the roadmap's "run conformance tests" step
  is deferred until `tests/conformance/` exists (Phase 2, `cf-sdk`).
  The current pipeline runs the connector's own `pytest` suite in its
  place.
- **Private index push** — publishing to a PEP 503 index (devpi / S3)
  in addition to the control plane. The control plane already stores
  the wheel via `ArtifactStore`; the mirror step is a follow-up when
  we bring up the private index service.
