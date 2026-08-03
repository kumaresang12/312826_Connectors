# Connector Integration Plan — What We Integrate & How

**Purpose:** Planning document. Lists every connector in scope from the Connector & Tool Register, the integration mechanism (how we technically integrate it), the auth path, phase, sourcing decision, and the prerequisites to chase with client owners. Companion to the detailed build spec (`connector_build_requirements.md`).

**Version:** 1.0 · **Date:** 2026-07-09

---

## 1. The Six Integration Patterns (HOW we integrate)

Every connector in the register uses one (or a combination) of six mechanisms. All tools ultimately surface to agents **via MCP** over our multi-tenant runtime; all events normalize into **NATS JetStream**; all writes/actions execute through **Temporal**.

| # | Pattern | How it works | Used for |
|---|---|---|---|
| **P1** | **REST/API Connector → MCP** | Manifest-defined HTTP client (OAuth2-CC / API key / basic from Vault) → curated typed MCP tools (R/W/Action) on our runtime | ServiceNow, Genesys, SAP OData, JDE AIS, Teams/Graph, Email, monitoring, endpoint mgmt, MDM, software dist, PI/PO, backup, PKI, NAC, firewalls, network controllers, scheduler |
| **P2** | **Event/Webhook → NATS** | Inbound webhook receiver (HMAC-verified, in-region) or EventBridge/websocket subscription → JetStream subject → Temporal trigger | ServiceNow events, Genesys notifications/EventBridge, monitoring alerts, bounce/delivery events |
| **P3** | **Stream** | Continuous consumption (Kafka consumer group / websocket / AudioHook media) → filtered into JetStream (signals) and/or lakehouse (analytics); media streams route to model gateway on a low-latency path | Log/event pipeline, telephony/CTI via Genesys, ASR/TTS audio |
| **P4** | **SDK / IAM-role** | Native cloud SDK with STS-assumed short-lived roles (Vault AWS engine / IRSA, no static keys) wrapped as MCP tools | AWS EC2/Workspaces, Cost Explorer/CUR, Terraform pipeline triggers |
| **P5** | **File-based** | SFTP/SMB with vaulted key-pairs; in-network worker where needed; DLP/PII scan inline | MFT, file shares, SAP IDoc files |
| **P6** | **Ingestion sync → Enterprise Memory** | Temporal-orchestrated full/incremental/delta sync → parse → chunk → sensitivity-classify → ACL-capture → embed → upsert (citations preserved) | SharePoint, Confluence, file shares, ServiceNow KB; (bulk structured replication optionally bought: Fivetran → lakehouse) |
| — | **Special planes** (not classic connectors) | **MCP-by-URL registry** (external/vendor/marketplace MCP servers behind our policy plane) · **A2A gateway** (client/3P agents, untrusted-by-default) · **Platform-internal** (model gateway, vector store, DLP, Vault) · **RPA fallback** (orchestrator API, last resort) | 3rd-party ecosystem, iPaaS coexistence, AI/Platform rows |

---

## 2. Master Integration Table (from the register)

