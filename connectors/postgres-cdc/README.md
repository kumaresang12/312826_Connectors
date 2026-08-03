# postgres-cdc

Reference Postgres logical-replication CDC connector. Implements the canonical
9-method `ConnectorPlugin` contract plus the `SupportsCDC` trait, and
advertises one capability:

- `stream_changes` — a streaming/batch CDC capability that walks a logical
  replication slot, emits `ChangeEvent`s for INSERT/UPDATE/DELETE, and
  checkpoints its progress by LSN (the source position).

This connector is intentionally co-designed with the `db-cdc` cookiecutter
template under `templates/db-cdc/`. Anything you can do here you can do in a
scaffolded connector — the template is derived from this reference.

## Design

- **All I/O flows through an injectable `ReplicationClient` Protocol.** The
  connector never opens a real replication connection except in the
  `_PsycopgReplicationClient` fallback, which is only used when the runtime
  hasn't wired an alternative and the `[postgres]` extra is installed.
  Unit tests inject a `FakeReplicationClient` and never touch a live database.
- **Checkpoints are LSN strings.** The `token` field of the persisted
  `Checkpoint` is the last confirmed LSN; on retry the connector resumes the
  replication stream from that LSN, giving at-least-once delivery.
- **Events are Debezium-lite.** Each yielded record is the output of
  `ChangeEvent.to_record()` — `{stream, op, primary_key, source_position,
  occurred_at, before, after}`. The `source_position` field carries the LSN so
  downstream consumers can order changes without asking the connector.

## Wire contract

Config schema:

| field           | type   | required | note                                                  |
|-----------------|--------|----------|-------------------------------------------------------|
| `host`          | string | yes      | e.g. `db.internal`                                    |
| `port`          | int    | no       | Defaults to `5432`.                                   |
| `database`      | string | yes      | Logical database name.                                |
| `user`          | string | yes      | Must have `REPLICATION` role.                         |
| `slot_name`     | string | yes      | Existing logical replication slot (pgoutput).         |
| `publication`   | string | yes      | Existing publication scoping the streams.             |
| `streams`       | list   | no       | Whitelist of `schema.table`; empty = all in pub.      |

Secrets:

| ref name    | note                              |
|-------------|-----------------------------------|
| `password`  | Password for the replication user.|

`stream_changes` input:

```json
{ "start_lsn": "0/16B3728", "max_events": 1000 }
```

Both fields are optional. When `start_lsn` is omitted the connector resumes
from the persisted checkpoint (or the slot's server-side confirmed_flush_lsn
if there is no checkpoint yet). `max_events` is a defensive upper bound on a
single execute() invocation so long-running streams stay bounded per plan.

## Poison-record handling

The connector treats a change event with a primary key value equal to the
literal string `__cf_poison__` as `TerminalError` — the runtime routes those
to `cf.dlq.postgres-cdc`. This mirrors the salesforce-orders reference and
lets the same e2e replay harness exercise this connector.
