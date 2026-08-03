# Connector Build Requirements — reinvention.ai Integration Hub & Enterprise Memory

**Scope:** One build-ready specification per system in the Connector & Tool Register. Each entry carries the requirement as captured in the register (mechanism, auth, data direction, phase, risks, residency, service-account path) plus the build specification for our connector framework: manifest identity, auth profile, tools by classification (R / W / Action / Event), event sources normalized to NATS JetStream, ingestion specs for Enterprise Memory, policy gates, blast radius, and sourcing decision (build vs buy vs subscribe).

**Version:** 1.0 · **Date:** 2026-07-09 · **Owner:** Platform Architecture (Integration Hub)

---

## 0. Framework Conventions (apply to every connector below)

**Architecture.** Every connector is a declarative manifest (`connectors.reinvention.ai/v1`) loaded by the generic multi-tenant MCP runtime. Two planes share one manifest: the **tool plane** (agent-facing MCP tools over streamable HTTP, OAuth 2.1 resource server against Keycloak) and the **ingestion plane** (Temporal-orchestrated sync workers feeding Enterprise Memory). Events from any source (webhook, EventBridge, polling, CDC, websocket) normalize into NATS JetStream subjects `conn.<connector>.<tenant>.<event>`.

**Tool classification & gates.**

| Classification | Gate default | Blast radius default | Notes |
|---|---|---|---|
| `read` | `auto` (after OpenFGA entitlement) | none/low | Annotations: `readOnlyHint`, `idempotentHint` |
| `write` | `policy` (OPA) or `human` (Teams Adaptive Card) | medium | Idempotency key mandatory (Temporal workflow-run-id + activity-id) |
| `action` | `human` or `jit` (fresh Teams approval + Vault JIT credential) | high/critical | `destructiveHint` where applicable; dry-run mode where the API allows |
| `event` | n/a (inbound) | n/a | HMAC-verified where webhook; JetStream `Nats-Msg-Id` dedup |

**Auth.** No static secrets in manifests — every credential is Vault-brokered at call time (`oauth2_client_credentials`, `aws_iam_sts` via STS/IRSA, `vault_dynamic` for DB/PKI, `api_key` from KV). Inbound Keycloak tokens are **never** passed downstream (anti-token-passthrough). JIT elevation = Vault mints a short-TTL credential only after an approval token is present.

**Residency.** Manifest `residency` block pins egress pools and data classes (`gxp`, `pii`, `phi`, `restricted`). GxP/PRC-tagged tenants schedule on residency-pinned runtime pools; DLP (P-16) enforces cross-border blocks.

**Wave model.** Foundation → W1 (reads + event-in, auto-approved) → W2 (policy-gated writes, dry-run mandatory) → W3 (JIT-elevated privileged/destructive actions). No tool graduates a wave without passing its eval-harness suite and a documented blast-radius review.

**Naming.** Tools are namespaced `<connector>__<tool>` (e.g. `servicenow__create_incident`) to avoid collisions with vendor/marketplace MCP servers registered by URL.

---

# 1. ITSM / Workflow

## 1.1 ServiceNow (ITSM · CMDB · Change · KB) — Foundation

**Register requirements**

| Field | Value |
|---|---|
| Role in scope | System of record for tickets, CIs, change, knowledge |
| Integration mechanism | Connector (REST/Table + Event Mgmt) → MCP |
| Auth model | OAuth2 / mTLS |
| Data direction | R / W / Action / Event |
| Owner / Phase | Client / **Foundation** |
| Key risk | Central dependency; instance access, API rate limits |
| Sourcing | Vendor-official |
| Contacts | Client ServiceNow platform owner + ServiceNow account / AI CoE |
| Service account & auth | OAuth app in ServiceNow (client-credentials); scoped roles; SSO instances disable basic auth — OAuth only |
| Residency | Client's own ServiceNow instance + AI Control Tower governance; residency = instance region |

**Build specification**

- **Manifest:** `servicenow` · domain `itsm` · auth profile `oauth2_client_credentials` at `https://{instance}.service-now.com/oauth_token.do`, token TTL ~1799s, Vault path `secret/data/tenants/{tenant}/servicenow/oauth`.
- **Critical setup gotchas:** the OAuth client's *OAuth Application User* field must be bound to a real integration user or the Table API returns 401 "User is not authenticated" (token otherwise binds to `guest`). Enable `glide.oauth.inbound.client.credential.grant_type.enabled=true`. Integration user roles: `snc_platform_rest_api_access` + `itil`; do NOT use `snc_read_only` (token refresh writes to `oauth_credential`). Set the integration user's timezone to UTC (incremental-sync boundary correctness).
- **API surface:** Table API `GET/POST/PATCH /api/now/table/{table}` with `sysparm_query` (encoded, `^`=AND, `^OR`), `sysparm_fields`, `sysparm_limit/offset`, `sysparm_display_value`, `sysparm_exclude_reference_link`. Pagination via `Link` header + `X-Total-Count` (offset style — no cursors, ~10k row cap per request).
- **Tools (curated, not exhaustive):**
  - R (W1, auto): `search_incidents`, `get_incident`, `search_changes`, `get_change`, `query_cmdb_ci`, `get_ci_relationships`, `search_kb_articles`, `search_problems` — `readOnlyHint`, blast none.
  - W (W2, policy + Teams): `create_incident`, `update_incident`, `add_work_note`, `create_change_request` (normal/standard only), `attach_kb_feedback` — idempotency key `X-Idempotency-Key`, dry-run via validation-only pattern, blast medium.
  - Action (W2/W3, human): `resolve_incident`, `close_incident`, `assign_incident`, `approve_change` (only where policy allows agent-approval) — blast high; `emergency_change` explicitly excluded from agent scope.
