# Connector Framework

Enterprise connector framework — Python-only, four-plane architecture.

This site is the developer surface for building, testing, and publishing
connectors. Start with [Connector authoring](connector-authoring.md) if
you want to build a new integration; skim the [CLI reference](cli-reference.md)
if you already have one and want to know how to test or publish it.

## Where things live

- **`connectors/`** — one directory per connector package. See the
  reference connectors under `connectors/salesforce-orders/` and
  `connectors/postgres-cdc/`.
- **`libs/cf-sdk/`** — the SDK every connector imports from.
- **`libs/cf-core/`** — cross-plane Pydantic contract models.
- **`services/`** — control plane, runtime worker, northbound facades.
- **`tools/cf/`** — the `cf` developer CLI and its cookiecutter templates.

## Design ADRs

The high-level shape of the platform (why nine methods on
`ConnectorPlugin`, why AT-LEAST-ONCE by default, why a manifest-first
package format) lives in `docs/adr/`. Skim those before proposing
changes to the runtime contract.
