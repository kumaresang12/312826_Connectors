# Runbooks

Every alert declared in `deploy/prometheus/alerting_rules.yml` and every
recurring on-call scenario for the connector framework has an entry
here. Runbooks are terse: they exist to hand a responder a decision
tree, not to teach the system.

## Alert-linked runbooks

The eight files below are referenced by an alert's `annotations.runbook`.
`tests/test_runbooks.py` fails if either side drifts:

- `control-plane-availability-fast-burn.md`
- `control-plane-availability-medium-burn.md`
- `control-plane-availability-slow-burn.md`
- `control-plane-latency.md`
- `run-success-fast-burn.md`
- `run-success-medium-burn.md`
- `run-success-slow-burn.md`
- `runtime-dispatch-overhead.md`

## Operational runbooks

Seven additional entries cover recurring scenarios that don't page
through Alertmanager but hit the on-call rotation anyway:

- `kafka-consumer-lag-spike.md`
- `quota-exhausted.md`
- `package-lifecycle-transition.md`
- `secret-lease-revoked.md`
- `dlq-drain.md`
- `chaos-drill.md`
- `version-retired.md`
- `jetstream-migration.md` (Phase 7 — Kafka-to-JetStream cutover)

Total: 16 runbooks. 15 from Phase 5's "top 15 alerts" deliverable
plus `jetstream-migration.md` added in Phase 7.

## Template

Every runbook uses the same headings so a responder can scan them
without hunting:

1. **Summary** \u2014 one sentence: what alert fires and why.
2. **Symptoms** \u2014 what a user sees.
3. **First check** \u2014 the one command to run first.
4. **Diagnosis** \u2014 how to localise the fault.
5. **Mitigation** \u2014 the minimum action to stop the burn.
6. **Rollback** \u2014 how to revert if mitigation goes wrong.
7. **References** \u2014 alerts, SLOs, ADRs.