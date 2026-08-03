# CCaaS — Telephony / CTI / SIP

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).

| Field | Value |
|---|---|
| Domain | CCaaS |
| Connector package | — (no standalone connector; via `genesys`) |
| Plan phase | W1 |
| Sourcing | Vendor-official |
| **Overall status** | ⚪ **Not implemented** — depends on the Genesys media/stream lane, which is not built |

## Plan says
- **HOW**: Via Genesys (no standalone connector); consent policy module (OPA) gates media/transcript access.
- **Auth**: Through Genesys OAuth.
- **Direction**: **Stream**.

## What's built (code audit)
- Nothing telephony-specific. By design this rides the Genesys connector's **P3 media/stream (AudioHook)** lane — which is **not built** (see `08_ccaas_genesys_cloud_cx.md`).
- No consent-policy OPA module for media/transcript access.

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| Stream | ✓ | ❌ |

## Upgrade path (to production)
1. Build the Genesys **AudioHook** media stream lane first (blocked on a model gateway, which is external to this repo).
2. Add the **consent-policy (OPA)** gate for media/transcript access.
3. Confirm residency/PRC constraints for voice data.