| Domain | System | HOW we integrate (mechanism → concrete) | Auth path | Direction | Phase | Sourcing |
|---|---|---|---|---|---|---|
| ITSM | **ServiceNow (ITSM·CMDB·Change·KB)** | **P1**: Table API + KM API → curated MCP tools; **P6**: KB incremental sync (`sys_updated_on`) into Enterprise Memory | OAuth2 client-credentials app in ServiceNow (OAuth Application User bound; Vault-held) | R/W/Action/Event | **Foundation** | Vendor-official |
| ITSM | **ServiceNow webhooks/events** | **P2**: Business Rule → outbound REST → our HMAC receiver → `conn.servicenow.*` → Temporal triage trigger; EventBridge in-region; MID server if on-prem | Same OAuth app + webhook secret | Event-in | W1 | Vendor-official |
| ERP | **SAP ECC/S4** | **P1**: OData v2/v4 (CSRF-handled) + RFC/BAPI via BTP for non-OData ops; **P5**: IDoc files; SoD tags on every write/action tool | Comm/technical user; OAuth on BTP; Vault-held; SoD-checked | R → Action | W1 read → W2/W3 act | Reuse/Build |
| ERP | **SAP PI/PO** | **P1**: monitoring API reads + resend/resume actions; **P2**: poll message status → `conn.sap_pipo.*.interface.error` | Interface/technical user (Vault) | R/Event | W1 | Reuse/Build |
| ERP | **Job scheduler (Tidal-class)** | **P1**: scheduler API; if unreachable, in-network relay agent (outbound to NATS); dependency-graph shown in approval cards | API token / agent creds in Vault | R/Action | W1 | Build (confirm vendor) |
| ERP | **MFT** | **P5**: SFTP with vaulted keys; inline PII/DLP scan; retransfer/move actions human-gated | SFTP key-pair (Vault) | R/Action | W1 | Build |
| ERP | **JD Edwards** | **P1**: AIS REST — orchestrations first (named, versioned ops), data service for allowlisted reads; DB-level CDC (buy) for analytics | AIS technical user (Vault) | R/W | W2 | Build |
| CCaaS | **Genesys Cloud CX** | **P1**: Platform API tools; **P2**: Notification websocket + EventBridge → NATS; **P3**: AudioHook/Agent Assist on low-latency media path to model gateway; tools namespaced `genesys__*` to coexist with Genesys/Pinkfish | OAuth client-credentials, role–division least-priv, CIDR-restricted | R/W/Action/Stream | W1 | Vendor-official |
| CCaaS | **Telephony/CTI/SIP** | Via Genesys (no standalone connector); consent policy module (OPA) gates media/transcript access | Through Genesys OAuth | Stream | W1 | Vendor-official |
| CCaaS | **ASR/TTS** | **P3** via model gateway (LiteLLM) — residency-pinned in-region endpoints (ZH/JA); exposed as gateway functions, not connector tools | API keys in Vault | Stream | W1 | Vendor/Build |
| Monitoring | **Monitoring & APM** | **P1**: read tools per vendor adapter; **P2**: alert webhooks (HMAC) → `conn.monitoring.*.alert.fired` → triage workflows; noise controls (dedup/severity floor/flap suppression) | Read API key (Vault) | R/Event | W1 | Broker/Build (confirm vendor; check vendor MCP on AWS Marketplace) |
| Monitoring | **Log/event pipeline** | **P3**: Kafka consumer group → filter/aggregate → JetStream signals; bulk landing to lakehouse (Fivetran, buy) | Stream creds (Vault); consumer group | Stream-in | W2 | Build + buy |
| Cloud | **AWS (EC2·Workspaces·EventBridge)** | **P4**: SDK with Vault-STS assumed roles per capability tier; **P2**: EventBridge rules → NATS; tag-allowlisted actions | IAM role/STS/IRSA — no static keys | R/W/Action | Foundation → W2/W3 | Reuse/Build |
| Cloud | **Terraform/IaC** | **P4**: pipeline-trigger pattern — agents call plan/apply of the CI pipeline (plan-hash pinned), never raw CLI; state stays in client account | Pipeline role (Vault/STS) | Action | W3 | Build |
| Cloud | **Cost/billing (CE/CUR)** | **P4**: read-only role for Cost Explorer tools; **P6-buy**: CUR → lakehouse via Fivetran | Read-only IAM role | R | W2–W3 | Vendor-official + buy |
| Endpoint | **Endpoint mgmt (Intune/SCCM-class)** | **P1**: Graph (Intune) / AdminService (SCCM) → device/patch/compliance tools; ring/canary caps enforced by OPA on fleet actions | Entra app (OAuth/cert, Vault) | R/Action | W1–W2 | Broker/Build (confirm vendor) |
| Endpoint | **MDM (46k mobile)** | **P1**: MDM API adapter after vendor confirmation; per-OS behavior matrix in evals; in-region tenant | MDM OAuth (Vault) | R/Action | W2 | Broker/Build |
| Endpoint | **Software dist/imaging** | **P1**: deploy API; staged-rollout OPA (pilot→broad), license entitlement check pre-deploy; imaging excluded initially | Service account (Vault) | Action | W2 | Build |
| Endpoint | **VDI (AWS Workspaces)** | **P4**: Workspaces toolset on the `aws` connector; session-safety check before reboot/rebuild | AWS IAM role | R/Action | W2 | Reuse/Build |
| Network | **Network mgmt/controller** | **P1**: controller API + NETCONF/SSH via Vault SSH-CA short-lived certs; read tools first; access-port-only actions; core devices excluded; break-glass outside agent scope | Device SA / cert via Vault | R/Action | W3 (last) | Build (confirm vendor) |
| Network | **Firewalls (249)** | **P1**: firewall API; narrowly scoped actions (agent-managed address-group only), diff-in-approval; core excluded | Firewall API SA (Vault) | R/Action | W3 | Build |
| Network | **NAC/SWG** | **P1**: read-only API tools | API SA scoped read (Vault) | R | W3 | Build (confirm vendor) |
| Database | **MS SQL (565)** | **P1** + Vault **database engine**: ephemeral SQL logins (TTL ≤15m), JIT for ops; allowlisted diagnostic queries only; replication (buy) separate | Vault dynamic creds; JIT | R/Action | W2 verify → W3 ops | Build (+ Fivetran for read lane) |
| Database | **Oracle (499)** | Same pattern as MSSQL (Vault dynamic Oracle users) | Vault dynamic; JIT | R/Action | W2–W3 | Build (+ Fivetran) |
| Database | **Backup tooling** | **P1**: status reads; restore-test to sandbox targets only (allowlist); live restore excluded | Backup SA (Vault) | R/Action | W2 | Build |
| Identity | **IdP/SSO (Entra-class)** | OIDC/SAML federation into Keycloak (config, not code) + minimal **P1** read tools (user/group/manager) for approver resolution; provisioning guardrail-blocked | OIDC/SAML app; read-only directory scope | R | Foundation | Vendor-official |
| Identity | **Vault/KMS** | Platform-internal (P-07 broker): K8s workload identity → Vault; engines KV/AWS/DB/PKI/SSH-CA; never agent-exposed | AppRole/workload identity | R | Foundation | Vendor-official |
| Identity | **PKI/CA** | **P1**: ACME order flow for renewals; deploy human-gated; root/CA key ops excluded | ACME account / CA API (Vault) | R/Action | W2 | Build |
| Identity | **DLP/egress** | Platform-internal (P-16): residency-pinned egress pools + inline scan on ingestion & tool outputs; cross-border block via OPA | — | Enforce | Foundation | Reuse |
| Identity | **SIEM/SOC/SOAR** | EXCLUDED — optional Control Tower audit feed-out to client SIEM; anything richer = separately scoped A2A | — | Feed-out | Excl. | Exclude |
| Identity | **IAM provisioning** | EXCLUDED — load-time guardrail; open decision on SD password split tracked | — | — | Excl. | Exclude |
| Collab | **Teams/Slack** | **P1**: Graph/Bot tools (notify, chat, MIM bridge) + **the platform approval surface**: Adaptive Card → webhook → Temporal signal; build first, it gates every human/jit approval everywhere | Entra app registration, scoped Graph perms, admin consent | R/W | W1 (Foundation in practice) | Vendor-official |
| Collab | **Email/SMTP (Graph)** | **P1**: send-scoped Graph `sendMail`; template-based, DLP-scanned; fallback channel for approvals | Graph OAuth send-scoped | W | W1 | Vendor-official |
| Knowledge | **SharePoint/Confluence/file shares** | **P6**: delta-query (SharePoint) / CQL cursor (Confluence) / in-network worker (shares) → parse → chunk → classify (MIP labels honoured) → ACL capture → embed; freshness SLO ≤15 min delta, weekly full | OAuth apps read-scope (Vault) | R | Foundation | Vendor-official |
| AI/Platform | **Model gateway / Translation / Vector store** | Platform-internal (LiteLLM residency-pinned routing; in-region ZH/JA; Enterprise Memory per-tenant isolation + query-time ABAC) | Provider keys in Vault | — | Foundation/W1 | Reuse |
| Ecosystem | **Client-owned agents** | **A2A gateway**: agent-card registry, per-agent Keycloak client, capability grants via OpenFGA tuples, untrusted-by-default | A2A tokens | Call | W2+ | Build |
| Ecosystem | **3rd-party agents/Marketplace** | **MCP-by-URL registry**: provenance-vetted external MCP servers (AWS Marketplace listings, Genesys/Pinkfish AppFoundry) behind our OPA/OpenFGA plane; pinned tool-list hash + drift alerts | Per-server OAuth/token | Call | W2+ | Broker |
| Ecosystem | **iPaaS (MuleSoft/SAP PI)** | Coexistence: consume existing iPaaS integrations as MCP (MuleSoft MCP Connector/Flex Gateway) via the registry; one-system-of-record-per-integration matrix; GxP/PRC off 3rd-party cloud | Via existing iPaaS auth | R/W | W1 | Reuse/Broker |
| Ecosystem | **RPA (legacy bridge)** | RPA orchestrator API; per-bot onboarding with "no API available" justification; human-gated; quarterly retirement review | Bot SA (Vault) | Action | W2 | Build (fallback only) |

