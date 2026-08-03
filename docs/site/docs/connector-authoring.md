# Connector authoring

This page walks through the day-to-day loop for building a new
connector against the framework's runtime contract.

## The runtime contract

Every connector is a class that subclasses
[`cf_sdk.ConnectorPlugin`](https://example.com/api/cf_sdk#ConnectorPlugin)
and implements nine async methods:

| Method       | Purpose                                                    |
|--------------|------------------------------------------------------------|
| `spec`       | Return the static manifest (name, version, capabilities).  |
| `validate`   | Reject bad config without touching the target system.      |
| `discover`   | Probe the target for its catalogue (tables, endpoints, …). |
| `plan`       | Turn a capability call into a serialisable `ExecutionPlan`. |
| `execute`    | Do the work. `AsyncIterator` of records or record batches. |
| `checkpoint` | Return the current in-memory progress marker.              |
| `health`     | Fast liveness probe (defaults to `validate`-only).         |
| `upgrade`    | Declarative migration plan between package versions.       |
| `teardown`   | Idempotent release of remote resources.                    |

Optional trait mixins add capabilities the runtime and conformance
suite can `isinstance`-check: `SupportsPagination`, `SupportsCDC`,
`SupportsBatching`, `SupportsStreaming`, `SupportsChunking`.

## Development loop

1. **Scaffold**. `cf new --template rest-pull path/to/my-connector`
   materialises a template that implements every abstract method and
   has a passing smoke test.
2. **Wire the target**. Replace the stub `execute` with real HTTP /
   DB / stream I/O. Reference connectors under `connectors/` show
   this in action.
3. **Golden-test it.** Import `cf_sdk.CassettePlayer` in tests and
   drive the connector against a JSON cassette on disk. See
   `connectors/salesforce-orders/tests/test_cassette_golden.py` for a
   working example.
4. **Run `cf test`**. This is a thin wrapper over `pytest` scoped to
   your connector's `tests/` directory.
5. **Run `cf validate`**. Instantiates the plugin class from its
   registered entry point and calls `spec()` — cheap sanity check
   that the wheel installs correctly.
6. **Publish**. `cf publish` delegates to the CI-side
   `tools/publish_connector.py`, which posts a multipart upload to
   the control plane.

## Error taxonomy

Raise `cf_sdk.errors` types from `execute` — the runtime routes them
based on which subclass:

- `RetryableError` (and `TransientTargetError`, `RateLimitedError`) —
  the runtime retries with jittered backoff.
- `TerminalError` (and `ConfigError`, `AuthError`, `NotFoundError`,
  `SchemaError`) — the runtime DLQs the record without retrying.

Unknown exception types are conservatively treated as terminal.
