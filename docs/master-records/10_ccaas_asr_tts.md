# CCaaS — ASR / TTS

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).

| Field | Value |
|---|---|
| Domain | CCaaS |
| Connector package | — (platform / model gateway, external) |
| Plan phase | W1 |
| Sourcing | Vendor/Build |
| **Overall status** | ⚪ **Not implemented (out of repo)** — depends on the model gateway, which docs mark out of scope here |

## Plan says
- **HOW**: **P3** via model gateway (LiteLLM) — residency-pinned in-region endpoints (ZH/JA); exposed as gateway functions, not connector tools.
- **Auth**: API keys in Vault.
- **Direction**: **Stream**.

## What's built (code audit)
- **No model gateway** in this repo. `docs/planning/phased_implementation.md` explicitly marks the model gateway / LiteLLM as out of scope (external team). LiteLLM appears only inside the local **Cognee** deployment for embeddings, not as a platform speech gateway.
- No ASR/TTS functions are exposed.

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| Stream | ✓ | ❌ (external component) |

## Upgrade path (to production)
1. Stand up / integrate the **model gateway** (LiteLLM) with residency-pinned in-region endpoints (ZH/JA).
2. Expose ASR/TTS as **gateway functions** (not connector tools).
3. Keys in Vault; residency decisions closed before affected tenants onboard (per §4.5).
