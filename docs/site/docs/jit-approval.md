# JIT approval

**Just-in-time (JIT) approval** is the gate the platform applies to
destructive, privileged, or high-blast-radius capabilities. A JIT
call succeeds only when *both* an approval has been recorded *and* a
short-TTL credential has been minted by Vault at invocation time.

A capability opts in by declaring `gate=JIT` in its `spec()`.

## The flow

```
caller -> northbound API
    |
    v
1. OpenFGA entitlement check     -- fail: 403
2. OPA policy check              -- fail: 403 (rego decision)
3. Approval lookup               -- fail: 428 (approval required)
4. Vault credential mint         -- fail: 502 (broker unhealthy)
5. Runtime worker executes with the freshly minted cred.
```

Steps 3 and 4 are what distinguishes JIT from `HUMAN`: `HUMAN` only
requires the approval record; JIT also requires the fresh credential.

## The approvals plane

`services/approvals/` (Phase 11) exposes:

| Method | Path                            | Purpose                                                  |
|--------|---------------------------------|----------------------------------------------------------|
| `POST` | `/v1/approvals/request`         | Create a request; posts an Adaptive Card to Teams.       |
| `POST` | `/v1/approvals/{id}/approve`    | Record an approver's decision.                           |
| `POST` | `/v1/approvals/{id}/deny`       | Record a denial.                                         |
| `GET`  | `/v1/approvals/{id}`            | Fetch one request (state, approvers, expiry).            |

Each approval carries an **idempotency key** derived from the
requesting invocation's identity, so a duplicated Adaptive Card
click is deduped at the plane, not at the browser.

## The Vault broker

`libs/cf-vault-broker/` and `services/vault-auth-broker/` (Phase 10)
mint short-TTL credentials against a request-scoped Vault role. The
TTL is per-capability and defaults to 5 minutes; the runtime worker
receives the credential in-memory and never persists it. On
credential revoke (`secret-lease-revoked.md` runbook), any inflight
JIT call fails with `terminal_error(reason=auth)` — the retry
machinery knows not to retry auth failures.

## SLOs and observability

JIT calls have no dedicated SLO alert — they are counted as part of
the run-success SLO. The signal you *do* watch is
`vault-lease-storm.md` (a burst of lease requests indicates either a
runaway retry loop or an actual incident).

## Where the gate is enforced

The gate is checked in three places, with the earliest failure
returned to the caller:

- **Pydantic model validator** (`libs/cf-core/capability.py`) — a
  wheel declaring `classification=ACTION` with `gate=AUTO` cannot even
  be loaded. Refused before it hits the wheel gate.
- **Wheel gate** (`services/control-plane-api/wheel.py`) — refuses
  such a wheel at publish time.
- **Runtime dispatcher** — re-checks at invocation time from the
  resolved plan; a capability whose gate was tampered with in the
  database still fails.

## Related docs

- [Capability metadata](capability-metadata.md) — the four governance
  fields.
- [Wave graduation](wave-graduation.md) — how a JIT-gated capability
  reaches `W3`.
- [DLP & residency](dlp-residency.md) — the sibling policy plane.
