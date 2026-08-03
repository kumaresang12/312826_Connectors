# salesforce-orders

Reference declarative REST connector for Salesforce Orders. Implements the
canonical 9-method `ConnectorPlugin` contract and advertises two capabilities:

- `list_orders` — paginated fetch (`SupportsPagination`) of Orders updated
  since a caller-supplied cursor. Follows the standard Salesforce
  `nextRecordsUrl` pagination for `/services/data/vXX.X/query`.
- `get_order` — request/response fetch of a single Order by id.

Both capabilities are structured against the declarative REST pattern from
ADR-0004: config declares the base URL and version, secrets declare a bearer
token, and every HTTP call goes through an injectable `HTTPClient` so tests
never touch the network.

Poison-record handling: this connector treats records whose payload starts
with a literal `"__poison__": true` marker as `TerminalError` — the runtime
routes those to `cf.dlq.salesforce-orders`. The e2e test in
`tests/e2e/test_phase55_salesforce_dlq_replay.py` uses that marker to
drive a poison record through the full runtime -> DLQ -> `dlq-replay`
loop.

## Wire contract

Config schema:

| field         | type   | required | note                                |
|---------------|--------|----------|-------------------------------------|
| `base_url`    | string | yes      | e.g. `https://acme.my.salesforce.com` |
| `api_version` | string | no       | Defaults to `v60.0`.                 |

Secrets:

| ref name  | note                       |
|-----------|----------------------------|
| `token`   | OAuth bearer access token. |

`list_orders` input:

```json
{ "since": "2025-01-01T00:00:00Z", "limit": 200 }
```

`get_order` input:

```json
{ "order_id": "0018V00002ABCDeQAM" }
```
