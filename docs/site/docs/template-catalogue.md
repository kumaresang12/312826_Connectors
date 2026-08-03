# Template catalogue

The `cf` CLI ships with five cookiecutter-style templates. Each one
generates a package whose plugin class subclasses `ConnectorPlugin`
with every abstract method implemented, so the runtime worker's
`PluginLoader` accepts the wheel at boot without any further work.

| Template       | Mode              | Trait                | Use it when                                              |
|----------------|-------------------|----------------------|----------------------------------------------------------|
| `rest-pull`    | BATCH             | `SupportsPagination` | The target is a paginated JSON REST API.                 |
| `rest-webhook` | WEBHOOK           | —                    | The runtime should host an inbound webhook edge.         |
| `db-cdc`       | STREAM            | `SupportsCDC`        | The target speaks logical replication / a change feed.   |
| `sftp-batch`   | BATCH             | `SupportsChunking`   | The target is an SFTP drop with periodic files.          |
| `kafka-stream` | STREAM            | `SupportsStreaming`  | The target is a Kafka topic (or Kafka-protocol source).  |

## Variables

Every template declares its variables in `template.json`. All variables
have defaults, so `cf new TARGET --template <name>` works with no
`--var` flags — the resulting package will just have placeholder names
you'll want to rename before publishing.

Common variables:

- `connector_slug` — kebab-case name, e.g. `acme-crm`.
- `connector_display_name` — human-facing name.
- `connector_version` — semver of the initial release.
- `package_module` — Python module name (snake_case).
- `package_class` — PascalCase plugin class name (must end in `Connector`).
- `vendor` — string bundled into `spec().vendor`.

Template-specific variables (like `base_url` on `rest-pull`) are
documented in each template's own `README.md`.

## The reference implementations

- `connectors/salesforce-orders/` — `rest-pull` scaled up to a real
  paginated Salesforce REST integration, including the cassette-driven
  golden test.
- `connectors/postgres-cdc/` — `db-cdc` scaled up to a real logical
  replication CDC connector with LSN checkpoints.

When in doubt, copy from those. They implement the same 9-method
contract you're implementing.
