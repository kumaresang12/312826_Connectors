# cf-policy

Deny-by-default policy engine used by the control-plane API when no
external OPA endpoint is configured.

## Scope

- Small, safe **Rego subset** (see `parser.py`) — enough to encode
  connector governance rules (tenant/vendor allowlists, egress hosts,
  capability toggles) without embedding a full Rego runtime.
- **Bundle store** (`BundleStore`) with tenant-scoped and global
  bundles; resolution order is tenant then global.
- **Deny-by-default**: if no matching bundle or no `allow` rule fires,
  the decision is `Decision(allow=False)`.

## Non-goals

- Full Rego. Anything outside the parseable grammar is rejected at
  bundle-compile time with a clear `PolicyCompileError`.
- Signed bundles / distribution. That layer lives above this engine.
