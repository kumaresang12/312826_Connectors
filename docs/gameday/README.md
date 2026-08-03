# Game-day exercises

Every SLO alert declared in `deploy/prometheus/alerting_rules.yml` has a
matching game-day script in this directory. Each script is a
self-contained recipe for **provoking** the alert in a controlled
environment and **verifying** that the corresponding runbook
(`docs/runbooks/…`) actually resolves it.

This directory is the executable form of §6 clause 5 of the v1.0
Definition of Done:

> On-call runbooks exist for every SLO alert, and a game-day exercise
> has been run against them.

`tests/test_gameday_coverage.py` fails CI if any alert lacks a script
here or any script points at an alert that no longer exists — so this
directory cannot silently drift from `alerting_rules.yml`.

## Anatomy of a script

Each `*.md` script starts with a YAML front-matter block that names
the alert(s) it exercises:

```
---
alert: ControlPlaneAvailabilityBudgetBurnFast
slo: control_plane_api_availability
runbook: docs/runbooks/control-plane-availability-fast-burn.md
---
```

followed by five prose sections:

1. **Preconditions** — deployment shape, feature flags, seed data.
2. **Injection** — the exact command or chaos-toolkit experiment to
   run. Where a chaos-toolkit file exists under `chaos/experiments/`,
   the script references it rather than duplicating the JSON.
3. **Expected alert(s)** — the alert name(s) that must fire, and the
   time window each is expected to take.
4. **Expected runbook step** — a single quoted step from the paired
   runbook that the responder is confirming actually resolves the
   fault.
5. **Recovery** — how to undo the injection cleanly and verify the
   alert clears.

## Drill log

The exercise cadence is one full pass per quarter (all thirteen
scripts) plus one ad-hoc pass any time an alert threshold changes.
Record dates below in ISO order.

| Date       | Operator | Scripts covered | Notes |
|------------|----------|-----------------|-------|
| 2025-01-20 | platform-oncall | all (Phase 16 initial pass) | Baseline drill run when the game-day directory landed. |

## Index

The thirteen scripts, grouped by SLO family:

- **Control-plane API availability** —
  `control-plane-availability-fast-burn.md`,
  `control-plane-availability-medium-burn.md`,
  `control-plane-availability-slow-burn.md`.
- **Control-plane API latency** —
  `control-plane-latency.md`.
- **Runtime dispatch overhead** —
  `runtime-dispatch-overhead.md`.
- **Run success (per-plan)** —
  `run-success-fast-burn.md`,
  `run-success-medium-burn.md`,
  `run-success-slow-burn.md`.
- **Graduation apply availability** —
  `graduation-apply-availability-fast-burn.md`,
  `graduation-apply-availability-medium-burn.md`,
  `graduation-apply-availability-slow-burn.md`.
- **Wheel gate governance** —
  `wheel-gate-scorecard-missing.md`.
