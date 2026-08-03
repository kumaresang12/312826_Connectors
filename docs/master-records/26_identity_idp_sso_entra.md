# Identity — IdP / SSO (Entra-class)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `libs/cf-auth`, `deploy/local/keycloak/`, `connectors/entra-id`.

| Field | Value |
|---|---|
| Domain | Identity |
| Implementation | Keycloak OIDC (platform auth) + `entra-id` **v0.1.0** (directory reads) |
| Plan phase | Foundation |
| Sourcing | Vendor-official |
| **Overall status** | 🟢 **Built (reference)** — OIDC federation + directory reads work; local default is dev/header mode |

## Plan says
- **HOW**: OIDC/SAML federation into Keycloak (config, not code) + minimal **P1** read tools (user/group/manager) for approver resolution; provisioning guardrail-blocked.
- **Auth**: OIDC/SAML app; read-only directory scope.
- **Direction**: **R**.

## What's built (code audit)
- **Keycloak OIDC**: `KeycloakOIDCVerifier` (JWKS cache, issuer/audience pinning, `cf_tenant` claim → tenant) in `libs/cf-auth`; wired into `control-plane-api` and `northbound-mcp` (`auth_mode: dev|keycloak`). Local realm import (`realm-cf.json`) with tenant mapper. ✅
- **Auth modes**: `dev` (permissive, tenant from `X-CF-Tenant`) is the base-compose default; `keycloak` (bearer JWT required, tenant authoritative from claim) via the Keycloak compose overlay; PATs (`cfp_*`) work in both.
- **`entra-id` connector**: `list_users`, `list_groups`, `list_group_members`, `get_user` (R) via Entra OAuth2 client-credentials (`client_secret` Vault). Read-only; no provisioning. ✅

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| OIDC/SAML federation | ✓ | ✅ Keycloak (OIDC; SAML via Keycloak config) |
| R directory reads | ✓ | ✅ `entra-id` |
| Provisioning | blocked | ✅ (absent by design) |

## Gaps / deviations
1. **Local default is dev/header mode** — production requires running in `keycloak` mode (overlay + env). Documented in `../integration/keycloak.md`.
2. SAML federation is a Keycloak config exercise (not exercised in the local realm).

## Upgrade path (to production)
1. Run all edge services in **`keycloak` auth mode**; register the client IdP via OIDC/SAML into Keycloak (config only).
2. Map the client's directory to the `cf_tenant` claim; scope `entra-id` app to read-only.
3. See `../integration/keycloak.md` for the full external-Keycloak switch.
