# DLP & residency

The **transform engine** the runtime worker uses to hand records to a
capability's `execute()` iterator is where DLP (data-loss prevention)
and residency policies are enforced. Both were added in Phase 12
(P-16) and both operate on the manifest field `policies.pii` plus the
resolved tenant's `residency` label.

## What DLP does

Every record flowing through the runtime worker is passed through the
transform engine before it is emitted to the connector's output
stream. The engine consults the capability's manifest for its
`policies.pii` block, which declares:

- `redact` — a list of JSON-path expressions whose values should be
  hashed or nulled before the record leaves the runtime.
- `deny` — a list of paths whose presence should cause the record to
  be dropped with a `dlp_denied` counter increment (rather than
  redacted).
- `classify` — free-form tags surfaced in the audit record for
  downstream compliance reporting.

The engine is deterministic: given the same input record and manifest,
it always produces the same output record + audit stub.

## What residency does

Every tenant carries a `residency` label (`us`, `eu`, `apac`, `dc-only`,
…). Every capability's manifest can declare a `residency_allowed`
set. At plan time the runtime worker calls the policy plane's
`residency.rego` package with the pair; a mismatch results in
`terminal_error(reason=residency_denied)` before any records are
fetched.

## The audit surface

Every DLP action writes to the audit log:

- `dlp.redacted` — a field was hashed or nulled.
- `dlp.denied` — a record was dropped.
- `residency.rejected` — a plan was refused at scheduling.

None of these are per-record log lines (that would be a data leak by
itself). They are aggregated counts published on the `AuditRecord`
tied to the run, with a sample of *field paths* (not values).

## Where the code lives

- `libs/cf-transform/` — the deterministic transform engine.
- `services/runtime-worker/src/runtime_worker/transform/` — the
  runtime's wiring of that engine into the execute loop.
- `libs/cf-policy/rego/residency.rego` — the residency check.

## What the wheel gate checks

Publishing a wheel that declares a capability whose `residency_allowed`
is empty is a soft-warning at publish time; publishing a wheel that
declares `residency_allowed` *inconsistent* with the tenant policy
bundle is a hard error at plan time (not publish time — the tenant
policy can change independently of the wheel).

## How to test locally

The `chaos/experiments/` directory does not currently include a DLP
scenario (Phase 12 shipped its own unit suite). To exercise DLP on a
local runtime, use the fixtures under `libs/cf-transform/tests/` —
they cover the redact / deny / classify surfaces end-to-end without
requiring a running control plane.

## Related docs

- [Capability metadata](capability-metadata.md) — the fields the DLP
  engine reads from a capability's manifest.
- [JIT approval](jit-approval.md) — the sibling access-control plane;
  DLP is content-plane, JIT is control-plane.
