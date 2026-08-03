# Master records — integration status

One status record per row of the **Master Integration Table**
(`../planning/connector_integration_plan.md` §2). Each file is named
`{domain}_{system}.md` and captures **what the plan promised vs. what the code
actually does**, plus a concrete **upgrade path**. Use this as the single place
to see how far each integration is and what it takes to move it up.

> Audit basis: source review of `connectors/*`, `services/*`, `libs/*` on
> **2026-07-29**. All connectors are at **v0.1.0** (GitHub at v0.2.0, ServiceNow
> at v0.3.0) unless noted.

## Status legend

| Badge | Meaning |
|---|---|
| 🟢 **Built (reference)** | Full 9-method connector, real protocol logic, fake-tested. Matches plan intent; needs live-vendor hardening. |
| 🟡 **Partial** | Built, but a lane the plan promised (W / Action / Event / Stream / dynamic-creds) is missing. |
| 🟠 **Scaffold** | Vendor-agnostic REST shape; works but needs **vendor confirmation** + real endpoint/auth pinning. |
| ⚪ **Not implemented** | No runnable code (docs-only or external/out-of-repo component). |
| 🚫 **Excluded** | Deliberately out of scope per the plan. |

**Cross-cutting caveats** that apply to nearly every connector (so each file only notes exceptions):
- No capability sets `Capability.classification` yet → the policy/DLP plane treats outputs as unclassified. Set this on all **write/action** capabilities before production.
- Actions are **not wired to `services/approvals`** in-connector; human/JIT gating is a platform step still to be attached.
- Tests are fake-transport unit tests only — **no live-vendor integration/cassette** coverage (except `salesforce-orders`, which has golden cassettes).

## Status matrix

