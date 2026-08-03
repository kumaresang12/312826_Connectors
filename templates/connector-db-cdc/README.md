# Starter repo — Database CDC connector family

This directory is the public entry point for building a v1.0 CDC
connector on the connector framework.

One template covers the family:

| Template  | Mode   | Trait         | Pick when                                            |
|-----------|--------|---------------|------------------------------------------------------|
| `db-cdc`  | STREAM | `SupportsCDC` | The target speaks logical replication / a change feed. |

The template is shipped with the `cf` CLI. This directory does not
duplicate it; it references it and runs a conformance smoke test
against the generated plugin so a regression is caught in CI.

## Quick start

```
cf new --template db-cdc path/to/my-cdc \
    --var connector_slug=acme-inventory-cdc \
    --var vendor=acme
cd path/to/my-cdc
cf validate
cf test
```

Both `cf validate` and `cf test` exit 0 on the freshly-generated
skeleton; the checkpoint model uses LSN-shaped tokens by default so
the runtime's checkpoint-resumability conformance test passes with no
edits.

## Where the reference implementation lives

`connectors/postgres-cdc/` — a production-shape `db-cdc` connector
against Postgres logical replication. It is co-designed with this
template, so anything the template generates has a matching pattern
there.

## Governance requirements

CDC connectors are almost always `classification=READ` (streams that
mirror source state) but frequently have `blast_radius=HIGH` (a poorly
scoped replication slot can affect the whole source cluster).
`wave_target` starts at `FOUNDATION`; the eval harness graduates the
connector along the ladder as its scorecard clears each threshold.