---

## 3. Wave Plan with Client Prerequisites (what to request, from whom)

### Foundation
| Item | Prerequisite to request | Client contact (per register) |
|---|---|---|
| ServiceNow connector + KB ingestion | OAuth app (client-credentials) with OAuth Application User bound; roles `snc_platform_rest_api_access`+`itil`; instance access + rate-limit agreement | ServiceNow platform owner + AI CoE |
| Keycloak SSO | OIDC/SAML app registration; read-only directory scope | IAM/identity team (confirm IdP) |
| Teams approval surface | Entra app registration + admin consent for Graph scopes; Teams app manifest approval | M365/collab admin |
| Knowledge ingestion | OAuth read apps for SharePoint/Confluence; share-access service account; sensitivity-label mapping | Knowledge owners |
| Vault engines / DLP / egress pools | Vault namespace + engine policies; egress-pool network approvals | Security/platform team |
| AWS platform host | IAM roles per capability tier; EventBridge permissions; account boundary map | Cloud team + AWS SA |

### W1
| Item | Prerequisite | Contact |
|---|---|---|
| ServiceNow events | Business Rules / webhook subscription; EventBridge in-region; MID server decision | ServiceNow admin |
| SAP reads | Comm/technical user + communication arrangements; BTP OAuth client; SoD review of read scopes | SAP Basis/CoE |
| PI/PO | Interface user scoped to monitoring; error-semantics workshop | SAP integration team |
| Job scheduler | **Confirm vendor**; API/service account; relay-agent network approval if needed | Scheduling team |
| MFT | SFTP key-pair; PII-scan policy sign-off | MFT/file services |
| Genesys | OAuth client (least-priv role–division pairs, CIDR); EventBridge integration; AudioHook config; **PRC decision per runbook** | Genesys admin + account |
| Monitoring | **Confirm vendor(s)**; read keys; webhook targets | Monitoring/APM owner |
| Email | Send-scoped mailboxes + application access policy; SPF/DKIM | Messaging admin |
| iPaaS coexistence | Inventory of existing integrations; MuleSoft MCP availability | Integration/iPaaS team |