- **Events → NATS:** Business Rule → outbound REST webhook receiver, HMAC-SHA256 verified → `conn.servicenow.{tenant}.incident.created|updated`, `...change.state_changed`, `...alert.created` (Event Mgmt). Dedup on `sys_id + sys_mod_count`. MID server path where the instance is on-prem-fronted; else client AWS EventBridge in-region.
- **Ingestion (Enterprise Memory):** `kb_knowledge` incremental on `sys_updated_on` (cursor, ORDERBY for stable paging), body = `text` field (HTML), filter `workflow_state=published`; layout-aware chunking 384/64; sensitivity default `internal`; carry `kb_knowledge_base` as ACL field for query-time enforcement. Optional corpora: closed-incident resolutions, change models, CMDB service maps.
- **Rate limiting:** per-tenant token bucket (start 20 rps / burst 40); respect instance semaphores; backoff on 429.
- **Sourcing note:** vendor-official ServiceNow MCP offerings may appear on AWS Marketplace — if adopted, register by URL and keep our policy plane in front; Fivetran covers the analytics/corpus read lane only.

## 1.2 ServiceNow webhooks / event stream — W1

**Register requirements:** Inbound events (incident/alert created) · Event/Stream (webhook) · OAuth2 · **Event-in** · Client · W1 · Risks: event volume, ordering/idempotency · Same OAuth app; event/webhook subscription; MID server if on-prem · Events via client AWS EventBridge (in-region).

**Build specification**

- Shared with 1.1 (same manifest, `events[]` section). Dedicated webhook receiver (K8s ingress, in-region) → signature verify → JetStream publish with `Nats-Msg-Id` = event GUID for dedup.
- **Ordering:** JetStream per-subject ordering; consumers must tolerate out-of-order across subjects; sequence via `sys_mod_count`.
- **Volume controls:** subscription filters at source (priority ≥ threshold, assignment groups in scope); receiver-side sampling policy for alert storms; DLQ stream `conn.servicenow.dlq`.
- **Trigger wiring:** JetStream consumer → Temporal `signalWithStart` on triage workflows (this is the W1 incident-triage entry point).

---

# 2. ERP

## 2.1 SAP (ECC / S/4HANA) — W1 read → W2/W3 act

**Register requirements**

| Field | Value |
|---|---|
| Role | Incident source (IDoc/interface), batch, change |
| Mechanism | Connector (RFC/BAPI/OData) + File (IDoc) → MCP |
| Auth | SAP creds / OAuth · Data direction: **R → Action** |
| Owner / Phase | Client / W1 read → W2/W3 act |
| Key risks | SoD, GxP, SAP change control |
| Sourcing | Reuse/Build · Contacts: Client SAP Basis / SAP CoE + SAP account (BTP / Integration Suite) |
| Service account | SAP technical/communication user; OAuth on BTP; least-priv RFC/OData auth; SoD-checked |
| Residency | On-prem or client BTP tenant; keep in client network / in-region |

**Build specification**

- **Manifest:** `sap_s4` · domain `erp` · auth profiles: (a) `oauth2_client_credentials` on BTP / `oauth2_saml_bearer` for principal propagation; (b) basic/comm-user for on-prem OData via in-network egress pool. Communication arrangements per API (e.g. `SAP_COM_0008` Business Partner).
- **API surface:** OData v2/v4 `/sap/opu/odata/sap/API_*`; CSRF token dance for writes (`x-csrf-token: fetch` on GET, echo on POST/PATCH); RFC/BAPI via BTP Integration Suite or on-prem RFC gateway for operations with no OData equivalent; IDoc status tables for interface monitoring.
- **Tools:**
  - R (W1, auto): `get_idoc_status`, `search_failed_idocs`, `get_batch_job_status` (SM37-equivalent read), `get_business_partner`, `get_material`, `get_sales_order_status`, `read_change_documents` — blast none/low.
  - W (W2, policy + Teams, SoD-tagged): `create_business_partner`, `update_business_partner_address`, `create_maintenance_notification` — CSRF-handled, idempotent (external reference IDs), dry-run via simulate/`TESTRUN` BAPI parameter where available.
  - Action (W3, JIT + SoD): `reprocess_idoc`, `restart_batch_job`, `post_document` (only if committed in scope) — blast high/critical; every action tool carries `sodTags` evaluated by Rego against session-held duties; GxP-tagged tenants require validated-change evidence in audit record.
- **Events → NATS:** IDoc failure events via PI/PO (2.2) or polling watcher on status tables → `conn.sap_s4.{tenant}.idoc.failed`, `...batchjob.failed`.
- **Ingestion:** master-data reads land via Fivetran (SAP CDC — buy) into the lakehouse; our plane ingests only knowledge-like artifacts (e.g. functional documentation) if in scope.
- **Guardrails:** no destructive ops; SAP change control = any transportable change is out of agent scope; W2/W3 tools disabled by OPA for GxP tenants until CSV sign-off.
- **Sourcing note:** buy Fivetran for data-out; build tool plane (no vendor MCP covers RFC/BAPI actions with SoD today).

## 2.2 SAP PI/PO (interfaces) — W1

**Register requirements:** Interface monitoring & reprocess · Connector (API) / File · Creds · **R / Event** · Client · W1 · Risk: interface error semantics · Interface/technical user scoped to PI/PO monitoring · In client network.

**Build specification**

- **Manifest:** `sap_pipo` · auth `api_key`/basic via Vault KV; in-network egress pool only.
- **Tools:** R: `list_interface_errors`, `get_message_status`, `get_channel_status`. Action (W2, human): `resume_channel`, `resend_message` — blast medium/high (message resend can double-post downstream; idempotency = message GUID check first).
- **Events → NATS:** poll message-status API (interval per manifest) → `conn.sap_pipo.{tenant}.interface.error`; error-semantics mapping table maintained as connector data (register risk).
- **Ingestion:** none.

## 2.3 Job scheduler (e.g. Tidal — client-specified) — W1

**Register requirements:** Batch job monitoring & restart · Connector (API) / agent → MCP · Creds · **R / Action** · Client · W1 · Risks: vendor confirmation; agent footprint · Service account on scheduler; API token or agent creds in vault · In client network / agent-based.

