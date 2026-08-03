# Runbook — Graduation Apply Availability (Slow Burn)

## Summary

Graduation apply/reject write path is burning **10 %** of the 30-day
error budget in **three days** (1 × burn rate). Ticket, not page:
work this in business hours, but it is a real budget drain and the
root cause needs a fix.

## Symptoms

- Ticket opened by `GraduationApplyAvailabilityBudgetBurnSlow`.
- `sli:graduation_apply_availability:error_ratio_3d` > 0.001 on both
  the 3 d and 6 h windows.
- No corresponding fast/medium burn alerts (else those would take
  priority).

## First check

1. Group 5xx by `pod` on the graduation apply/reject routes for the
   last 24 h. A single flapping pod points at hardware / node issues
   and can usually be drained.
2. Look for correlated bursts of `graduation.proposed` audit rows —
   if there's a "propose spam" pattern from one principal, the
   subsequent apply attempts may be racing and hitting `409` on an
   already-terminal record. 409 is caller error and does not count
   toward this SLI, but if `apply` is being called under load with a
   stale id list, the code path may also be triggering rare 5xx.

## Mitigation

- **Flapping pod** — cordon the node, drain the pod.
- **Chronic slow-query drift** — recheck the covering index
  (`ix_graduation_records_lookup`) still exists in the database's
  actual index metadata (Alembic drift is real). Regenerate if needed.
- **Legitimate low-level breakage** — if 5xx are coming from a single
  code path (e.g. audit fan-out to the event bus), open a bug on
  the owning team and reference this ticket. Do not silence the
  alert; the SLO is intentionally sensitive at this window.

## References

- Fast/medium burn runbooks —
  `docs/runbooks/graduation-apply-availability-fast-burn.md`,
  `docs/runbooks/graduation-apply-availability-medium-burn.md`.
- Alerting rule — `deploy/prometheus/alerting_rules.yml`
  (`cf_slo_alerts_graduation_apply_availability`).
