# Runbook — Graduation Apply Availability (Fast Burn)

## Summary

`POST /v1/graduation/{id}/apply` and `.../reject` are the two endpoints
that decide a capability's wave-graduation fate. This alert fires when
they burn **2 %** of the 30-day error budget in **one hour** (14.4 ×
burn rate), which is our 99.9 % SLO for the graduation write path.

If unresolved, the release pipeline for connectors targeting W1–W3
will start failing: the pre-computed verdict on `POST /propose` still
succeeds, but operators cannot promote the record to APPROVED /
REJECTED, so `latest_approved()` stops advancing and the wheel gate
starts rejecting new publishes with a stale-scorecard message.

## Symptoms

- Pager fires `GraduationApplyAvailabilityBudgetBurnFast`.
- `sli:graduation_apply_availability:error_ratio_1h` > 0.0144 on both
  the 1 h and 5 m windows.
- Grafana "Graduation" dashboard shows a spike in 5xx on the two
  `/apply` and `/reject` routes.
- `graduation.applied` / `graduation.rejected` audit rows stop appearing
  even though `graduation.proposed` rows continue.

## First check

1. Is the control-plane API healthy overall? Look at
   `sli:control_plane_api_availability:error_ratio_5m` — if that's
   also burning, work the platform outage runbook
   (`control-plane-availability-fast-burn.md`) first; this alert is
   a symptom.
2. Is the graduation store reachable? Both endpoints call
   `GraduationStore.apply_decision()` which on Postgres deployments
   opens a session via `session_scope`. Check
   `cf_http_requests_total{service="control-plane-api",route=~"/v1/graduation/.*/(apply|reject)",status=~"5.."}`
   by pod — a single hot pod points at a stuck DB pool; broad failure
   points at Postgres.
3. Is the audit log writer OK? The apply/reject path also calls
   `audit.write_audit()`. If Postgres is degraded, both writes fail
   together; look at `audit_log` insert latency in the DB dashboard.

## Mitigation

- **Postgres pool exhaustion** — restart the control-plane pods to
  release stale connections; if the DB shows connection saturation,
  scale the connection pool (or the DB tier).
- **DB failover in progress** — page the DB on-call. The Phase 15
  graduation store is stateless client-side, so once the DB recovers
  the endpoints will self-heal without a control-plane restart.
- **Runaway 409s from an operator retry storm** — 409 is caller
  error and does not count in the SLI; if the graph shows 5xx and
  not 4xx, this is not the cause.

If the underlying cause is Postgres and it will take more than 30 min
to fix, temporarily fall back to in-memory graduation state by
unsetting `CF_CONTROL_DATABASE_URL` for the graduation store only —
this loses durability but keeps promotions moving. Note in the incident
ticket that any records written during the outage will need to be
re-approved once Postgres is back.

## References

- Roadmap Phase 15 — `docs/planning/phased_implementation.md` (section
  "Durable state & SRE hardening").
- Graduation state machine — `services/control-plane-api/src/control_plane_api/graduation.py`.
- SQLAlchemy graduation store — `services/control-plane-api/src/control_plane_api/db/graduation.py`.
- SLO recording rule — `deploy/prometheus/recording_rules.yml`
  (`cf_slo_graduation_apply_availability`).