**Build specification**

- **Manifest:** `job_scheduler` (vendor-parameterized) · auth `api_key` from Vault; if no reachable API, deploy an in-network relay agent that polls/executes and connects outbound to NATS (agent footprint risk — document and size).
- **Tools:** R (W1): `get_job_status`, `list_failed_jobs`, `get_job_history`, `get_job_dependencies`. Action (W1→W2 graduation, human): `restart_job`, `hold_job`, `release_job` — blast high (a restart can cascade through dependency chains; tool must fetch and display the dependency graph in the approval card).
- **Events → NATS:** job-failure webhook if supported, else poll → `conn.scheduler.{tenant}.job.failed`.
- **Open item:** confirm vendor (register). Build the manifest against an abstract scheduler interface; bind vendor adapter after confirmation.

## 2.4 Managed file transfer (MFT) — W1

**Register requirements:** File-based job handling · File (SFTP) / API · Keys · **R / Action** · Client · W1 · Risks: file integrity, PII in files · SFTP key-pair or service account; vaulted · In client network; PII-in-file scanning.

**Build specification**

- **Manifest:** `mft` · auth: SFTP key-pair from Vault KV (rotate via Vault); optional vendor REST API profile.
- **Tools:** R: `list_files`, `get_file_metadata`, `get_transfer_status`, `checksum_file` (integrity — SHA-256). Action (human): `retransfer_file`, `move_file`, `archive_file` — blast medium; never `delete` in agent scope.
- **Pipeline guardrail:** every file read passes the PII/DLP scanner before any content reaches an agent context or Enterprise Memory; PII hits force `restricted` classification and in-region handling.
- **Ingestion:** file-share corpus ingestion (if designated a knowledge source) uses the same auth profile; parse → chunk → classify.
- **Events:** transfer-failure poll → `conn.mft.{tenant}.transfer.failed`.

## 2.5 JD Edwards (JDE) — W2

**Register requirements:** ERP operations · Connector (AIS/REST) · Creds · **R / W** · Client · W2 · Risk: legacy API maturity · AIS/technical user; scoped; vaulted · In client network / in-region.

**Build specification**

- **Manifest:** `jde` · auth: AIS token service (username/password from Vault → session token, short TTL).
- **API surface:** AIS REST (`/jderest/v3/orchestrator`, form service, data service). Prefer **orchestrations** (defined in Orchestrator Studio by the client JDE team) over raw form-service calls — orchestrations give named, testable, versioned operations, which mitigates the legacy-API-maturity risk.
- **Tools:** R: `run_orchestration_read:<name>`, `query_table` (data service, allowlisted tables). W (policy + Teams): `run_orchestration_write:<name>` — each write orchestration onboarded individually with its own input schema, idempotency (JDE transaction ID), and eval suite; blast medium.
- **Workaround:** analytics/reads can ride DB-level CDC (Fivetran on the underlying Oracle/MSSQL); application semantics only via AIS.
- **Ingestion:** none by default.

---
# 3. Service Desk / CCaaS

## 3.1 Genesys Cloud CX — W1 (if Service Desk in W1)

**Register requirements**

| Field | Value |
|---|---|
| Role | Omnichannel contact platform (voice/chat/email/msg) |
| Mechanism | Connector (Platform API) + EventBridge/Notifications + Open Messaging + AudioHook + Agent Assist |
| Auth | OAuth2 client-credentials · Direction: **R / W / Action / Stream** |
| Owner / Phase | Client / W1 |
| Key risks | Real-time voice latency; residency; client config (Genesys sheet) |
| Sourcing | Vendor-official · Contacts: Client Genesys admin + Genesys account (AppFoundry) |
| Service account | OAuth client (client-credentials), least-priv scopes per Genesys runbook |
| Residency | Genesys region — NO mainland-China region → PRC decision (see runbook) |

**Build specification**

- **Manifest:** `genesys` · auth `oauth2_client_credentials` at `POST /oauth/token` (Basic auth of client_id:client_secret), token TTL up to 86400s; role–division pairs for least privilege; CIDR IP restrictions on the OAuth client; HIPAA orgs enforce 15-min idle.
- **Tools:**
  - R (W1, auto): `search_conversations`, `get_conversation`, `get_queue_observations`, `get_user_status`, `get_wrapup_codes`, `search_recordings_metadata` (no media pull without consent policy).
  - W (W1→W2, policy): `send_open_message` (Open Messaging), `set_conversation_wrapup`, `create_callback`, `update_user_routing_status` — blast medium.
  - Action (W2, human): `transfer_conversation`, `disconnect_conversation` — blast high.
- **Streams/Events:** Notification Service websocket (UI-near-real-time) and **AWS EventBridge** (system-to-system) → normalize both into `conn.genesys.{tenant}.conversation.*`. AudioHook (real-time audio) and Agent Assist integrate on a dedicated low-latency path to the model gateway (latency budget per Genesys runbook) — this stream path bypasses the standard tool plane but logs to the same Control Tower.
- **Coexistence (Genesys owns Pinkfish):** namespace all tools `genesys__*`; treat any Genesys/Pinkfish MCP surfaces delivered via AppFoundry as external MCP servers registered by URL; never depend on their roadmap for W1.
- **Residency:** no mainland-China Genesys region — PRC tenants require the documented runbook decision (out-of-scope voice or alternate CCaaS); tag manifests accordingly.
- **Ingestion:** conversation transcripts/interaction summaries into Enterprise Memory only under consent + `confidential` classification; batch analytics via Fivetran Lite connector (optional).

## 3.2 Telephony / CTI / SIP — W1

**Register:** Voice channel & call control · Via Genesys / SIP · **Stream** · Client/3P · W1 · Risks: recording consent; latency · Handled through Genesys OAuth; recording consent · Genesys region; consent + residency.

