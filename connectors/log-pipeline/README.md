# cf-connector-log-pipeline

Vendor-agnostic **log / event pipeline** connector over a log-store query API
(Splunk · Elastic/OpenSearch · Grafana Loki · Datadog Logs · Sumo Logic style)
— the "Log / event pipeline" row of the integration landscape (Read/Event,
Wave 2, observability lane).

This is the **poll-based read surface**. A true unbounded `STREAM`-mode variant
(live tail) can graduate later on top of the same config.

## Capabilities

| Capability     | Mode  | Notes |
| -------------- | ----- | ----- |
| `search_logs`  | BATCH | Runs a bounded, time-windowed log/event query and pages results (cursor pagination). |
| `list_sources` | BATCH | Enumerates available log sources / indexes / streams. |

### Safety guardrail

The connector is **read-only** — there is no capability that writes, deletes, or
mutates the log store. It only queries.

## Auth

An **API key / token** presented via a configurable header (default
`Authorization: Bearer <key>`). The key is a Vault-held secret (`vault://…`)
resolved at run time via the injected `SecretResolver`.

## Config

| Field            | Type    | Required | Description |
| ---------------- | ------- | -------- | ----------- |
| `base_url`       | string  | yes      | Log-store query API base URL. Must be `https://`. |
| `search_path`    | string  | no       | Search path (default `/search`). |
| `sources_path`   | string  | no       | Sources listing path (default `/sources`). |
| `api_key_header` | string  | no       | Header for the key (default `Authorization`). |
| `api_key_prefix` | string  | no       | Value prefix (default `Bearer `). |
| `page_size`      | integer | no       | Events per page (1..5000, default 200). |
| `api_key`        | secret  | yes      | Log-store API key / token (Vault KV). |

## Inputs

- `search_logs`: `query` (required), `source`, `from_time`, `to_time`, `page_size`, `max_events`.
- `list_sources`: `page_size`, `max_events`.

## Tests

```bash
uv run pytest connectors/log-pipeline/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no log backend is contacted.
