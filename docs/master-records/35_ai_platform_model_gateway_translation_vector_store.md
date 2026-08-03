# AI / Platform — Model gateway / Translation / Vector store

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `services/ingestion/…/memory_backend.py`, `deploy/local/memory/`.

| Field | Value |
|---|---|
| Domain | AI/Platform |
| Implementation | Platform-internal (Enterprise Memory in-repo; model gateway external) |
| Plan phase | Foundation / W1 |
| Sourcing | Reuse |
| **Overall status** | 🟡 **Partial** — Enterprise Memory port + `inmemory`/`cognee` backends built; model gateway is out of this repo |

## Plan says
- **HOW**: Platform-internal — LiteLLM residency-pinned routing (in-region ZH/JA); Enterprise Memory per-tenant isolation + query-time ABAC.
- **Direction**: —

## What's built (code audit)
- **Enterprise Memory** (`EnterpriseMemoryPort`): two backends —
  - `inmemory` (default; hermetic, for tests/dev)
  - `cognee` (HTTP adapter to Cognee KG; optional compose overlay `deploy/local/memory/docker-compose.cognee.yaml`)
  - Selected via **`CF_INGEST_MEMORY_BACKEND`**.
- **Model gateway / LiteLLM**: **not implemented in this repo** — `docs/planning/phased_implementation.md` marks it out of scope (external team). LiteLLM appears only inside the local Cognee deployment for embeddings, not as a platform gateway.
- Per-tenant isolation exists at the corpus/tenant level in ingestion; query-time ABAC depends on ACL capture (see `34_knowledge_sharepoint_confluence_file_shares.md`).

## Coverage (plan vs built)
| Component | Plan | Built |
|---|---|---|
| Enterprise Memory (vector/KG store) | ✓ | ✅ inmemory + cognee |
| Model gateway (LiteLLM) | ✓ | ❌ external / out of repo |
| Translation | ✓ | ❌ (gateway function, external) |
| Per-tenant isolation | ✓ | ✅ (query-time ABAC pending ACL capture) |

## Upgrade path (to production)
1. Add durable memory backends (see `../connectors/sink.md` §4: pgvector/Qdrant/etc.) beyond `cognee`.
2. Integrate the external **model gateway** (LiteLLM) for embeddings/translation with residency-pinned routing.
3. Complete **query-time ABAC** by capturing ACLs in the ingestion connectors.
See `../integration/cognee.md` for pointing at another Cognee/memory instance.
