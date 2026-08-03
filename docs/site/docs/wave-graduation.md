# Wave graduation

**Wave graduation** is how a capability moves from "contract-compliant"
to "carrying tenant traffic". It sits between the wheel gate (which
decides *if* a wheel can publish) and the runtime (which decides *how*
a tenant runs against it). The Phase 14 design gates every advance
with an eval-harness scorecard.

## The ladder

Four waves; each is stricter than the last.

| Wave         | What is allowed                                                     |
|--------------|---------------------------------------------------------------------|
| `FOUNDATION` | Contract shape passes conformance. No tenant traffic.               |
| `W1`         | Reads and inbound-event capabilities served under `gate=AUTO`.      |
| `W2`         | Policy-gated writes; dry-run must be supported.                     |
| `W3`         | JIT-elevated destructive actions with short-TTL Vault credentials.  |

A capability's `wave_target` is what it *wants* to reach; its current
wave (in the graduation store) is what it has *earned*. The wheel gate
checks the delta on every publish.

## The state machine

Each `(package, capability, version)` tuple has a graduation record
that walks through:

```
PROPOSED --apply--> APPROVED --> ENROLLED
   |
   \--reject--> REJECTED
```

- **PROPOSED**: an operator has submitted a graduation request. The
  eval-harness scorecard for the request is attached; `blast_radius_review`
  is expected.
- **APPROVED**: the OPA `wave.rego` policy accepted the transition and
  the scorecard clears the threshold for the target wave. The wheel
  gate now allows a matching publish.
- **ENROLLED**: at least one tenant's `tenant.wave` policy has picked
  up the capability at the new wave and is dispatching traffic to it.
- **REJECTED**: the transition was refused — usually because the
  scorecard did not clear, or because the OPA policy denied it.

## The REST surface

The Phase 14 control-plane router lives under `/v1/graduation`:

| Method | Path                                        | Purpose                                       |
|--------|---------------------------------------------|-----------------------------------------------|
| `POST` | `/v1/graduation/propose`                    | File a new proposal with a scorecard.         |
| `POST` | `/v1/graduation/{id}/apply`                 | Move `PROPOSED -> APPROVED`.                  |
| `POST` | `/v1/graduation/{id}/reject`                | Move `PROPOSED -> REJECTED`.                  |
| `GET`  | `/v1/graduation/{pkg}/{cap}/latest`         | Latest APPROVED record for a capability.      |
| `GET`  | `/v1/graduation/{id}`                       | Fetch one record.                             |

Every write emits an `AuditRecord` with `action ∈
{graduation.proposed, graduation.applied, graduation.rejected}` and
carries the scorecard hash, reviewer, and ring.

## The eval harness

`services/eval-harness/` runs a cassette-driven test suite against a
connector version and emits a `WaveScorecard` — a deterministic
document with per-check pass/fail results and an overall score. The
harness computes:

- **Coverage** — every mandated conformance check ran.
- **Success rate** — must exceed the wave's threshold.
- **Determinism** — two consecutive runs against the same cassettes
  produce identical scorecards (modulo timestamps).

`libs/cf-eval/` provides the scorecard model + the threshold ladder.

## Durability (Phase 15)

Every graduation record is persisted to Postgres
(`graduation_records` table) when `CF_CONTROL_DATABASE_URL` is set.
`GET /v1/graduation/{pkg}/{cap}/latest` is O(log n) over an index on
`(package, capability, state, target_wave, decided_at)`. The wheel
gate consults the same table so its rejection decision survives a
control-plane restart — Phase 15 exit criteria.

## SLOs

Three graduation SLOs are declared in
`deploy/prometheus/alerting_rules.yml`:

- `GraduationApplyAvailabilityBudgetBurn{Fast,Medium,Slow}` — 99.9%
  non-5xx on the two write endpoints.

Each has a paired runbook under `docs/runbooks/graduation-apply-*.md`
and a game-day script under `docs/gameday/graduation-apply-*.md`.
