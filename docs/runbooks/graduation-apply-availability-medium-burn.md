# Runbook — Graduation Apply Availability (Medium Burn)

## Summary

Graduation apply/reject write path is burning **5 %** of the 30-day
error budget in **six hours** (6 × burn rate). Lower urgency than the
fast-burn variant but still a page: something is sustainedly broken,
just not on fire.

## Symptoms

- Pager fires `GraduationApplyAvailabilityBudgetBurnMedium`.
- `sli:graduation_apply_availability:error_ratio_6h` > 0.006 on both
  the 6 h and 30 m windows.
- Same audit-row drop-off pattern as the fast-burn runbook, only
  slower to accumulate.

## First check

1. Confirm the fast-burn runbook did not already fire (if it did, work
   that one — this alert is a slower echo of the same fault).
2. Look at 30 m and 6 h error-ratio graphs on the Graduation dashboard
   side-by-side. A step-function at some earlier deploy time points
   at a code regression; a slow ramp points at capacity.
3. Correlate with the SLO error budget for `control_plane_api_availability`
   — if the whole API is drifting up on 5xx, the graduation surface
   is just one of many callers hitting the same underlying issue.

## Mitigation

- **Deploy-shaped regression** — check `git log` for anything touching
  `routers/graduation.py`, `graduation.py`, or `db/graduation.py`
  since the ratio started climbing. Roll back if the correlation is
  clear.
- **DB slow queries** — `EXPLAIN` the `latest_approved` query in
  `db/graduation.py` if apply/reject latency is above `p99 300 ms`;
  the covering index `ix_graduation_records_lookup` should keep it
  in the low-milliseconds range. Missing index (Alembic migration
  never ran on this cluster) is a common cause; run
  `alembic upgrade head` and re-check.

## References

- Fast-burn runbook (start here if both alerts fire) —
  `docs/runbooks/graduation-apply-availability-fast-burn.md`.
- Alembic migration —
  `services/control-plane-api/alembic/versions/20250715_0003_phase15_graduation_state.py`.
- Alerting rule — `deploy/prometheus/alerting_rules.yml`
  (`cf_slo_alerts_graduation_apply_availability`).
