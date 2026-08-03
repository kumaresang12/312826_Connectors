# Capability metadata

Every capability a connector declares carries **four governance
fields** that the platform's control plane consults on every publish,
every invocation, and every graduation decision. Setting them
correctly is the difference between a wheel that publishes and one
that is rejected with `409 wave_outrunning_scorecard` or
`409 action_gate_invalid`.

## The four fields

### `classification`

Register tool classification, from the connector build requirements.
Determines the default gate the policy plane applies.

| Value    | Meaning                          | Default gate                            |
|----------|----------------------------------|-----------------------------------------|
| `READ`   | Reads state; produces no side-effects. | `AUTO` after an OpenFGA entitlement check. |
| `WRITE`  | Mutates target state.            | `POLICY` (OPA) or `HUMAN`.              |
| `ACTION` | Destructive or privileged.       | `HUMAN` or `JIT`. **`AUTO` is refused.** |
| `EVENT`  | Inbound edge (webhook / topic).  | No gate; dedup + HMAC verify at the edge. |

### `blast_radius`

Worst-case damage a bad invocation could cause. Feeds gate selection
and ring-rollout caps.

| Value      | Meaning                                                             |
|------------|---------------------------------------------------------------------|
| `NONE`     | No externally-visible effect (dry-run capabilities, health probes). |
| `LOW`      | Bounded within a single tenant's own data.                          |
| `MEDIUM`   | Bounded within a single tenant but touches shared resources.        |
| `HIGH`     | Can affect other tenants or the source cluster (a poorly scoped CDC slot). |
| `CRITICAL` | Global impact (org-wide config, credential surface, billing).       |

### `gate`

Approval mechanism required at invocation time.

| Value    | Meaning                                                    |
|----------|------------------------------------------------------------|
| `AUTO`   | OpenFGA entitlement check only.                            |
| `POLICY` | An OPA rule set must accept the call.                      |
| `HUMAN`  | A Teams Adaptive Card approval must be recorded.           |
| `JIT`    | Fresh approval **plus** a short-TTL credential from Vault. |

The Pydantic model rejects `classification=ACTION` paired with
`gate=AUTO` at load time — a bad wheel never survives `spec()`.

### `wave_target`

Rollout wave this capability is targeting. The eval harness
graduates capabilities up the ladder as their scorecards clear each
threshold.

| Value        | Rollout scope                                                  |
|--------------|---------------------------------------------------------------|
| `FOUNDATION` | Contract compliance only; not enrolled in tenant traffic.     |
| `W1`         | Reads + inbound events, gate `AUTO`. Enrolled per tenant.     |
| `W2`         | Policy-gated writes; dry-run mandatory.                       |
| `W3`         | JIT-elevated destructive actions.                             |

## The wheel gate

Wheel upload calls `assert_manifest_matches_graduations` before the
signed wheel is written to the artifact store. Two invariants:

1. `classification=ACTION` implies `gate ∈ {HUMAN, JIT}`. Enforced
   both at model load (Pydantic validator) and at publish (defence in
   depth).
2. Every capability's `wave_target` must be `<=` the latest
   **approved** graduation scorecard's wave. Publishing at `W3`
   without a `W3`-approved scorecard returns `409` with
   `reason=wave_outrunning_scorecard`.

The audit log records every rejection (`wheel.rejected`) with the
wheel digest, capability, declared wave, and latest approved wave —
so the wheel-gate false-positive alert
(`WheelGateScorecardMissingElevated`) has a query surface to
investigate.

## Where the fields are read

- **`libs/cf-core/src/cf_core/capability.py`** — model definition.
- **`services/control-plane-api/src/control_plane_api/wheel.py`** —
  `assert_manifest_matches_graduations` and `assert_wave_coherent`.
- **`libs/cf-policy/src/cf_policy/evaluators.py`** —
  `BlastRadiusEvaluator` consulted by the Rego wave policy.
- **`services/runtime-worker/`** — the gate is re-checked at
  invocation time from the resolved plan.

## Where to declare them

In the generated skeleton the fields default to the lowest-privilege
values (`classification=None`, `blast_radius=NONE`, `gate=AUTO`,
`wave_target=None`). Real connectors set them explicitly in their
`spec()` `Capability(...)` calls. See any of the reference
connectors (`connectors/salesforce-orders/`, `connectors/postgres-cdc/`)
for a full example.
