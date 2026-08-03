# `cf` CLI reference

The `cf` CLI is a stdlib-only Python program (no `typer`, no other
runtime deps) so it installs cleanly anywhere the workspace already
runs.

## `cf new`

Scaffold a new connector from a template.

```
cf new TARGET --template <name> [--var NAME=VALUE ...] [--force]
cf new TARGET --from-openapi spec.json [--var ...]
cf new --list-templates
```

- `--template` picks one of the installed templates (see
  [Template catalogue](template-catalogue.md)).
- `--var` overrides a template variable. Repeat for each variable.
- `--from-openapi` seeds the `rest-pull` template's variables from an
  OpenAPI 3 document's `info` and `servers` blocks. Explicit `--var`
  entries always win over the spec-derived values.
- `--force` overwrites `TARGET` if it already exists.

## `cf validate`

Load a connector's plugin class from its registered entry point and
call `spec()`. Fails loudly if the wheel installs but the plugin can't
be constructed.

```
cf validate [--entry-point NAME]
```

If exactly one plugin is installed, `--entry-point` may be omitted.

## `cf test`

Thin wrapper over `pytest`, scoped to a connector's `tests/`
directory.

```
cf test [--package-dir PATH] [-- pytest-args ...]
```

Everything after `--` is forwarded to `pytest` verbatim.

## `cf publish`

Delegates to `tools/publish_connector.py`, which uploads a signed wheel
to the control plane's `POST /v1/packages` endpoint. See
`.github/workflows/publish-connector.yml` for the CI-side wiring.

```
cf publish -- <args forwarded to tools/publish_connector.py>
```

## `cf run --local`

Runs a scaffolded connector against the local dev harness under
`deploy/local/docker-compose.yaml`. The `--dry-run` flag prints the
resolved plan and target endpoints without launching containers —
useful for CI smoke tests where Docker isn't available.

```
cf run --local --connector NAME [--capability NAME] [--dry-run]
```
