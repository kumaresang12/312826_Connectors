---
alert: WheelGateScorecardMissingElevated
slo: wheel_gate_governance
runbook: docs/runbooks/wheel-gate-scorecard-missing.md
---

# Wheel gate — scorecard-missing rejection rate

## Preconditions
- Control plane reachable at `$CF_CONTROL_PLANE_URL` with the
  wheel-gate check active (Phase 14+).
- A signed wheel that declares a capability at a wave *higher* than
  any approved graduation scorecard for it — call this the
  "outrunning wheel". A helper script under
  `tools/gameday/build_outrunning_wheel.py` produces one from the
  synthetic connector fixture used by the Phase 14 e2e test.

## Injection
Attempt to publish the outrunning wheel repeatedly for 10 minutes,
at ~1 rpm, using a service account that has `packages.publish`:

```
for i in $(seq 60); do
  cf publish --url "$CF_CONTROL_PLANE_URL" \
    tools/gameday/outrunning.whl || true
  sleep 10
done
```

Each attempt should return `409 wave_outrunning_scorecard` and
increment `cf_wheel_gate_rejections_total{reason="scorecard_missing"}`.

## Expected alert(s)
- `WheelGateScorecardMissingElevated` fires within its `for` window
  (6h in production; for a game-day exercise, temporarily lower it
  to 10 minutes on a scratch Prometheus by editing
  `alerting_rules.yml` — do *not* commit the change).
- No availability alert fires. The wheel gate is doing its job
  correctly; the alert is a governance signal, not a failure signal.

## Expected runbook step
From `docs/runbooks/wheel-gate-scorecard-missing.md`:

> This is not a runtime fault — the wheel gate is correctly
> rejecting a publish that would advance a capability's wave beyond
> its scorecard. Contact the publishing team and confirm they have
> a scorecard queued in the eval harness.

Confirm the responder does **not** treat this as a page and instead
reaches out to the wheel's declared owner (in the audit record).

## Recovery
Stop the publish loop. Verify:
- `cf_wheel_gate_rejections_total{reason="scorecard_missing"}` stops
  incrementing.
- The alert resolves after its `for` window closes.
- No side effects: `GET /v1/packages/<name>/versions` does not show
  the outrunning wheel (it was correctly rejected on every attempt).
