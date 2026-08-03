# Secret lease revoked

## Summary
Phase 10 changed the story: an out-of-band Vault lease revocation is
no longer terminal on its own. `BrokerBackedSecretResolver` in
`cf-auth` transparently handles it:

1. Cached credential expires (or is about to).
2. Resolver calls `AuthBroker.renew()`.
3. Vault returns `invalid lease` → broker raises `LeaseRevokedError`.
4. Resolver falls through to a fresh `AuthBroker.mint()` and the
   run continues.

This runbook now covers the failure modes where recovery does NOT
succeed (mint also fails, or the broker itself is unavailable).

## Symptoms
- `cf_vault_mint_failures_total{reason="lease_revoked"}` climbing
  faster than `cf_vault_lease_count` recovers.
- `terminal_error` runs whose message mentions `broker mint failed`
  or `credential_mint_failed`.
- Correlated Vault audit-log entries showing revoke + subsequent
  denied read on the same path.

## First check
- Grafana panel "Vault lease TTL by profile" — look for a profile
  whose p50 dropped below its floor before the failures started.
- `kubectl logs -l app=runtime-worker` for entries containing
  `credential_mint_failed`; the log line names the auth profile.

## Diagnosis
1. Check Vault audit log for the revocation event that started the
   incident. Note the role and whether the revoke was manual,
   policy-driven (renewal window exceeded), or from a chained event.
2. Verify the broker CAN still mint against that role by running
   `vault read <mount>/creds/<role>` as the worker's SPIFFE identity.
   If that fails, the underlying Vault engine is the problem, not the
   broker.
3. If the broker itself is down (`cf_vault_mint_failures_total`
   dominated by `reason="broker_unavailable"`), see
   `vault-lease-storm.md` for the fleet-wide response.

## Mitigation
- **Broken role**: fix the underlying policy or role config, then
  DLQ-replay the affected runs (`cf dlq replay --tenant ... --window 30m`).
- **Runaway revocation script**: pause the caller and re-issue leases
  (`vault lease renew` on the surviving leases).
- **Legitimate credential rotation**: no action — the broker will mint
  fresh credentials on the next run. Failures during the rotation
  window are expected; verify they stop when rotation completes.

## Rollback
Not applicable. Phase 10 is purely additive; if the broker is at fault
you can revert to `InMemoryAuthBroker` for a specific worker by
unsetting `CF_WORKER_VAULT_BROKER_URL`, but that will only run for
local/dev workflows.

## References
- Chaos experiment: `chaos/experiments/revoke-vault-lease.json`.
- Recovery test: `chaos/tests/test_lease_revocation_recovers.py`.
- Companion runbook: `docs/runbooks/vault-lease-storm.md`.
- ADR-0007: auth-broker credential engines.