**Build:** No standalone connector. All call control rides the Genesys connector (3.1). Requirements to enforce there: recording-consent flag checked before any media/transcript access; regional media handling only. Deliverable = consent policy module (OPA) + runbook, not code.

## 3.3 ASR / TTS (speech) — W1

**Register:** Voice transcription & synthesis · Model gateway / vendor API → MCP · API key · **Stream** · SP/3P · W1 · Risks: in-region models for ZH/JA; accuracy · API key in vault; in-region model endpoints · Avoid cross-border audio.

**Build:** Delivered by the model gateway (LiteLLM) with residency-pinned routing, not the connector framework. Requirements: in-region ASR/TTS endpoints for ZH/JA; per-language accuracy evals in the harness; audio never crosses region (DLP-enforced). Expose to agents as gateway functions, not MCP connector tools.

---

# 4. Monitoring / Observability

## 4.1 Monitoring & APM tooling (client-specified) — W1

**Register:** Alerts & telemetry for triage/remediation · Connector (REST) + webhook → MCP · API key · **R / Event** · Client · W1 · Risks: vendor mix; alert noise · Read API key / service account; scoped read · Client-hosted or in-region SaaS region.

**Build specification**

- **Manifest:** `monitoring` (vendor-adapter pattern — one manifest per confirmed vendor, shared tool vocabulary) · auth `api_key` from Vault.
- **Tools (R, W1 auto):** `search_alerts`, `get_alert`, `get_metric_series`, `get_service_health`, `get_recent_deployments` (if APM exposes), `correlate_alerts` (framework-side helper over the read API).
- **Events → NATS:** vendor webhook receiver (HMAC where supported) → `conn.monitoring.{tenant}.alert.fired|resolved`; alert-noise controls: dedup window, severity floor, flap suppression — configured per tenant in the manifest.
- **Trigger wiring:** alert.fired → Temporal triage workflow (joins ServiceNow incident context).
- **Sourcing:** many vendors now ship their own hosted MCP servers via AWS Marketplace (AI Agents & Tools category) — evaluate vendor-official first; wrap with our policy plane; build only the event normalization + any gaps.

## 4.2 Log / event pipeline (Kafka/EventBridge) — W2

**Register:** Telemetry stream for reliability · Event/Stream (Kafka/EventBridge) · **Stream-in** · Client/SP · W2 · Risks: volume & cost · Stream credentials; consumer group; vaulted · In client AWS / in-region.

**Build specification**

- **Manifest:** `telemetry_stream` · auth: SASL/IAM stream credentials from Vault; dedicated consumer group.
- **Pipeline:** Kafka/EventBridge → filter/aggregate (volume & cost controls: sampling, severity floors, per-topic budgets) → JetStream `conn.telemetry.{tenant}.<signal>` for real-time signals; bulk landing to lakehouse via Fivetran Kafka connector (buy) for analytics.
- **No agent-facing tools** initially; expose derived read tools later (`get_error_rate`, `get_recent_anomalies`) backed by the aggregation layer.

---

# 5. Cloud / Infra

## 5.1 AWS (EC2 · Workspaces · EventBridge) — Foundation deploy → W2/W3 act

**Register:** Platform host + infra operations · SDK/IAM-role + EventBridge → MCP · IAM role / STS · **R / W / Action** · Client · Foundation→W2/W3 · Risks: IAM scoping; account boundaries · IAM role + STS / IRSA (no static keys); scoped policies · Deployed in client AWS account/region.

**Build specification**

- **Manifest:** `aws` · auth `aws_iam_sts` — Vault AWS secrets engine, `assumed_role`, TTL 900s, one role per capability tier (read / write / act), SigV4 signing in the client layer. IRSA for the runtime's own identity. Account boundaries: per-tenant role ARNs; cross-account via assumed roles only.
- **Tools:**
  - R (W1, auto): `describe_instances`, `describe_workspaces`, `get_instance_status`, `get_cloudwatch_alarms`, `get_recent_api_errors` (CloudTrail lookup).
  - W (W2, policy): `tag_resource`, `create_snapshot`, `reboot_workspace` — blast medium; idempotent by construction.
  - Action (W3, JIT): `stop_instance`, `start_instance`, `rebuild_workspace`, `resize_instance` — blast high; `terminate_*` explicitly excluded; every action scoped by resource-tag allowlists in IAM policy AND OPA.
- **Events → NATS:** EventBridge rules (instance state-change, Workspaces events, health events) → `conn.aws.{tenant}.ec2.state_changed` etc.
- **Ingestion:** none (cost data separate, 5.3).

## 5.2 Terraform / IaC + state backend — W3

**Register:** Provisioning & redeploy · Connector (CLI/API) + state · Creds/role · **Action** · SP/Client · W3 · Risks: state safety; drift · Pipeline role; remote state backend creds; vaulted · Client AWS; state in client account.

**Build specification**

- **Manifest:** `terraform` · auth: pipeline role via Vault (STS); state backend (S3+lock) in client account — the connector NEVER holds state credentials directly; it triggers the pipeline.
- **Pattern:** agents never run `terraform apply` directly. Tools drive the existing CI pipeline: R: `get_plan_summary`, `detect_drift`. Action (W3, JIT + human): `trigger_plan`, `trigger_apply` (plan artifact hash pinned — apply only the reviewed plan) — blast critical.
- **Guardrails:** plan/apply separation enforced; apply requires the plan's artifact hash in the approval card; destroy operations excluded.

## 5.3 Cloud cost / billing (Cost Explorer / CUR) — W2–W3 (recommended)

**Register:** FinOps metering & advisories · Connector (API) · IAM role · **R** · Client · W2–W3 · Gap: cost-opt execution not committed · Read-only IAM role (Cost Explorer/CUR) · Client AWS; read-only.

**Build specification**

