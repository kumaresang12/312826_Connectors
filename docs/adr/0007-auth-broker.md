# ADR-0007: Auth broker & credential engines

- **Status:** Accepted
- **Date:** 2025-02-04
- **Deciders:** Platform architecture, Security, Runtime plane

## Context

Phase 2 shipped a `VaultSecretResolver` that read plaintext values
from Vault KV v2. That's enough for legacy connectors that need a
static API key, but the connector framework requirements enumerate
four distinct auth engines a target system may need:

1. `oauth2_client_credentials` -- dynamic OAuth2 access tokens minted
   from a stored client_id / client_secret pair.
2. `aws_iam_sts` -- temporary STS credentials issued via Vault's AWS
   engine, tied to the worker's SPIFFE identity.
3. `vault_dynamic` -- Vault-issued dynamic database or PKI
   credentials with short TTLs and revocable leases.
4. `api_key` -- last-resort static KV read.

Beyond shape, the requirements doc names an **anti-token-passthrough
invariant**: no inbound Keycloak (or other IdP) token that reached
the northbound API may ever be forwarded to a downstream target. Every
downstream credential is *broker-minted per run*.

Two forces meet here:

- The plumbing above must be pluggable. Local dev, unit tests, and
  chaos experiments all need a fake broker; production wants Vault.
- The connector-side API must not change. Phase 2 promises connectors
  a `ctx.secrets.resolve(SecretRef) -> str` and that promise is baked
  into every existing connector and template.

## Decision

Introduce an `AuthBroker` **protocol** in `libs/cf-auth` with exactly
four operations:

```python
class AuthBroker(Protocol):
    async def mint(self, request: MintRequest) -> BrokeredCredential: ...
    async def renew(self, cred: BrokeredCredential) -> BrokeredCredential: ...
    async def revoke(self, cred: BrokeredCredential) -> None: ...
    async def supported_profiles(self) -> set[AuthProfile]: ...
```

Two implementations ship:

- `VaultAuthBroker` -- production, backed by hvac (Vault) + httpx
  (OAuth token endpoint). Supports all four profiles.
- `InMemoryAuthBroker` -- deterministic, in-process; the default for
  local dev, unit tests, and the chaos harness.

Between the broker and connectors, a `BrokerBackedSecretResolver`
adapter presents the Phase 2 `SecretResolver` interface so no
connector needs to change to benefit from the new engines. It also
exposes `resolve_credential(ref) -> BrokeredCredential` for
connectors that need lease ids or structured values (STS, PKI,
dynamic DB DSN).

Manifests gain an `auth_profile` discriminator on `ConfigField`:

```yaml
config_schema:
  fields:
    - name: token
      type: secret
      auth_profile: oauth2_client_credentials
```

Refs without an `auth_profile` (i.e. everything written before this
ADR) fall back to `api_key`, which is byte-for-byte compatible with
Phase 2 behaviour.

The runtime executor gains a fail-closed anti-passthrough guard that
inspects every `RunRequest` for `Authorization: Bearer ...`-shaped
values in `config_values` or non-`vault://` entries in `secret_refs`
and refuses to run when it finds them. The refusal is recorded as
`cf_vault_mint_failures_total{profile="passthrough", reason="token_passthrough"}`
so a single alert covers both broker failures and passthrough
attempts.

## Consequences

Positive:

- Connectors are decoupled from credential lifecycle. Rotation,
  revocation, and TTL enforcement move to the broker.
- Chaos: `chaos/tests/test_lease_revocation_recovers.py` asserts that
  a mid-run revocation is *recovered*, not merely detected. This is
  the exit criterion Phase 10 named.
- Telemetry: `cf_vault_lease_count`, `cf_vault_lease_ttl_seconds`,
  and `cf_vault_mint_failures_total` give operators visibility into
  lease flow without connectors emitting anything themselves.
- Publish-time safety: an unknown `auth_profile` in a manifest is
  rejected by the wheel-inspection endpoint, not at first run.

Negative / mitigated:

- The broker becomes a runtime SPOF. Mitigation: per-run caching in
  the resolver so we don't hit the broker on every plugin call, and
  a documented degraded-mode runbook (`vault-lease-storm.md`) that
  falls back to `InMemoryAuthBroker` for api-key connectors.
- `hvac` and `httpx` are now runtime dependencies of the auth broker.
  Both are optional (`cf-auth[vault]`, `cf-auth[oauth]`) so `import
  cf_auth` remains wire-free.

## Alternatives considered

- **Keep `VaultSecretResolver` and let connectors handle OAuth
  themselves.** Rejected: 3+ connectors would independently reimplement
  the client-credentials grant, and every one would risk a
  passthrough leak.
- **Route OAuth through the northbound Keycloak.** Rejected: violates
  the anti-passthrough invariant (Keycloak's token would need to be
  exchanged for a downstream token, tying downstream lifetime to
  caller lifetime).
- **Bake the four engines directly into the runtime worker.**
  Rejected: `cf-auth` also serves scheduler, chaos harness, and (in
  Phase 11) approvals; keeping the protocol in a shared lib avoids
  duplicating the four engines.

## References

- Phase 10 in `docs/planning/phased_implementation.md`.
- `libs/cf-auth/src/cf_auth/broker.py` -- protocol + shared types.
- `libs/cf-auth/src/cf_auth/vault_broker.py` -- Vault implementation.
- `libs/cf-auth/src/cf_auth/inmemory_broker.py` -- in-memory
  implementation.
- `libs/cf-auth/src/cf_auth/resolver.py` -- `BrokerBackedSecretResolver`.
- `services/runtime-worker/src/runtime_worker/executor.py` --
  anti-token-passthrough guard.
- Runbooks: `docs/runbooks/secret-lease-revoked.md`,
  `docs/runbooks/vault-lease-storm.md`.
