# Integration Landscape — Conformance Truth Table

Audit of every **connector-buildable** row in [`integration-landscape.md`](../connectors/integration-landscape.md)
against what actually shipped. For each connector we score three dimensions:

- **Integration mechanism** — did the connector use the prescribed transport?
- **Auth model** — did the connector implement one of the prescribed auth models?
- **Data direction** — does the connector support the prescribed R / W / Action / Event / Stream set?

**Legend:** `Y` = followed the landscape spec · `N` = deviated (see footnote).
Superscripts link to the notes under the table.

| Domain | System / Tool | Integration mechanism | Auth model | Data direction |
|---|---|:---:|:---:|:---:|
| ITSM / Workflow | ServiceNow (ITSM · CMDB · Change · KB) | Y | Y | Y |
| ERP | SAP (ECC / S/4HANA) | N¹ | Y | Y |
| ERP | SAP PI/PO (interfaces) | Y | Y | Y |
| ERP | Job scheduler (Tidal) | Y | Y | Y |
| ERP | Managed file transfer (MFT) | Y | Y | Y |
| ERP | JD Edwards (JDE) | Y | Y | Y |
| Service Desk / CCaaS | Genesys Cloud CX | N² | Y | N³ |
| Monitoring / Observability | Monitoring & APM tooling | Y | Y | Y |
| Monitoring / Observability | Log / event pipeline | N⁴ | Y | N⁵ |
| Cloud / Infra | AWS (EC2 · EventBridge) | Y | Y | Y |
| Cloud / Infra | Terraform / IaC + state backend | N⁶ | Y | Y |
| Cloud / Infra | Cloud cost / billing (Cost Explorer/CUR) | Y | Y | Y |
| Endpoint / EUC | Endpoint management (Intune-class) | Y | Y | Y |
| Endpoint / EUC | MDM (mobile) | Y | Y | Y |
| Endpoint / EUC | Software distribution / imaging | Y | Y | Y |
| Endpoint / EUC | VDI (AWS Workspaces) | Y | Y | Y |
| Network | Network management / controller | N⁷ | Y | Y |
| Network | Firewall / secure access | Y | Y | Y |
| Network | NAC / secure web gateway | Y | Y | Y |
| Database | MS SQL Server | Y | Y | N⁸ |
| Database | Oracle | Y | Y | N⁹ |
| Database | Backup tooling | Y | Y | Y |
| Identity / Security | Identity provider / SSO (Entra ID) | N¹⁰ | Y | Y |
| Identity / Security | PKI / Certificate Authority | N¹¹ | Y | Y |
| Collaboration | Microsoft Teams | Y | Y | Y |
| Collaboration | Slack | Y | Y | Y |
| Collaboration | Email / SMTP (Graph) | Y | N¹² | Y |
| Knowledge | SharePoint | Y | Y | Y |
| Knowledge | Confluence | Y | N¹³ | Y |
| Ecosystem / 3rd-party | iPaaS / middleware (MuleSoft) | Y | Y | Y |
| Ecosystem / 3rd-party | RPA platform (legacy bridge) | Y | Y | Y |

## Notes (the `N` cells — what to follow back on)

1. **SAP mechanism** — landscape = `RFC/BAPI/OData + File (IDoc)`. Shipped **OData v2 only** (entity reads + create with X-CSRF handshake). RFC/BAPI and IDoc file transport not built.
2. **Genesys mechanism** — landscape = `Platform API + EventBridge + Open Messaging + AudioHook + Agent Assist`. Shipped the **Platform API subset** only; real-time voice / streaming surfaces (AudioHook, Open Messaging, Notifications) not built.
3. **Genesys data direction** — landscape = `R / W / Action / Stream`. Shipped `R / W / Action`; the **Stream** direction (real-time media/events) is not delivered.
4. **Log pipeline mechanism** — landscape = `Event/Stream (Kafka/EventBridge)`. Shipped a **poll-based, time-windowed BATCH search** to fit the 9-method plugin contract deterministically. A true STREAM mode can graduate later.
5. **Log pipeline data direction** — landscape = `Stream-in`. Delivered as **batch reads** (pull), not a live stream consumer.
6. **Terraform mechanism** — landscape = `CLI/API + state backend`. Shipped the **REST control-API** path (workspaces / runs / bounded create_run); direct CLI invocation and remote-state manipulation are not modeled. Destroy runs are rejected by guardrail.
7. **Network controller mechanism** — landscape = `API / NETCONF / SSH`. Shipped **REST API only**; NETCONF and SSH transports not built. (Highest blast radius; the single action is tightly bounded.)
8. **MS SQL data direction** — landscape = `R / Action` (verify → ops). Shipped **read-only** (`query` / `list_tables` with a read-only guardrail); the write/ops **Action** lane is deferred to W3.
9. **Oracle data direction** — landscape = `R / Action`. Same as MS SQL: **read-only** shipped; Action lane deferred to W3.
10. **Entra ID mechanism** — landscape = `OIDC/SAML/SCIM`. The connector reads identity context via **Microsoft Graph REST** (not the OIDC/SAML/SCIM protocols directly). Console SSO is served by **Keycloak**, and SCIM provisioning is explicitly out of scope.
11. **PKI / CA mechanism** — landscape = `ACME / API`. Shipped a **REST management facade** (EJBCA / step-ca / Venafi / ACME-proxy); the raw ACME account-key protocol client is not implemented.
12. **Email / SMTP auth** — landscape = `OAuth` (Graph/SMTP). Shipped **classic SMTP auth** (username + Vault password); OAuth / XOAUTH2 send is a follow-up.
13. **Confluence auth** — landscape = `OAuth`. Shipped **Basic auth** (email + API token) — Atlassian's standard app-integration model for Confluence Cloud — rather than 3LO OAuth.

## Scope caveats (still scored `Y`)

These are deliberate design choices that do **not** count as deviations, but are worth knowing:

- **Inbound event / webhook / `→ MCP` legs** (ServiceNow Event Mgmt, Monitoring/APM webhook, etc.) are served by the northbound webhooks / events / MCP **platform planes**, not the connector plugin.
- **Alternate auth modes** listed with `/` (e.g. ServiceNow mTLS, Intune / network-controller **certificate** auth) were not built — only the primary OAuth / API-key / creds path.
- **Agent footprints** (Tidal on-box agent, MS SQL agent) were intentionally not used; the API / JDBC path was built instead.
- **Imaging-reflash** in software distribution is deliberately guard-railed out; only package deployment is exposed.
- **AWS** rows use **STS assume-role** with no static keys on the wire — matching the `IAM role / STS` model exactly.