### W2
Endpoint mgmt + MDM (**confirm vendors**, app registrations), software distribution SA, VDI role, SAP write arrangements + SoD ruleset sign-off, JDE AIS user + orchestration backlog, DB service-login provisioning into Vault database engine (MSSQL/Oracle DBA), backup tool SA + sandbox restore targets, PKI/ACME account, telemetry stream credentials, A2A capability declarations from automation owners, RPA bot inventory + justifications, Fivetran subscription via AWS Marketplace (deployment model + MAR pricing validation).

### W3
Network controller + firewall + NAC vendor confirmations and service accounts (Vault SSH-CA onboarding, break-glass runbook), Terraform pipeline role + state-backend wiring, DB ops JIT policy sign-off (GxP overlay), SAP W3 action scope + GRC/SoD validation.

---

## 4. Critical Path & Dependencies

1. **Teams approval surface gates everything** — no W2 write anywhere ships before it (every `human`/`jit` gate depends on it). Build in Foundation.
2. **Vault engines gate every connector** — KV (SaaS), STS (AWS), Database (W2 DB), SSH-CA (W3 network). Engine enablement order mirrors the wave plan.
3. **ServiceNow is the Foundation anchor** — triage workflows (W1) need 1.1 reads + 1.2 events + monitoring 4.1 together; plan these three as one integration increment.
4. **Vendor confirmations are the biggest planning risk** — scheduler, monitoring/APM, endpoint mgmt, MDM, network, NAC are all "client-specified." Chase in Foundation; manifests are vendor-adapter-shaped so the framework work isn't blocked.
5. **PRC/residency decisions** (Genesys no-China-region; GxP data classes; in-region ZH/JA models) must close before the affected tenants onboard — they determine runtime-pool placement.
6. **Buy decisions to close early:** Fivetran (read-replication lane; deployment model + MAR cost), vendor MCP servers on AWS Marketplace (register-by-URL candidates), AgentCore Gateway evaluation (managed substrate option).