- **Manifest:** `aws_cost` · auth `aws_iam_sts` read-only role.
- **Tools (R, auto):** `get_cost_by_service`, `get_cost_by_tag`, `get_ri_sp_utilization`, `get_cost_anomalies`, `forecast_spend`.
- **Ingestion:** CUR → lakehouse via Fivetran (buy — near-full coverage of this row); advisory generation runs on our platform over landed data. Execution of cost optimizations = not committed (register gap) — if committed later, they become W3 actions on the `aws` connector.

---

# 6. Endpoint / EUC

## 6.1 Endpoint management (SCCM/Intune-class) — W1–W2

**Register:** Device, patch, software, compliance (fleet 55k) · Connector (REST/Graph) → MCP · OAuth/cert · **R / Action** · Client · W1–W2 · Risks: vendor confirmation; fleet scale · OAuth/cert app registration; scoped device/patch roles · Client-hosted or in-region tenant.

**Build specification**

- **Manifest:** `endpoint_mgmt` (Intune → Graph profile; SCCM → AdminService/REST profile) · auth `oauth2_client_credentials` (Entra app, cert-based where required) from Vault.
- **Tools:**
  - R (W1, auto): `get_device`, `search_devices`, `get_compliance_state`, `get_patch_status`, `list_installed_software`, `get_deployment_status`.
  - Action (W2, policy→human by scope): `sync_device`, `trigger_patch_scan` (blast low-medium, single device); `deploy_patch_to_group`, `trigger_software_install` (blast high — fleet-scale; ring/canary constraints mandatory: OPA rule caps target-group size per approval tier); `wipe`/`retire` excluded.
- **Scale guardrail (55k fleet):** every fleet-affecting action carries `maxTargets` in schema; OPA enforces ring order (pilot → broad) and change-window policy.
- **Events:** compliance-drift poll → `conn.endpoint.{tenant}.device.noncompliant`.

## 6.2 MDM (mobile, 46,000 estate) — W2

**Register:** Connector (MDM API) · OAuth · **R / Action** · Client · W2 · Risks: residency; OS diversity · MDM API OAuth; scoped · In-region tenant; device residency.

**Build:** `mdm` manifest, vendor adapter after confirmation. R: `get_device`, `get_enrollment_status`, `get_os_versions`, `get_compliance`. Action (W2, human): `push_profile`, `lock_device`, `resync_device` — blast medium-high; `wipe` excluded from agent scope. Per-OS behavior matrix (iOS/Android divergence) part of the eval suite. Residency: device data stays in in-region tenant; manifest `inRegionOnly: true` for PRC.

## 6.3 Software distribution / imaging — W2

**Register:** ~5,000 packages, imaging · Connector (API) · Creds · **Action** · Client · W2 · Risks: licensing; staged rollout · Service account scoped to deploy; vaulted · In client network.

**Build:** `software_dist` manifest. Action-only connector: `deploy_package` (ring-gated, license-checked via read of entitlement store first), `get_deployment_status` (R support tool), `rollback_deployment` (human). Imaging tasks excluded from agent scope initially (session/hardware risk). OPA: staged-rollout enforcement (pilot ring → success threshold → next ring); license guardrail = deploy blocked when entitlement count would be exceeded.

## 6.4 VDI (AWS Workspaces, 6,500) — W2

**Register:** SDK/IAM-role · IAM · **R / Action** · Client · W2 · Risk: session safety · AWS IAM role (Workspaces) · Client AWS / in-region.

**Build:** covered by the `aws` connector (5.1) with a Workspaces toolset: R: `describe_workspace`, `get_connection_state`. Action (W2, policy/human): `reboot_workspace` (medium — session-safety check: no active connection OR user-confirmed via Teams), `rebuild_workspace` (high, JIT — destructive to local profile; `destructiveHint: true`), `restore_workspace` (high).

---

# 7. Network

## 7.1 Network management / controller — W3 (graduates last)

**Register:** Switches/routers/APs (5,366 / 9,585) · Connector (API/NETCONF/SSH) → MCP · Creds/cert · **R / Action** · Client · W3 · Risk: **highest blast radius** · Device service account / cert; NETCONF/SSH via vault; break-glass · In client network.

**Build specification**

- **Manifest:** `network_mgmt` (controller-vendor adapter) · auth: controller API service account or NETCONF/SSH short-lived certs via Vault SSH-CA; break-glass procedure documented and OUTSIDE agent scope.
- **Tools:** R (can ship W2 for read-only visibility): `get_device_health`, `get_interface_status`, `get_config_snapshot` (sanitized — secrets redacted), `run_show_command` (allowlisted read commands only). Action (W3, JIT + human, blast critical): `bounce_interface` (access ports only — never uplinks/core; enforced by device/interface allowlist in OPA data), `restart_ap`. Config-change actions excluded initially; if later committed, they follow candidate-config + diff-in-approval-card + commit-confirm (auto-rollback) pattern.
- **Events:** controller webhooks/syslog-derived → `conn.network.{tenant}.device.down`.
- **Guardrails:** core devices excluded by inventory tag; change windows enforced; every action logs full device/command detail to Control Tower.

## 7.2 Firewall / secure access (249 firewalls) — W3

**Register:** Connector (API) · Creds · **R / Action** · Client · W3 · Risk: security-sensitive; **core excluded** · Firewall API service account; scoped; audited · In client network.

**Build:** `firewall` manifest. R: `get_rule_hits`, `search_rules`, `get_ha_status`, `get_pending_changes`. Action (W3, JIT + human, blast critical): narrowly scoped only — e.g. `block_ioc_address` on a designated agent-managed address-group (never rule-base edits), `commit_candidate` with diff shown in approval. Core firewalls excluded by inventory tag (register). Full audit of every call.

## 7.3 NAC / secure web gateway — W3

**Register:** Access enforcement · Connector (API) · Creds · **R** · Client · W3 · Risks: confirm vendor; ops-layer only · API service account; scoped read · In client network.

**Build:** `nac` manifest, read-only: `get_endpoint_auth_status`, `get_policy_matches`, `get_gateway_health`. No actions in scope. Vendor confirmation open item.

