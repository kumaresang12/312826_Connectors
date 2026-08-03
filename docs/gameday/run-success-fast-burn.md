---
alert: RunSuccessBudgetBurnFast
slo: run_success
runbook: docs/runbooks/run-success-fast-burn.md
---

# Run success — fast burn

## Preconditions
- Runtime worker in steady state executing plans on a synthetic
  connector at >= 30 rpm. Baseline success rate >= 99.5% for the
  previous hour.
- The `chaos/experiments/revoke-vault-lease.json` and
  `kill-worker-mid-run.json` experiments are available.

## Injection
Provoke a burst of run failures by revoking the Vault lease the
synthetic connector uses. This turns every subsequent `execute`
call into a `terminal_error` (auth) result:

```
chaos run chaos/experiments/revoke-vault-lease.json
```

Alternatively, cause transient failures by killing workers
mid-flight:

```
chaos run chaos/experiments/kill-worker-mid-run.json
```

Sustain the injection for 10 minutes — the fast-burn window is 1h /
5m so a 10-minute burst is enough to trip the alert without touching
the medium-burn one.

## Expected alert(s)
- `RunSuccessBudgetBurnFast` fires within 2–5 minutes of the burst.
- `RunSuccessBudgetBurnMedium` must not fire during the exercise.

## Expected runbook step
From `docs/runbooks/run-success-fast-burn.md`:

> Break down `cf_runs_total{result!="ok"}` by `reason`. If `auth`
> dominates, the fault is in the secrets broker; if `retry_exhausted`
> dominates, the fault is downstream of the connector.

Confirm the responder correctly narrows to the injected fault
(`auth` for lease-revoke, `restart` for worker-kill).

## Recovery
The experiment restores the lease / stops the kill loop on exit.

Verify:
- `sli:run_success:error_ratio_5m` drops below 0.0144 within one
  scrape after recovery.
- The alert resolves within 5 minutes.
