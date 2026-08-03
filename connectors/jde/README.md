# cf-connector-jde

**JD Edwards EnterpriseOne (AIS)** connector — Wave 2 *ERP* lane (R / W). Reads
query tables via the AIS Data Service; a bounded write submits a form via the
Form Service.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `query_table` | BATCH (pagination) | Data Service rowset, paged via sequence/offset over a flexible envelope. |
| `get_form` | REQUEST_RESPONSE | Form Service read. |
| `submit_form` | REQUEST_RESPONSE | Form Service write (action lane). |

## Auth

The **AIS token-request flow**: the connector POSTs `username` + Vault-held
`password` (+ `device_name`) to `token_path`; the returned token is then carried
**in the JSON body** of every Data/Form Service call (`"token": …`), which is
how AIS authenticates requests.

## Config

| Field | Required | Description |
|---|---|---|
| `base_url` | yes | AIS server base URL. |
| `username` | yes | AIS/EnterpriseOne technical user. |
| `device_name` | no | Device name on tokenrequest. |
| `token_path` / `dataservice_path` / `formservice_path` | no | AIS paths. |
| `page_size` | no | Rows per Data Service page, `1..1000` (default 100). |
| `password` | yes (secret) | Vault ref for the AIS password. |

## Inputs

```jsonc
// query_table
{"table": "F0101", "columns": ["AN8", "ALPH"], "query": {"...": "..."}, "max_events": 500}
// get_form / submit_form
{"form_name": "P01012_W01012B", "fsr": {"formActions": [ ... ]}}
```

## Tests

```bash
pytest connectors/jde
```

Tests inject a fake `HTTPClient`, so they never touch an AIS server.
