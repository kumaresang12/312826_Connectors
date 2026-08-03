# Identity — Vault / KMS (secret broker)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `deploy/local/vault/`, `services/runtime-worker/…/secrets.py`, `libs/cf-auth/…/vault_broker.py`.

| Field | Value |
|---|---|
| Domain | Identity |
| Implementation | Vault (platform-internal, P-07 broker) |
| Plan phase | Foundation |
| Sourcing | Vendor-official |
| **Overall status** | 🟡 **Partial** — KV `vault://` refs resolve end-to-end; multi-engine broker coded but not the default resolver; SSH-CA absent |

## Plan says
- **HOW**: Platform-internal broker — K8s workload identity → Vault; engines **KV / AWS / DB / PKI / SSH-CA**; never agent-exposed.
- **Auth**: AppRole/workload identity.
- **Direction**: **R** (enforce).

## What's built (code audit)
- **Local Vault**: file-backed, self-unsealing, **KV v2 at `secret/` only** (`deploy/local/vault/bootstrap.sh`).
- **Write path**: `POST /v1/secrets/material` stores creds, returns `vault://…#field` refs (control-plane-api).
- **Runtime resolution (hot path)**: `VaultSecretResolver` does direct KV v2 reads (`runtime-worker/secrets.py`), wired via `CF_WORKER_VAULT_BROKER_URL`.
- **Broker layer (Phase 10, coded, not default)**: `VaultAuthBroker` supports `api_key` (KV), `oauth2_client_credentials`, `aws_iam_sts`, `vault_dynamic` (DB creds / PKI cert). `BrokerBackedSecretResolver` adapts it — but the worker still composes `VaultSecretResolver` (KV), not the broker.

## Engine coverage (plan vs built)
| Engine | Plan | Built |
|---|---|---|
| KV | ✓ | ✅ resolves end-to-end |
| AWS STS | ✓ | 🟡 broker code + connector-side `sts:AssumeRole`; not via broker resolver |
| Database (dynamic) | ✓ | 🟡 broker `vault_dynamic` coded; engine not bootstrapped; worker uses static KV |
| PKI | ✓ | 🟡 broker `vault_dynamic` PKI branch; engine not bootstrapped |
| SSH-CA | ✓ | ❌ no code, no engine |

## Gaps / deviations
1. **Broker not the default resolver** — dynamic engines are library-level; the deployed worker resolves static KV refs.
2. **Only KV bootstrapped locally**; AWS/DB/PKI/SSH-CA engines not enabled.
3. **No SSH-CA** at all (needed for network W3).

## Upgrade path (to production)
1. Swap worker composition to **`BrokerBackedSecretResolver`** so `vault_dynamic`/`aws_iam_sts` profiles resolve through the broker.
2. Enable the **Database**, **PKI**, and **SSH-CA** engines in the prod Vault; onboard AppRole/workload identity.
3. Engine enablement order mirrors the wave plan (§4.2): KV → STS → DB (W2) → SSH-CA (W3).
