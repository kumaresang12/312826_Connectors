# cf-connector-monitoring-apm

**Monitoring / APM** connector — Wave 1 *observability* lane (alerts &
telemetry for triage/remediation). Vendor-agnostic: base URL and resource
paths are configurable so one plugin covers the client-specified APM
(Datadog / New Relic / Grafana / Alertmanager-style).

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_alerts` | BATCH (pagination) | GET `alerts_path`, flexible envelope + cursor. |
| `list_monitors` | BATCH (pagination) | GET `monitors_path`. |
| `query_metrics` | REQUEST_RESPONSE | GET `metrics_path?query=…&from=…&to=…`. |
| `acknowledge_alert` | REQUEST_RESPONSE | POST `alerts_path/{id}/acknowledge` (action lane). |

The paginator reads a page's records from the first present of
`data`/`items`/`results`/`alerts`/`monitors`/`events`, and the next cursor from
`next_cursor`/`next`/`cursor` (top-level or under `meta`).

## Auth

An **API key** presented via a configurable header (default
`Authorization: Bearer <key>`). A second `app_key` secret is optional
(Datadog-style dual-key APIs) and sent via `app_key_header` when present. Both
are Vault-backed.

## Config

| Field | Required | Description |
|---|---|---|
| `base_url` | yes | APM API base URL. |
| `alerts_path` / `monitors_path` / `metrics_path` | no | Resource paths (defaults `/alerts`, `/monitors`, `/query`). |
| `api_key_header` / `api_key_prefix` | no | How the key is presented (default `Authorization` / `Bearer `). |
| `app_key_header` | no | Header for the optional app key. |
| `page_size` | no | Items per page, `1..1000` (default 100). |
| `api_key` | yes (secret) | Primary API key (Vault ref). |
| `app_key` | no (secret) | Optional secondary key. |

## Tests

```bash
pytest connectors/monitoring-apm
```

Tests inject a fake `HTTPClient`, so they never touch a live APM.
