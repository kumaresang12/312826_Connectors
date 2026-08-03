# Connector → Integration Landscape Map

Maps every connector package in `connectors/` to the row it serves in
[`integration-landscape.md`](./integration-landscape.md).

Every fact below is taken from the connector's own manifest and client code
(`connectors/<pkg>/src/<pkg>/connector.py`) rather than from intent: the
capability list gives the data direction, the `type: "secret"` config fields
plus their siblings give the auth model, and the HTTP/SDK library in use gives
the integration mechanism. Where a connector is narrower than the landscape row
it serves, that is recorded in [Deltas](#deltas-connector-narrower-than-the-row)
rather than smoothed over.

One row (**L2**) is served by a connector capability *plus* a platform service
rather than by a connector alone, because its transport is inbound and lives in
the client's AWS account. It is listed with both, since neither half covers the
row on its own.

**`L#` refers to the Nth data row of `integration-landscape.md`**, counting from
the ServiceNow row as L1. The **Line** column gives that row's actual line number
in the file, so you can jump straight to it.

The two are a fixed offset apart — data rows occupy lines 5–45, so
**line = L# + 4**. That formula also resolves the bare `L#` references in the
sections below, which are left un-numbered to keep the prose readable. Neither
index is stable: `integration-landscape.md` has no row IDs, so inserting a row
shifts every `L#` and line number beneath it. Re-derive both after editing that
file.

## Data-direction legend

Same vocabulary as the landscape file, derived from each capability:

| Token | Meaning | Capability shape |
|---|---|---|
| **R** | Read | `list_*`, `get_*`, `query*`, `search_*`, `stat_*`, `sync_*` |
| **W** | Write | Creates or sends a record: `post_message`, `send_email`, `create_entity`, `put_file`, `submit_form` |
| **Action** | State change on the target system | `reboot_*`, `set_*`, `deploy_*`, `rerun_*`, `trigger_*`, `renew_*` |
| **Event-out** | Publishes an event | `put_events` |
| **Event-in** | Accepts events the vendor pushed | `ingest_events` (`WEBHOOK` mode, `EVENT` classification) |
| **Stream-in** | Continuous inbound feed | `stream_changes` (CDC) |

## The map

| Connector | Role in scope | Integration mechanism | Auth model | Data direction | Landscape row | Line |
|---|---|---|---|---|---|---|
| `servicenow` | System of record for tickets, CIs, change, knowledge | REST — Table API + KB, incremental sync | OAuth2 client-credentials **or** basic, selected by `auth_mode` | R | **L1** ServiceNow (ITSM · CMDB · Change · KB) | 5 |
| `servicenow` (`ingest_events`) + `southbound-events` | Inbound incident and Event Management alert events | Instance Business Rules → **client's** API Gateway → EventBridge → SQS; platform drains the queue | OAuth2 at the client's gateway (their IdP); platform assumes an IAM role to read the queue | Event-in | **L2** ServiceNow webhooks / event stream | 6 |
| `sap` | ERP entity read plus record creation | REST — OData service path, `sap_client` scoped | Technical user (basic) over TLS | R / W | **L3** SAP (ECC / S/4HANA) | 7 |
| `sap-pi` | Interface monitoring and message reprocess | REST — message + reprocess endpoints | Technical user (basic) | R / Action | **L4** SAP PI/PO (interfaces) | 8 |
| `tidal-scheduler` | Batch job monitoring and restart | REST — jobs + jobruns endpoints | Service account (basic) | R / Action | **L5** Job scheduler (Tidal) | 9 |
| `mft` | File-based job handling | **SFTP** (paramiko), rooted at `root_path` | Key-pair **or** password, selected by `auth_method` | R / W / Action | **L6** Managed file transfer | 10 |
| `jde` | ERP operations via AIS | REST — AIS token, dataservice + formservice | AIS token from user/password + `device_name` | R / W | **L7** JD Edwards | 11 |
| `genesys` | Omnichannel contact platform ops | REST — Platform API, separate login host | OAuth2 client-credentials | R / Action | **L8** Genesys Cloud CX | 12 |
| `monitoring-apm` | Alerts and telemetry for triage | REST — alerts, monitors, metrics | Two API keys (`api_key` + `app_key`), custom headers | R / Action | **L11** Monitoring & APM | 15 |
| `log-pipeline` | Telemetry search for reliability | REST — search + sources | API key header | R | **L12** Log / event pipeline | 16 |
| `aws-compute` | Platform host and infra operations | **AWS SDK** (boto3 in a worker thread) — EC2 + EventBridge | Base keys → `sts:AssumeRole`, optional `external_id` | R / Event-out | **L13** AWS (EC2 · Workspaces · EventBridge) | 17 |
| `terraform` | Provisioning and redeploy | REST — workspaces + runs | API key header | R / Action | **L14** Terraform / IaC | 18 |
| `aws-cost` | FinOps metering and advisories | **AWS SDK** (boto3) — Cost Explorer | Base keys → `sts:AssumeRole`, optional `external_id` | R | **L15** Cloud cost / billing | 19 |
| `intune` | Device, patch, software, compliance | REST — Microsoft Graph | Entra OAuth2 client-credentials (`tenant_id` + secret) | R / Action | **L16** Endpoint management | 20 |
| `mdm` | Mobile estate management | REST — devices + command endpoints | OAuth2 client-credentials with `scope` | R / Action | **L17** MDM (mobile) | 21 |
| `software-dist` | Package distribution and imaging | REST — packages + deployments | API key header | R / Action | **L18** Software distribution / imaging | 22 |
| `aws-workspaces` | VDI estate operations | **AWS SDK** (boto3) — WorkSpaces, `directory_id` scoped | Base keys → `sts:AssumeRole`, optional `external_id` | R / Action | **L19** VDI (AWS Workspaces) · also L13 | 23 · 17 |
| `network-controller` | Switches, routers, APs | REST — devices + interfaces | API key header | R / Action | **L20** Network management / controller | 24 |
| `firewall` | Firewall rule and object ops | REST — rules + objects | API key header | R / Action | **L21** Firewall / secure access | 25 |
| `nac-swg` | Access-enforcement visibility | REST — policies + endpoints | API key header | R | **L22** NAC / secure web gateway | 26 |
| `mssql` | DB verify → ops | **ODBC / T-SQL** (pyodbc), `encrypt` toggle | SQL login (username/password) | R | **L23** MS SQL Server | 27 |
| `oracle` | DB verify → ops | **Oracle client** (oracledb), `service_name` | Oracle schema login | R | **L24** Oracle | 28 |
| `backup` | Backup verify and restore test | REST — jobs, restore points, restore tests | API key header | R / Action | **L25** Backup tooling | 29 |
| `entra-id` | Identity context (read only) | REST — Microsoft Graph, `user_select` projection | Entra OAuth2 client-credentials | R | **L26** Identity provider / SSO | 30 |
| `pki-acme` | Certificate issue and renewal | REST — certificates endpoint | API key header | R / Action | **L28** PKI / Certificate Authority | 32 |
| `microsoft-teams` | Notifications, approvals, MIM bridge | REST — Microsoft Graph teams/channels | Entra OAuth2 client-credentials | R / W | **L32** Microsoft Teams / Slack | 36 |
| `slack` | Notifications and approvals | REST — Slack Web API | Bot token (bearer) | R / W | **L32** Microsoft Teams / Slack | 36 |
| `email-smtp` | Comms and notifications | **SMTP** (smtplib), STARTTLS or implicit SSL | SMTP username/password | W | **L33** Email / SMTP | 37 |
| `sharepoint` | Corpus ingestion into Enterprise Memory | REST — Microsoft Graph drive/site, delta sync | Entra OAuth2 client-credentials | R | **L34** Knowledge sources | 38 |
| `confluence` | Corpus ingestion into Enterprise Memory | REST — Confluence Cloud pages/spaces | API token (email + token) | R | **L34** Knowledge sources | 38 |
| `mulesoft` | Existing client integration layer | REST — applications, APIs, flow trigger | OAuth2 client-credentials | R / Action | **L40** iPaaS / middleware | 44 |
| `rpa` | No-API / legacy systems bridge | REST — processes + jobs | OAuth2 client-credentials with `scope` | R / Action | **L41** RPA platform | 45 |

### Connectors with no landscape row

Four packages exist in the repo without a corresponding row. They are reference
and demo implementations of the platform's contract lanes rather than
client-scope integrations, so their absence from the landscape is expected — but
they should not be counted as scope coverage.

| Connector | Role | Mechanism | Auth model | Data direction | Nearest row |
|---|---|---|---|---|---|
| `s3` | Object listing and batch sync; the resumable-batch reference | **AWS SDK** (boto3) — ListObjectsV2 with checkpointing | Base keys → `sts:AssumeRole`, optional `external_id` | R | Adjacent to **L6** (file handling) and **L13** (AWS); no dedicated row |
| `postgres-cdc` | The streaming/CDC reference lane | **Postgres logical replication** (psycopg), slot + publication | Password, `vault_dynamic` auth profile (short-lived credentials) | Stream-in | Adjacent to **L12** (stream-in); no dedicated row |
| `github` | API-tool reference lane | REST — issues, PRs, commits | PAT (bearer) | R | None — developer tooling is outside the landscape |
| `salesforce-orders` | Minimal sample connector | REST — orders | OAuth2 bearer token | R | None |

### Landscape rows with no connector

Nine rows have no connector package, in three distinct categories. Only the
first category is a build gap.

**Not yet built (real coverage gaps):**

- **L9** — Telephony / CTI / SIP. Landscape routes this *via* Genesys, so it may
  be satisfied by `genesys` plus SIP configuration rather than its own package.
- **L10** — ASR / TTS (speech). Routed through the model gateway.

**Platform-native — delivered by the platform, not by a connector:**

- **L27** Secrets vault / KMS — this is the credential broker itself (`vault://`
  references resolved per run).
- **L29** DLP / egress control — enforced in-platform.
- **L35** Model gateway, **L36** Translation models, **L37** Vector / polystore
  (Enterprise Memory) — all platform-internal.

**Explicitly out of scope in the landscape:**

- **L30** SIEM / SOC / SOAR — feed-out / A2A only.
- **L31** IAM provisioning tooling — excluded, enforced by guardrail.
- **L38** Client-owned agents and **L39** Third-party agents / Marketplace —
  reached over A2A/MCP, not as connector packages.

## Deltas: connector narrower than the row

Where the shipped capability set does not yet reach the landscape's target
direction. This is the list to work from when planning wave scope.

| Row | Landscape target | Connector today | Missing |
|---|---|---|---|
| **L1** ServiceNow | R / W / Action / Event | R / Event-in | Ticket create/update (W) and action execution. Event intake now ships as `ingest_events` + `southbound-events` (L2) |
| **L23** MS SQL · **L24** Oracle | R / Action | R | Operational actions; today both are query + list only, consistent with the row's own "verify → ops" phasing |
| **L3** SAP | R → Action | R / W | The Action lane (W2/W3) is not yet present |

## Auth patterns in use

Seven distinct patterns cover all 35 connectors, which is worth knowing when
provisioning service accounts:

- **OAuth2 client-credentials** (10) — the Microsoft Graph family (`entra-id`,
  `intune`, `sharepoint`, `microsoft-teams`) plus `genesys`, `mdm`, `mulesoft`,
  `rpa`, `salesforce-orders`, and `servicenow` in its OAuth mode.
- **API key in a configurable header** (9) — `backup`, `firewall`,
  `log-pipeline`, `monitoring-apm` (two keys), `nac-swg`, `network-controller`,
  `pki-acme`, `software-dist`, `terraform`. Header name and prefix are config,
  not hardcoded.
- **AWS STS assume-role** (4) — `aws-compute`, `aws-cost`, `aws-workspaces`,
  `s3`. Base keys exist only to call `sts:AssumeRole`; with `role_arn` unset they
  are used directly, which is the fallback path, not the intent.
- **Username / password against a technical account** (7) — `sap`, `sap-pi`,
  `jde`, `tidal-scheduler`, `mssql`, `oracle`, `email-smtp`.
- **Long-lived token** (3) — `github` (PAT), `slack` (bot token), `confluence`
  (email + API token).
- **SFTP key-pair or password** (1) — `mft`, chosen per connection via
  `auth_method`.
- **Vault dynamic credentials** (1) — `postgres-cdc`, the only connector using
  the `vault_dynamic` auth profile rather than a static stored secret.

Every credential field is declared `type: "secret"` in its manifest, so all of
them resolve from `vault://` references at run time and none are stored in the
connection config.

**The L2 event lane is the one exception, and deliberately so.** It holds no
vendor credential at all: ServiceNow authenticates to the *client's* API
Gateway with a token from the *client's* IdP, and the platform reaches the
resulting queue by assuming an IAM role in the client's account — the same
`sts:AssumeRole` pattern as the four AWS connectors, applied to SQS. Nothing to
store, nothing to rotate, and the client can revoke platform access without
touching a secret of ours. The `ingest_events` capability needs no outbound
credentials either, because it fetches nothing.