---

# 8. Database

## 8.1 MS SQL Server (565 instances) — W2 verify → W3 ops

**Register:** DB verify → ops · Connector (JDBC/SQL) + agent → MCP · Creds via vault · **R / Action** · Client · W2→W3 · Risks: **no destructive ops; GxP DB caution** · SQL service login (least-priv); creds in vault; **JIT** · In client network.

**Build specification**

- **Manifest:** `mssql` · auth `vault_dynamic` (Vault database secrets engine → ephemeral SQL logins, per-instance roles, TTL ≤ 15 min); JIT elevation required for anything beyond read.
- **Tools:**
  - R (W2 "verify", auto after entitlement): `check_connectivity`, `get_db_status`, `get_blocking_sessions`, `get_backup_history`, `get_job_history` (SQL Agent), `run_readonly_query` (allowlisted diagnostic queries only — no arbitrary SQL), `get_index_fragmentation`.
  - Action (W3 "ops", JIT + human, blast high/critical): `kill_session` (with session detail in approval card), `restart_sql_agent_job`, `update_statistics`, `rebuild_index` (change-window enforced). **Excluded permanently:** any DDL/DML on user data, DROP/TRUNCATE/DELETE, restore-over-live.
- **GxP:** GxP-tagged instances get a stricter OPA package: verify-only until CSV sign-off; every action requires validated-change reference.
- **Fleet model:** instance inventory (565) as connector data with per-instance tags (env, gxp, criticality) driving policy.
- **Sourcing:** replication/analytics = Fivetran (buy); this connector is ops-only.

## 8.2 Oracle (499 instances) — W2–W3

**Register:** same shape as 8.1 · Risk: privileged access control · Oracle service schema (least-priv); vaulted; JIT.

**Build:** `oracle` manifest mirroring 8.1: Vault dynamic Oracle users; R verify tools (`get_tablespace_usage`, `get_active_sessions`, `get_rman_backup_status`, `get_alert_log_errors`, allowlisted diagnostics); W3 JIT actions (`kill_session`, `restart_scheduler_job`, `gather_stats`); same permanent exclusions; same GxP overlay.

## 8.3 Backup tooling — W2

**Register:** Backup verify & restore test · Connector (API) · Creds · **R / Action** · Client · W2 · Risk: **no live restore without governance** · Backup-tool service account; scoped.

**Build:** `backup` manifest. R: `get_backup_status`, `list_failed_backups`, `get_restore_points`. Action (W2, human): `rerun_backup` (medium), `run_restore_test` (high — restore to isolated/sandbox target ONLY; target allowlist in OPA; live restore permanently excluded from agent scope per register).

---
# 9. Identity / Security

## 9.1 Identity provider / SSO (e.g. Entra ID — client-specified) — Foundation

**Register:** Identity context (read) + console SSO · OIDC/SAML/SCIM · OAuth · **R** · Client · Foundation · **IAM provisioning is OUT of scope** · OIDC/SAML app for console SSO; read-only directory scope (context only) · Client IdP tenant.

**Build specification**

- **Two distinct deliverables, neither a classic connector:**
  1. **Console SSO:** OIDC/SAML app registration in the client IdP, federated into Keycloak (identity brokering). Configuration work, not code.
  2. **Identity-context reads:** minimal `idp` manifest, read-only Graph/SCIM scope: `get_user`, `get_user_groups`, `get_manager` — used by policy (approver resolution for Teams cards) and agent context. Blast none.
- **Hard exclusion:** no provisioning/deprovisioning tools ever registered (guardrail-enforced: OPA denies any `idp` tool with classification ≠ read at load time).

## 9.2 Secrets vault / KMS (HashiCorp/cloud) — Foundation

**Register:** Credential brokerage (least-privilege) · Connector (API) · Token · **R** · SP/Client · Foundation · Risks: single point of trust; rotation · Vault auth (AppRole/workload identity); the platform's own broker (P-07) · Client-hosted vault / cloud KMS in-region.

**Build:** Not an agent-facing connector — this IS the platform auth broker (P-07). Requirements: runtime authenticates via Kubernetes workload identity → short-lived Vault token; engines: KV v2 (SaaS creds), AWS (STS), Database (MSSQL/Oracle ephemeral users), PKI, SSH-CA (network); lease renewal/revocation on tool completion; rotation runbooks; break-glass sealed procedure. Agents never see Vault; no `vault` tools are ever exposed.

## 9.3 PKI / Certificate Authority — W2

**Register:** Certificate renewal · ACME / API · Keys · **R / Action** · Client · W2 · Risk: **no root/CA key ops** · ACME account / API service account; no root/CA key access · In client network.

**Build:** `pki` manifest · auth: ACME account key / CA API token from Vault. R: `get_cert_inventory`, `get_expiring_certs`, `verify_chain`. Action (W2, policy→human): `renew_certificate` (ACME order flow; blast medium — renewal is additive), `deploy_certificate` (high — touches endpoints; human-gated, service-restart awareness in approval card). Permanently excluded: issuance-policy changes, root/intermediate key operations, revocation of certs not issued via this path.

## 9.4 DLP / egress control — Foundation

**Register:** Data-loss prevention & egress · Connector / inline · **Enforce** · SP/Client · Foundation · Risk: cross-border block (residency) · Enforced by the platform (P-16); policy config · Platform-native; in-region enforcement.

**Build:** Platform capability (P-16), not a connector: residency-pinned egress pools per manifest `residency` block; inline PII/sensitive-data scanning on ingestion and on tool outputs entering agent context; cross-border block rules as OPA data. Deliverable = policy configuration + egress-pool infrastructure.

## 9.5 SIEM / SOC / SOAR — EXCLUDED

**Register:** Feed-out / A2A only · Client · Excl.

**Build:** No connector. Optional feed-out: Control Tower audit stream → client SIEM (syslog/HTTPS export), if agreed. Any richer integration = A2A with the client's SOC tooling, separately scoped.

