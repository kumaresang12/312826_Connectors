# Chaos experiments

Three declarative chaos-toolkit experiments live under
`chaos/experiments/`. They target the invariants Phase 5 requires
(checkpoint resume + DLQ correctness under worker kill, revoked
credentials, and elevated broker latency) and each ships with a
Python probe under `chaos/harness.py` that exercises the same
invariant against an **in-process** runtime worker + bus.

## Files

| Path | Purpose |
| --- | --- |
| `experiments/kill-worker-mid-run.json` | Kills a worker mid-flight and asserts every submitted request is accounted for (at-least-once). |
| `experiments/revoke-vault-lease.json`  | Swaps the secret resolver for one that raises and asserts one `terminal_error` (auth) result. |
| `experiments/delay-kafka-brokers.json` | Wraps the bus in a fixed-delay proxy and asserts in-order, complete delivery. |
| `actions/runtime.py` | Reusable actions and fake substitutes: `kill_worker_mid_run`, `revoke_vault_lease`, `wrap_with_bus_delay`. |
| `harness.py` | Local probes referenced from the experiment JSON files. Callable directly from `tests/`. |

## Running

With chaos-toolkit installed (optional `[chaos]` extra):

```
chaos run chaos/experiments/kill-worker-mid-run.json
chaos run chaos/experiments/revoke-vault-lease.json
chaos run chaos/experiments/delay-kafka-brokers.json
```

Without chaos-toolkit \u2014 the invariants still run through the harness:

```
uv run pytest tests/test_chaos_experiments.py -q
```

## Extending

* Cluster-native adapters (`KubernetesWorkerKiller`, `VaultLeaseRevoker`,
  `KafkaDelayInjector`) plug into the same shape as the in-process
  actions here and are wired by an environment overlay.
* Every new experiment must declare a `steady-state-hypothesis` with at
  least one probe. The probes are the source of truth for what
  "surviving" means.
