# ERP — JD Edwards EnterpriseOne (AIS)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/jde/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | ERP |
| Connector package | `jde` **v0.1.0** |
| Plan phase | W2 |
| Sourcing | Build |
| **Overall status** | 🟢 **Built (reference)** — AIS token flow + R + W built; DB-level CDC (buy) not in scope of this connector |

## Plan says
- **HOW**: **P1** AIS REST — orchestrations first (named, versioned ops), data service for allowlisted reads; DB-level CDC (buy) for analytics.
- **Auth**: AIS technical user (Vault).
- **Direction**: **R / W**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `query_table` | BATCH (Data Service paginated rowset) | R |
| `get_form` | REQUEST_RESPONSE | R (Form Service read) |
| `submit_form` | REQUEST_RESPONSE | W (Form Service write) |

- **Auth implemented**: AIS **tokenrequest** flow — POST `username`+Vault `password` to `token_path`, token embedded in subsequent Data/Form Service calls. ✅ Matches "AIS technical user".
- **Ingestion**: none. **Tests**: 1 file (~27 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ `query_table`, `get_form` |
| W | ✓ | ✅ `submit_form` |
| CDC (buy) | ✓ (analytics) | ❌ out of connector scope |

## Gaps / deviations
1. **Orchestrations** — plan prioritizes named/versioned AIS orchestrations; current impl exposes generic Data/Form Service. No orchestration allowlist/versioning yet.
2. **No SoD/approval gating** on `submit_form`; no `classification`.
3. DB-level CDC lane is a separate buy (Fivetran) — not this connector.

## Upgrade path (to production)
1. Add an **orchestration** capability (named, versioned ops) as the primary write path; keep Data Service for allowlisted reads only.
2. Gate `submit_form`/orchestration writes via approvals; set `classification`.
3. AIS technical user provisioning + orchestration backlog (per §W2 prereqs); live-AIS tests.