## 9.6 IAM provisioning tooling — EXCLUDED

**Register:** Out of scope (open decision on Service Desk password split).

**Build:** No connector; load-time guardrail (see 9.1). Track the open decision: if SD password-reset is later split into scope, it becomes a narrowly scoped W2 action (`reset_password` with identity-proofing workflow), designed then — not pre-built.

---

# 10. Collaboration

## 10.1 Microsoft Teams / Slack — W1

**Register:** Notifications, approvals, MIM bridge · Connector (Graph/Bot) + webhook → MCP · OAuth · **R / W** · Client · W1 · Risks: approval surface; bot permissions · Entra app registration; Graph/Bot scoped perms; consent · Client M365 tenant / in-region.

**Build specification**

- **Manifest:** `teams` · auth `oauth2_client_credentials` (Entra app; Graph application permissions, admin-consented, least-priv: `Chat.Create`, `ChannelMessage.Send`, `TeamsActivity.Send` — scope list finalized with M365 admin) · secrets in Vault or K8s-federated managed identity (no client secret preferred).
- **Tools:** W (W1, policy-lite — notifications are low blast): `send_channel_message`, `send_chat_message`, `send_activity_notification`; W (approvals): `post_approval_card` (Adaptive Card with Action.Submit → our webhook → Temporal signal). R: `get_message_replies` (approval thread context). MIM bridge: `create_incident_bridge_channel`, `post_bridge_update` (W2).
- **This connector is platform-critical:** it is the human-approval surface for every `human`/`jit` gate across ALL other connectors. Build first (Foundation), eval hard (approval round-trip < 2 min median), monitor delivery failures (fallback: email 10.2).
- **Bot governance:** Teams app manifest with `webApplicationInfo` bound to the Entra app; approval actions correlate card → workflow ID; replay-protected.

## 10.2 Email / SMTP (Graph) — W1

**Register:** Comms & notifications · Connector (SMTP/Graph) · OAuth · **W** · Client · W1 · Risks: deliverability; PII · Graph/SMTP OAuth; send-scoped · Client tenant.

**Build:** `email` manifest · Graph `sendMail` with send-scoped application permission (restrict sending mailboxes via Entra application access policy). Tools (W, policy): `send_email`, `send_email_from_template` — templates pre-approved (PII guardrail: DLP scan on body before send); blast low-medium. Deliverability: dedicated sender mailboxes, SPF/DKIM verified, bounce monitoring → `conn.email.{tenant}.delivery.failed`.

---

# 11. Knowledge

## 11.1 Knowledge sources (SharePoint / Confluence / file shares) — Foundation

**Register:** Corpus ingestion into Enterprise Memory · Connector (API) ingestion · OAuth · **R** · Client · Foundation · Risks: quality, freshness, sensitivity tagging · OAuth app; read scope; sensitivity honoured · Ingest into in-region Enterprise Memory; classify on ingest.

**Build specification**

- **Manifests:** `sharepoint` (Graph: sites/drives/lists, delta queries for incremental), `confluence` (REST v2, CQL, `lastModified` cursor), `fileshare` (SMB/NFS via in-network worker or via MFT profile).
- **Ingestion plane (primary):** full backfill → delta/incremental per source; parse (HTML/docx/pdf via parser service) → layout-aware chunking (384/64 default; per-source overrides) → sensitivity classification on ingest (source labels honoured — MIP labels from SharePoint map directly; classifier fallback) → **ACL capture per document** (site/space/folder permissions carried into Enterprise Memory metadata for query-time enforcement) → embed → upsert with citation metadata (url, title, section, updated_at).
- **Freshness SLO:** delta sync ≤ 15 min (SharePoint delta API / Confluence poll); full re-crawl weekly; tombstone handling for deletes (remove from index same cycle).
- **Quality controls:** per-source eval set (retrieval hit-rate on golden questions); duplicate/near-duplicate suppression; stale-content flagging (age > policy → down-rank).
- **Tool plane (secondary, R auto):** `search_documents` (via Enterprise Memory, ACL-filtered), `get_document_metadata`.
- **Sourcing:** keep fully on our plane (Fivetran can pull raw content but does not honour ACL/sensitivity requirements).

---

# 12. AI / Platform (internal — requirements only, no connectors)

| System | Phase | Requirement (build target is the platform, not a connector) |
|---|---|---|
| Model gateway (LLM · embeddings · rerank) | Foundation | LiteLLM with residency-pinned routing (P-15); provider keys in Vault; in-region models for China; failover chains; per-tenant budgets. Consumed by connector factory (curation) and agents. |
| Translation models (8 languages) | W1 | Gateway-managed; in-region endpoints ZH/JA; per-language quality evals in the harness; exposed as gateway functions. |
| Vector / polystore (Enterprise Memory) | Foundation | Client-region deployment; per-tenant isolation; ACL/sensitivity attributes on every chunk; query-time ABAC filter; citation-preserving retrieval API consumed by agents and by connector ingestion (11.1, 1.1). |

---

# 13. Ecosystem / 3rd-party

## 13.1 Client-owned agents — W2+

**Register:** Existing client automations · **A2A protocol** · Tokens · Call · Client · W2+ · Risks: trust; sandboxing; capability declaration · A2A tokens; sandboxed capability grant · In client environment; **untrusted-by-default**.

**Build:** A2A gateway (framework capability, not per-system connector): agent-card registry (declared capabilities), per-agent token issuance (Keycloak client per external agent), sandboxed capability grants (OpenFGA tuples per declared capability — nothing implicit), request/response schema validation, full audit. Untrusted-by-default: no client agent callable until its capability declaration is reviewed and entitled.

## 13.2 Third-party agents / Marketplace skills — W2+

**Register:** Capability extensions · MCP / A2A · Tokens · Call · 3P · W2+ · Risks: provenance; entitlement; IP containment · Per-connector OAuth/token; provenance-checked · **Prefer self-hosted; vet community MCP servers before credentials**.

