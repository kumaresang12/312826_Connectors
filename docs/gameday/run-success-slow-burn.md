---
alert: RunSuccessBudgetBurnSlow
slo: run_success
runbook: docs/runbooks/run-success-slow-burn.md
---

# Run success — slow burn

## Preconditions
- Runtime worker in steady state for at least three days.
- Fast-burn and medium-burn alerts clear.

## Injection
Inject a **0.15% terminal-error rate** for 60 minutes:

```
python -m chaos.harness inject_run_failures \
  --rate 0.0015 --duration 3600
```

## Expected alert(s)
- `RunSuccessBudgetBurnSlow` fires between 60 and 90 minutes in.
- Neither the fast-burn nor medium-burn alert fires.

## Expected runbook step
From `docs/runbooks/run-success-slow-burn.md`:

> Open a ticket — do not page. Attach a 24h breakdown of failure
> reasons and the top three offending capabilities.

Confirm the responder opens a ticket rather than escalating.

## Recovery
Stop the harness. Verify:
- The alert resolves within 90 minutes.
- The 30-day budget-consumed indicator on Grafana stays flat.
