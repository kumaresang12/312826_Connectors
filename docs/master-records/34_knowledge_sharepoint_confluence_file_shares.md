# Knowledge — SharePoint / Confluence / file shares

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `connectors/sharepoint`, `connectors/confluence`, `connectors/mft` (shares).

| Field | Value |
|---|---|
| Domain | Knowledge |
| Connector package(s) | `sharepoint` **v0.1.0**, `confluence` **v0.1.0**, `mft` (shares) |
| Plan phase | Foundation |
| Sourcing | Vendor-official |
| **Overall status** | 🟢 **Built (reference)** — P6 ingestion corpora wired for SharePoint + Confluence; ACL capture + MIP labels deferred |

## Plan says
- **HOW**: **P6** delta-query (SharePoint) / CQL cursor (Confluence) / in-network worker (shares) → parse → chunk → classify (MIP labels honoured) → ACL capture → embed; freshness SLO ≤15 min delta, weekly full.
- **Auth**: OAuth apps read-scope (Vault).
- **Direction**: **R**.

## What's built (code audit)
**`sharepoint`**: `sync_documents` (BATCH, delta on `lastModifiedDateTime`), `list_sites`, `get_item`. Entra OAuth2 client-credentials (`client_secret` Vault). ✅ **IngestionSpec** `corpus="documents"`, cursor `lastModifiedDateTime`, body `text/html`, citation from `webUrl`/`name`.
**`confluence`**: `sync_pages` (BATCH, delta on `updated_at`), `list_spaces`, `get_page`. Cloud Basic auth (`email:api_token`, Vault). ✅ **IngestionSpec** `corpus="pages"`, cursor `updated_at`, body `text/html`, citation from `url`/`title`.
**shares**: covered by `mft` SFTP (no ingestion corpus yet).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R + P6 ingestion | ✓ | ✅ SharePoint + Confluence |
| File shares P6 | ✓ | ❌ (mft is transfer-only, no corpus) |

## Gaps / deviations
1. **ACL capture** — both specs set `acl_field=None`; plan requires ACL capture for query-time ABAC. Metadata-first; body/ACL enrichment deferred (per spec comments).
2. **MIP sensitivity labels** not honoured (fixed `sensitivity_default=INTERNAL`).
3. **File shares** have no ingestion corpus (only `mft` transfer).
4. Freshness SLO (≤15 min delta / weekly full) is a scheduling concern, not enforced in-connector.

## Upgrade path (to production)
1. Populate **`acl_field`** (SharePoint permissions / Confluence restrictions) so query-time ABAC works.
2. Map **MIP sensitivity labels** into `Classification` instead of a fixed default.
3. Add a **file-shares ingestion** lane (in-network worker → parse → chunk).
4. Schedule delta (≤15 min) + weekly full via `scheduler`; OAuth read apps + label mapping (per §Foundation prereqs).
