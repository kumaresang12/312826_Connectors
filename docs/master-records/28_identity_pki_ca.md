# Identity — PKI / CA

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/pki-acme/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Identity |
| Connector package | `pki-acme` **v0.1.0** |
| Plan phase | W2 |
| Sourcing | Build |
| **Overall status** | 🟠 **Scaffold** — R + issue/renew Actions over a generic CA REST API; not the ACME protocol; deploy not human-gated in code |

## Plan says
- **HOW**: **P1** ACME order flow for renewals; deploy human-gated; root/CA key ops excluded.
- **Auth**: ACME account / CA API (Vault).
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_certificates` | BATCH | R |
| `get_certificate` | REQUEST_RESPONSE | R |
| `request_certificate` | REQUEST_RESPONSE | Action (issue) |
| `renew_certificate` | REQUEST_RESPONSE | Action (renew) |

- **Auth implemented**: configurable API key/token header (Vault KV). Targets a **generic CA management REST** (EJBCA/step-ca/Venafi/ACME-proxy), **not raw ACME**. ✅ for management API.
- **Ingestion**: none. **Tests**: 1 file.

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ |
| Action (issue/renew) | ✓ | ✅ (no revoke / key ops — matches exclusion) |

## Gaps / deviations
1. **Name says ACME, impl is a management-API shim** — no ACME order/challenge flow.
2. **Deploy not human-gated** in code; no `classification`.

## Upgrade path (to production)
1. If ACME is required, add the **ACME order/challenge** flow; otherwise pin the chosen CA vendor's API.
2. Human-gate certificate **deploy** via approvals; set `classification`; keep root/CA key ops excluded.
3. ACME account / CA API creds into Vault (per §W2).