| Domain | System | File | Package | Status |
|---|---|---|---|---|
| ITSM | ServiceNow (ITSM·CMDB·Change·KB) | [link](./01_itsm_servicenow_itsm_cmdb_change_kb.md) | `servicenow` | 🟡 Partial (R + Ingest + Event; no W/Action; KB via Table API) |
| ITSM | ServiceNow webhooks/events | [link](./02_itsm_servicenow_webhooks_events.md) | `servicenow` + event plane | 🟡 Partial (queue-drain intake, not HMAC receiver) |
| ERP | SAP ECC/S4 | [link](./03_erp_sap_ecc_s4.md) | `sap` | 🟢 Built (R+create; no RFC/IDoc/SoD) |
| ERP | SAP PI/PO | [link](./04_erp_sap_pi_po.md) | `sap-pi` | 🟢 Built (R+reprocess; no event poll) |
| ERP | Job scheduler (Tidal) | [link](./05_erp_job_scheduler_tidal.md) | `tidal-scheduler` | 🟠 Scaffold (confirm vendor) |
| ERP | MFT | [link](./06_erp_mft.md) | `mft` | 🟢 Built (SFTP R+Action; no inline DLP) |
| ERP | JD Edwards | [link](./07_erp_jd_edwards.md) | `jde` | 🟢 Built (R+W; no orchestrations) |
| CCaaS | Genesys Cloud CX | [link](./08_ccaas_genesys_cloud_cx.md) | `genesys` | 🟡 Partial (R+Action; no Event/Stream) |
| CCaaS | Telephony/CTI/SIP | [link](./09_ccaas_telephony_cti_sip.md) | — (via Genesys) | ⚪ Not implemented |
| CCaaS | ASR/TTS | [link](./10_ccaas_asr_tts.md) | — (model gateway) | ⚪ Not implemented (external) |
| Monitoring | Monitoring & APM | [link](./11_monitoring_monitoring_apm.md) | `monitoring-apm` | 🟡 Partial (R+ack; no alert-event lane) |
| Monitoring | Log/event pipeline | [link](./12_monitoring_log_event_pipeline.md) | `log-pipeline` | 🟡 Partial (poll-read; no stream) |
| Cloud | AWS (EC2·WorkSpaces·EventBridge) | [link](./13_cloud_aws_ec2_workspaces_eventbridge.md) | `aws-compute` (+`aws-workspaces`) | 🟢 Built (R+Action+put; no EB→bus) |
| Cloud | Terraform/IaC | [link](./14_cloud_terraform_iac.md) | `terraform` | 🟢 Built (plan/apply; no hash pin) |
| Cloud | Cost/billing (CE/CUR) | [link](./15_cloud_cost_billing_ce_cur.md) | `aws-cost` | 🟢 Built (read-only; CUR=buy) |
| Endpoint | Endpoint mgmt (Intune/SCCM) | [link](./16_endpoint_endpoint_mgmt_intune_sccm.md) | `intune` | 🟢 Built (Intune only; no SCCM/ring OPA) |
| Endpoint | MDM | [link](./17_endpoint_mdm.md) | `mdm` | 🟠 Scaffold (confirm vendor) |
| Endpoint | Software dist/imaging | [link](./18_endpoint_software_dist_imaging.md) | `software-dist` | 🟠 Scaffold (no rollout OPA/license) |
| Endpoint | VDI (AWS WorkSpaces) | [link](./19_endpoint_vdi_aws_workspaces.md) | `aws-workspaces` | 🟢 Built (power ops; no session check) |
| Network | Network mgmt/controller | [link](./20_network_network_mgmt_controller.md) | `network-controller` | 🟠 Scaffold (no NETCONF/SSH-CA) |
| Network | Firewalls | [link](./21_network_firewalls.md) | `firewall` | 🟠 Scaffold (action too broad vs plan) |
| Network | NAC/SWG | [link](./22_network_nac_swg.md) | `nac-swg` | 🟢 Built (read-only = plan scope) |
| Database | MS SQL | [link](./23_database_ms_sql.md) | `mssql` | 🟡 Partial (read; static creds, no dynamic/JIT) |
| Database | Oracle | [link](./24_database_oracle.md) | `oracle` | 🟡 Partial (read; static creds, no dynamic/JIT) |
| Database | Backup tooling | [link](./25_database_backup_tooling.md) | `backup` | 🟢 Built (R+sandbox restore-test) |
| Identity | IdP/SSO (Entra-class) | [link](./26_identity_idp_sso_entra.md) | Keycloak + `entra-id` | 🟢 Built (OIDC + directory reads) |
| Identity | Vault/KMS | [link](./27_identity_vault_kms.md) | platform | 🟡 Partial (KV only; broker not default) |
| Identity | PKI/CA | [link](./28_identity_pki_ca.md) | `pki-acme` | 🟠 Scaffold (mgmt API, not ACME) |
| Identity | DLP/egress | [link](./29_identity_dlp_egress.md) | `services/dlp` | 🟡 Partial (ingest scan; MCP egress opt-in) |
| Identity | SIEM/SOC/SOAR | [link](./30_identity_siem_soc_soar.md) | — | 🚫 Excluded |
| Identity | IAM provisioning | [link](./31_identity_iam_provisioning.md) | — | 🚫 Excluded |
| Collab | Teams/Slack | [link](./32_collab_teams_slack.md) | `microsoft-teams`, `slack` + approvals | 🟡 Partial (R+post; approval surface not default) |
| Collab | Email/SMTP (Graph) | [link](./33_collab_email_smtp.md) | `email-smtp` | 🟡 Partial (SMTP not Graph; no DLP) |
| Knowledge | SharePoint/Confluence/file shares | [link](./34_knowledge_sharepoint_confluence_file_shares.md) | `sharepoint`, `confluence` (+`mft`) | 🟢 Built (P6 corpora; ACL/MIP deferred) |
| AI/Platform | Model gateway / Translation / Vector store | [link](./35_ai_platform_model_gateway_translation_vector_store.md) | platform | 🟡 Partial (memory yes; gateway external) |
| Ecosystem | Client-owned agents (A2A) | [link](./36_ecosystem_client_owned_agents.md) | — | ⚪ Docs-only |
| Ecosystem | 3rd-party agents/Marketplace (MCP-by-URL) | [link](./37_ecosystem_3rd_party_agents_marketplace.md) | control-plane registry | 🟡 Partial (registry+proxy; no policy routing) |
| Ecosystem | iPaaS (MuleSoft/SAP PI) | [link](./38_ecosystem_ipaas_mulesoft_sap_pi.md) | `mulesoft` | 🟢 Built (R+trigger; no SoR matrix) |
| Ecosystem | RPA (legacy bridge) | [link](./39_ecosystem_rpa_legacy_bridge.md) | `rpa` | 🟢 Built (R+start-job; no human-gate) |

## Reference / demo connectors (not register rows)

These exist in `connectors/` but are not Master-Table rows — they are canonical
reference implementations used by docs, tests, and the e2e harness:

| Package | Purpose | Status |
|---|---|---|
| `salesforce-orders` | ADR-0004 declarative-REST reference; **golden cassette tests** + DLQ e2e | 🟢 Built (reference) |
| `postgres-cdc` | CDC reference (`stream_changes`, STREAM/CDC trait); **Vault dynamic creds** exemplar | 🟢 Built (reference) |
| `github` v0.2.0 | P1 API-tool lane reference (issues/PRs/commits/repo, read-only) | 🟢 Built (reference) |
| `s3` (`aws-s3`) | STS-assume + `sync_objects` + ingestion reference (see `../connectors/s3/`) | 🟢 Built (reference) |

## How to read an upgrade path

Every record ends with an **Upgrade path** — the ordered steps to move that row
to production. The recurring themes across the table are:

1. **Add missing direction lanes** (W / Action / Event / Stream) the plan promised.
2. **Attach governance**: set `Capability.classification`, gate actions via `services/approvals`, enforce OPA guardrails (rings, allowlists, SoD).
3. **Harden auth**: dynamic Vault creds (DB), SSH-CA (network), IRSA (AWS), Graph/OAuth where the plan specifies it.
4. **Confirm the vendor** for the 🟠 rows (scheduler, MDM, monitoring, endpoint mgmt, network, NAC).
5. **Live-vendor tests** + version bump beyond v0.1.0.
