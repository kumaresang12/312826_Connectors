# Identity — DLP / egress

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `services/dlp`, `libs/cf-dlp`, `services/ingestion/…/workflow.py`, `services/northbound-mcp`.

| Field | Value |
|---|---|
| Domain | Identity |
| Implementation | Platform-internal (P-16) |
| Plan phase | Foundation |
| Sourcing | Reuse |
| **Overall status** | 🟡 **Partial** — scan service + ingestion inline scan live; MCP/tool-output egress scan is opt-in, not default |

## Plan says
- **HOW**: Platform-internal — residency-pinned egress pools + inline scan on **ingestion & tool outputs**; cross-border block via OPA.
- **Direction**: **Enforce**.

## What's built (code audit)
- **`libs/cf-dlp`**: regex baseline scanner (PII/PHI/financial), profiles `strict`/`permissive`/`shadow`, actions **ALLOW / REDACT / REFUSE**, ASGI middleware for JSON responses.
- **`services/dlp`**: standalone `POST /v1/scan` (compose `:8087`; proxied `/v1/dlp/scan`).
- **Ingestion inline scan**: `services/ingestion/workflow.py` runs `scan_payload` per chunk before memory upsert (strict default). ✅
- **MCP/tool egress**: `northbound-mcp` **can** install DLP middleware, but `__main__` does not pass `dlp_scanner`/`dlp_profile_for` — **opt-in only**.
- **Control-plane**: DLP profile CRUD + findings feed.

## Coverage (plan vs built)
| Aspect | Plan | Built |
|---|---|---|
| Inline scan on **ingestion** | ✓ | ✅ default |
| Inline scan on **tool outputs** | ✓ | 🟡 code exists, not enabled on default MCP entrypoint |
| Residency-pinned egress pools | ✓ | ❌ not implemented here |
| Cross-border block via OPA | ✓ | ❌ policy plane exists but not wired to DLP egress |

## Gaps / deviations
1. **Tool-output egress scan is opt-in** — enable it on the `northbound-mcp` entrypoint for parity with the plan.
2. **No residency-pinned egress pools** / cross-border OPA block in this repo.

## Upgrade path (to production)
1. Wire `dlp_scanner` + `dlp_profile_for` into `northbound-mcp/__main__` so tool outputs are scanned by default.
2. Add residency-pinned egress pools + a cross-border OPA policy gate.
3. Push DLP findings from the scan service into the control-plane findings feed automatically.
