# cf-auth

OAuth 2.1 token verification + auth-broker protocols for the connector
framework.

**Landed in:** Phase 8 (token verification), Phase 10 (broker engines).

## What it provides

- `TokenVerifier` — protocol every token verifier implements.
- `VerifiedPrincipal` — the result of a successful verification: tenant,
  subject, scopes, audience, raw claims.
- `AllowAllVerifier` — dev-only verifier that trusts a header-supplied
  tenant. Never enable in production.
- `KeycloakOIDCVerifier` — production verifier: JWKS-backed signature
  verification against a Keycloak realm, audience & issuer pinning,
  RFC 8707 resource indicator check, per-tenant realm mapping.
- Auth-broker protocols (`AuthBroker`, `AuthProfile`) — populated in
  Phase 10.

## Non-goals

- Token issuance. Verifiers only *consume* tokens issued elsewhere
  (Keycloak, IdP-of-record). Broker credentials for downstream calls
  land in Phase 10.
- No inbound token ever reaches a downstream connector. See
  `docs/architecture/mcp-tool-plane.md` for the anti-token-passthrough invariant.
