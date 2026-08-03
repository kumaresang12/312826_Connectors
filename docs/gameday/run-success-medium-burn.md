---
alert: RunSuccessBudgetBurnMedium
slo: run_success
runbook: docs/runbooks/run-success-medium-burn.md
---

# Run success — medium burn

## Preconditions
- Runtime worker in steady state at >= 30 rpm for the last six hours.
- Fast-burn alert clear.

## Injection
Inject a **sustained 1% terminal-error rate** using a fake plugin
that flips an error dial. In the harness:

```
python -m chaos.harness inject_run_failures \
  --rate 0.01 --duration 1800
```

Sustain for 30 minutes so both the 6h and 30m windows accumulate.

## Expected alert(s)
- `RunSuccessBudgetBurnMedium` fires 15–20 minutes into the injection.
- `RunSuccessBudgetBurnFast` must not fire (rate is well below 1.44%).

## Expected runbook step
From `docs/runbooks/run-success-medium-burn.md`:

> Correlate the failure reason mix over 6h against connector-version
> pins — a bad version usually shows as a sudden shift in one
> `capability` label.

Confirm the responder queries `cf_runs_total{result!="ok"}` by
`(capability, connector_version)` and identifies the synthetic
connector as the outlier.

## Recovery
Stop the harness (`SIGINT`). Verify:
- The alert resolves within 20 minutes.
- `sli:run_success:error_ratio_6h` starts trending down within one
  scrape.