**Build:** External MCP registry (framework capability): register vendor/marketplace MCP servers **by URL** (incl. AWS Marketplace AI Agents & Tools listings and Genesys/Pinkfish AppFoundry surfaces); provenance checks before onboarding (publisher verification, tool-description scan for tool-poisoning patterns, pinned tool-list hash with drift alerts); per-server OAuth client + audience-bound tokens; OpenFGA entitlement per tenant per external server; our OPA gates apply to external tools exactly as to native ones. Never hand tenant credentials to community servers without vetting (register mandate).

## 13.3 iPaaS / middleware (MuleSoft / SAP PI, if present) — W1

**Register:** Existing client integration layer · Via iPaaS APIs · Creds · **R / W** · Client · W1 · Risk: coexist — avoid duplicating integrations · Via existing iPaaS auth; expose as MCP · Use client's existing iPaaS; keep GxP/PRC data off 3rd-party cloud.

**Build:** Coexistence adapter: where the client's iPaaS already exposes an integration, consume it rather than rebuilding — MuleSoft MCP Connector/Flex Gateway surfaces register into our external MCP registry (13.2 pattern) with our policy plane in front; SAP PI paths reuse 2.2. Rule: one system of record per integration — the register's "avoid duplicating" mandate resolved per system in a coexistence matrix (deliverable). GxP/PRC flows must not transit third-party-cloud iPaaS (OPA residency rule).

## 13.4 RPA platform (legacy bridge) — W2

**Register:** No-API / legacy systems · RPA API / bot · Creds · **Action** · Client/SP · W2 · Risk: **brittle — fallback only; prefer APIs** · RPA bot service account; scoped; vaulted · In client network; fallback only.

**Build:** `rpa` manifest · auth: RPA orchestrator API token from Vault. Tools: Action (W2, human): `run_bot:<name>` — each bot onboarded individually with declared inputs/outputs, timeout, and compensation notes; blast high by default (screen-level automation is non-transactional). R: `get_bot_run_status`. Governance: RPA is the LAST resort — an OPA annotation requires a documented "no API available" justification per onboarded bot; quarterly review to retire bots when APIs appear.

---

# 14. Cross-cutting deliverables checklist (build once, used by all)

1. **Generic multi-tenant MCP runtime** (FastMCP/official SDK, streamable HTTP, Keycloak resource server, RFC 8707 audience binding, per-tenant mounts, Redis session state).
2. **Vault auth broker (P-07)** — KV / OAuth-CC / STS / Database / PKI / SSH-CA engines; JIT elevation path; lease lifecycle.
3. **Policy middleware** — OpenFGA store + model (tenant→connector→tool relations); OPA bundles: base authz, SoD, residency, blast-radius graduation, ring/rollout caps, change windows.
4. **Teams approval service** — Adaptive Cards, card↔Temporal-signal correlation, timeout/escalation, audit.
5. **Temporal write/action workflows** — idempotency keys, retry policies, long-running action support, per-tenant namespaces.
6. **NATS JetStream event fabric** — `conn.>` streams, dedup, DLQ, consumer → Temporal signalWithStart wiring.
7. **Webhook receiver service** — per-connector HMAC verification, in-region ingress.
8. **Connector factory** — OpenAPI ingest → LLM curation (LiteLLM) → ToolSpec generation → sandbox eval harness → human review → immutable versioned publish → nightly drift detection.
9. **Control Tower audit sink** — every policy decision + invocation + approval, per-tenant, exportable (SIEM feed-out 9.5).
10. **External MCP registry** (13.2) + **A2A gateway** (13.1) + **coexistence matrix** (13.3).
11. **Ingestion pipeline** — parser service, chunkers, sensitivity classifier, ACL capture, embed/upsert, freshness SLOs, tombstones.
12. **Eval harness & wave-gate process** — per-tool positive/negative/selection evals; exit criteria per wave (W1 ≥95% tool-selection, p95 <800ms; W2 dry-run+idempotency mandatory; W3 fresh-JIT-approval mandatory).

---

# 15. Build order (mapped to waves)

| Wave | Connectors / capabilities |
|---|---|
| **Foundation** | Runtime, broker, policy, NATS, Temporal, Control Tower, factory (cross-cutting 1–9) · Keycloak SSO federation (9.1) · Teams (10.1) · ServiceNow reads + KB ingestion (1.1) · Knowledge ingestion (11.1) · DLP/egress config (9.4) · Vault engines (9.2) |
| **W1** | ServiceNow events (1.2) · SAP reads (2.1) · PI/PO (2.2) · Job scheduler (2.3) · MFT (2.4) · Genesys (3.1) + consent module (3.2) · ASR/TTS via gateway (3.3) · Monitoring (4.1) · AWS reads (5.1) · Endpoint reads (6.1) · Email (10.2) · iPaaS coexistence matrix (13.3) |
| **W2** | SAP writes (2.1) · JDE (2.5) · Telemetry stream (4.2) · AWS writes (5.1) · Cost (5.3, buy Fivetran) · Endpoint actions (6.1) · MDM (6.2) · Software dist (6.3) · VDI actions (6.4) · Network reads (7.1) · DB verify (8.1/8.2) · Backup (8.3) · PKI (9.3) · A2A gateway (13.1) · External MCP registry (13.2) · RPA (13.4) |
| **W3** | Terraform (5.2) · AWS privileged actions (5.1) · Network actions (7.1) · Firewalls (7.2) · NAC reads (7.3) · DB ops (8.1/8.2) · SAP W3 actions (2.1) |

**Excluded (guardrail-enforced):** SIEM/SOAR beyond feed-out (9.5), IAM provisioning (9.6), IdP writes (9.1), destructive DB ops (8.x), live restores (8.3), root/CA key ops (9.3), core network/firewall devices (7.x), emergency changes (1.1), device wipes (6.x), terminate instances (5.1).
