# Chaos drill

## Summary
Scheduled walk-through of the three chaos experiments in
`chaos/experiments/`. Run at least monthly against a staging cluster;
run in CI on every PR that touches `runtime-worker` or `scheduler`.

## Symptoms
Not applicable — this is a scheduled operation.

## First check
`ls chaos/experiments/*.json` and confirm the three experiments still
parse: each declares a `steady-state-hypothesis` with at least one
probe.

## Procedure
1. Local: `uv run pytest tests/test_chaos_experiments.py -q`.
2. Staging: `chaos run chaos/experiments/kill-worker-mid-run.json`
   and the two siblings.
3. Record the run journal; file a ticket for any probe that fails.

## Diagnosis
- If `probe_bus_integrity` fails, the at-least-once contract is
  broken; block deploy.
- If `probe_terminal_error_on_revoked_lease` fails, the secret
  resolver path is not surfacing `AuthError`; block deploy.
- If `probe_delayed_bus_completes` fails, back-pressure handling has
  regressed; block deploy.

## Mitigation
Roll back the change that broke the invariant.

## Rollback
`git revert` the offending commit.

## References
- `chaos/README.md` for the full experiment inventory.
