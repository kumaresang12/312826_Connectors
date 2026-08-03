# Prometheus / Alertmanager for the connector framework

This directory holds the SLI recording rules, multi-window multi-burn-rate
alerting rules, and Alertmanager routing skeleton that Phase 5.1 ships
against the SLOs declared in `docs/planning/phased_implementation.md`.

## Files

| File | Purpose |
| --- | --- |
| `recording_rules.yml` | Materialises the four platform SLIs at the windows the alerts consume. |
| `alerting_rules.yml` | Multi-window multi-burn-rate alerts, one group per SLO. |
| `alertmanager.yml` | Routing skeleton: `severity="page"` -> pager, `severity="ticket"` -> ticket queue, with inhibition so a fast-burn alert silences the slow-burn variants for the same SLO. |

## SLOs

| SLO id | Target | SLI metric |
| --- | --- | --- |
| `control_plane_api_availability` | 99.9 % non-5xx (30d window) | `cf_http_requests_total{service="control-plane-api"}` |
| `control_plane_api_latency` | p99 < 300 ms | `cf_http_request_duration_seconds{service="control-plane-api"}` |
| `runtime_dispatch_overhead` | p99 < 50 ms | `cf_dispatch_overhead_seconds` |
| `run_success_rate` | >= 99.5 % (external failures excluded) | `cf_run_outcomes_total{outcome!="external"}` |

The `external` bucket of `cf_run_outcomes_total` corresponds to
`RetryableError` (rate limits, transient target-system failures) and is
deliberately excluded from the denominator so upstream/target outages do
not burn our error budget.

## Burn-rate methodology

Each of the ratio-based SLOs is guarded by three alerts, all AND-ed
against a short window to require the burn to be *currently* happening
before we page or ticket. Thresholds are derived from the SLO target,
not hardcoded:

| Severity | Burn rate | Long / short window | Budget consumed in long window |
| --- | --- | --- | --- |
| page | 14.4 | 1h / 5m | 2 % |
| page | 6 | 6h / 30m | 5 % |
| ticket | 1 | 3d / 6h | 10 % |

For a 99.9 % SLO (error budget = 0.1 %) the ratio thresholds are
`0.001 * burn` = 0.0144, 0.006, 0.001. For a 99.5 % SLO (error budget =
0.5 %) they are 0.072, 0.03, 0.005. `tests/test_prometheus_rules.py`
re-derives those numbers from the SLO targets and fails if any rule
diverges.

## How the SLIs are emitted

All four SLIs are backed by metrics exported through `libs/cf-telemetry`
so services get them for free from importing the shared package. In
particular:

- `cf_http_requests_total` and `cf_http_request_duration_seconds` are
  emitted by the `TelemetryMiddleware` mounted on every FastAPI service.
- `cf_dispatch_overhead_seconds` is observed inside the runtime worker
  when the scheduler populates `RunRequest.dispatched_at` (added in
  Phase 5.1).
- `cf_run_outcomes_total` is incremented on every terminal state of
  `Executor.run_once`, with the label `outcome` set to
  `ok` | `error` | `external`.

## Local sanity check

You can lint the YAML files with the pure-python test suite (no external
`promtool` binary required):

```
uv run pytest tests/test_prometheus_rules.py -q
```

If you have `promtool` available it will accept both files as-is:

```
promtool check rules deploy/prometheus/recording_rules.yml
promtool check rules deploy/prometheus/alerting_rules.yml
promtool check config deploy/prometheus/alertmanager.yml
```
