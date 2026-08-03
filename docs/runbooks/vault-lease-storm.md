# Vault lease storm

## Summary
The auth broker is minting or renewing far more credentials than a
healthy steady state, or is failing to mint at all. Either way,
runtime capacity is at risk: every run needs at least one broker
call, so the broker is a runtime SPOF once it degrades.

Phase 10 mitigates this with a per-worker circuit breaker (planned
Phase 11 hardening) and per-run caching, but the operator playbook
below covers the observable failure modes today.

## Symptoms
Any one of:

- `cf_vault_lease_count` climbing without a matching increase in
  running work (broker minting but not revoking on teardown).
- `cf_vault_mint_failures_total` rate > 1/s per worker, dominated by
  `reason="broker_unavailable"` or `reason="credential_mint_failed"`.
- p99 `cf_dispatch_overhead_seconds` spiking above 50 ms because
  mints are now on the critical path.
- Correlated Vault server metrics: `vault.core.handle_request.count`
  climbing, `vault.token.creation` saturating a namespace's rate limit.

## First check
- Grafana **"Auth broker health"** dashboard. Confirm which failure
  mode dominates (`reason` label) and which auth profile is affected
  (`profile` label).
- `kubectl -n <ns> get pods -l app=vault` \u2014 confirm the Vault
  cluster is healthy. If a leader step-down is in flight, the storm
  is expected and short (seconds); wait it out.
- Check whether one connector / tenant is disproportionately
  represented in the failure counter. A single misconfigured
  `auth_profile` (e.g. pointing at a nonexistent role) can look like
  a storm.

## Diagnosis
1. **Broker unavailable**
   - Test connectivity from a worker pod:
     `kubectl exec <worker-pod> -- curl -sS $CF_WORKER_VAULT_BROKER_URL/v1/sys/health`.
   - If unreachable, escalate to the Vault on-call; treat as a Vault
     outage, not a connector-framework issue.

2. **Credential mint failed**
   - Read the log line's full message; it names the profile and role.
   - Reproduce the mint manually with the worker's Vault token:
     `vault read <mount>/creds/<role>`. A `permission denied` here
     means the policy attached to the worker identity was rotated
     out and the broker's own credentials no longer authorise the
     mint.

3. **Lease count climbing without work**
   - `cf_vault_lease_count` should track `cf_run_outcomes_total` in
     the steady state. If leases outnumber active runs, teardown
     revoke is not firing.
   - Check worker logs for `revoke failed during resolver teardown`.
   - Confirm `AuthBroker.revoke` is reaching Vault (network, ACLs).

## Mitigation
- **Quench the flood**: scale down the runtime worker replicas to 1
  while diagnosing. The token-bucket scheduler will queue new runs
  instead of amplifying the failure.
  ```bash
  kubectl scale deploy/runtime-worker --replicas=1
  ```
- **Failing role**: quarantine the affected connector by moving its
  package to `deprecated` lifecycle (`cf lifecycle transition
  <name>@<version> deprecated`); ongoing runs finish, new ones are
  rejected at admission until the operator repairs the Vault role.
- **Broker down**: unset `CF_WORKER_VAULT_BROKER_URL` on a spare
  worker replica so it falls back to `InMemoryAuthBroker`; that
  worker can only serve api-key connectors, but keeps some traffic
  flowing while Vault recovers.

## Rollback
Phase 10 wiring is opt-in via `CF_WORKER_VAULT_BROKER_URL`. Rolling
back means:

1. Unset the URL environment on every worker.
2. Roll the deployment.
3. The worker falls back to the in-memory broker; api-key connectors
   keep working, others fail with `profile_not_supported` (which is
   at least a clear error surface).

## References
- Broker code: `libs/cf-auth/src/cf_auth/vault_broker.py`.
- Resolver + hooks: `libs/cf-auth/src/cf_auth/resolver.py`,
  `services/runtime-worker/src/runtime_worker/broker.py`.
- Metrics: `libs/cf-telemetry/src/cf_telemetry/metrics.py`
  (`VAULT_LEASE_COUNT`, `VAULT_LEASE_TTL`, `VAULT_MINT_FAILURES`).
- Companion runbook: `docs/runbooks/secret-lease-revoked.md`.
- ADR-0007: auth-broker credential engines.
