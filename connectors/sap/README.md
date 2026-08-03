# cf-connector-sap

SAP **ECC / S/4HANA** connector over **OData** — the ERP row of the integration
landscape (Read → Action). Reads query OData entity sets; a bounded write
creates a single entity.

## Capabilities

| Capability        | Mode              | Notes |
| ----------------- | ----------------- | ----- |
| `query_entities`  | BATCH             | Pages an entity set via `$top`/`$skip` and follows server-driven paging (`__next` for OData v2, `@odata.nextLink` for v4). |
| `get_entity`      | REQUEST_RESPONSE  | Fetches a single entity by key: `EntitySet('key')`. |
| `create_entity`   | REQUEST_RESPONSE  | The action lane. Creates one entity, guarded by SAP's `X-CSRF-Token` handshake. |

## Auth

**HTTP Basic** with a SAP technical / communication user. The `username` lives
in config; the `password` is a Vault-held secret (`vault://…`) resolved at run
time via the injected `SecretResolver`. The optional `sap_client` (mandant) is
sent as the `sap-client` query parameter.

Modifying requests (`create_entity`) first perform SAP's **X-CSRF-Token**
handshake: a `Fetch` `GET` against the service document returns a token in the
`X-CSRF-Token` response header, which is replayed on the `POST`.

## Config

| Field          | Type    | Required | Description |
| -------------- | ------- | -------- | ----------- |
| `base_url`     | string  | yes      | Gateway base URL, e.g. `https://sap.example.com`. Must be `https://`. |
| `service_path` | string  | yes      | OData service path, e.g. `/sap/opu/odata/sap/API_BUSINESS_PARTNER`. |
| `username`     | string  | yes      | SAP technical/communication user. |
| `sap_client`   | string  | no       | Optional sap-client (mandant). |
| `page_size`    | integer | no       | Rows per page via `$top` (1..5000, default 100). |
| `password`     | secret  | yes      | SAP user password (Vault KV). |

## Inputs

- `query_entities`: `entity_set` (required), `select`, `filter`, `page_size`,
  `max_events`.
- `get_entity`: `entity_set` (required), `key` (required).
- `create_entity`: `entity_set` (required), `body` (required, non-empty object).

## Tests

```bash
uv run pytest connectors/sap/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no SAP Gateway is contacted.
