# ServiceNow Event Intake — Design

Design for **L2** (`integration-landscape.md` line 6, *ServiceNow webhooks /
event stream*), the one landscape row whose data flows into the platform rather
than out of it. Tracked as a real coverage gap in
[`connector-landscape-map.md`](./connector-landscape-map.md).

Status: **built**. Both incidents and Event Management alerts are in scope, as
assumed when the build was commissioned. What shipped:

| Piece | Where |
|---|---|
| `ingest_events` capability (`WEBHOOK` mode, `EVENT` classification) | `connectors/servicenow/src/cf_connector_servicenow/connector.py` |
| `southbound-events` service — queue drain, dedup, envelope, publish | `services/southbound-events/` |
| Durable seen-store + Alembic migration | `services/southbound-events/src/southbound_events/db/` |
| Client AWS ingress (API Gateway → EventBridge → SQS + DLQ + reader role) | `deploy/client-aws/servicenow-event-intake/` |
| Instance-side Business Rules for `incident` and `em_alert` | `deploy/servicenow/` |

Two things below remain genuinely open, and neither is a coding task: the
**MID-server contradiction** for on-premise instances, and the client-side
decisions in [Open decisions](#open-decisions). The Terraform has not been
`terraform validate`d — no Terraform binary was available in the build
environment.

## What the landscape mandates

The row is more prescriptive than the one-line gap entry suggests. Four cells
constrain the design, and they are the starting point rather than an
afterthought:

| Cell | Value | Consequence |
|---|---|---|
| Role in scope | Inbound events (**incident/alert** created) | Two sources, not one: `incident` table changes *and* Event Management alerts. |
| Integration mechanism | Event/Stream (webhook) | ServiceNow pushes; we do not poll. |
| Auth model | **OAuth2** | Not a shared HMAC secret. |
| Service-account & auth path | **Same OAuth app**; event/webhook subscription; **MID server if on-prem** | Reuse the L1 app registration. On-prem instances egress via MID server. |
| Residency-safe hosting | In-instance; **events via client AWS EventBridge (in-region)** | The transport is the client's own EventBridge, not a public endpoint of ours. |

The residency cell is the load-bearing one. It rules out the obvious design — a
public HTTPS receiver operated by us — and replaces it with an in-region hop
through infrastructure the client already owns. Since the platform itself is
deployed into the client's AWS account and region (L13, line 17), an event that
enters the client's EventBridge and is consumed by the platform **never leaves
the region and never traverses a network the client does not control**. That is
the property the row is buying, and it is worth more than the simplicity of a
direct webhook.

## Why this row is different from every other connector

All 35 connectors are **pull**: the platform decides when to call the target.
The plugin contract has one execution entry point, `execute()`, and the runtime
is always the caller. L2 inverts that.

It is easy to assume the platform already handles this, because it has a webhook
service. It runs the other way:

| Component | Direction | Notes |
|---|---|---|
| `northbound-webhooks` | Platform → tenant subscriber | Self-described as `"Outbound HMAC-signed webhook delivery"`. Subscriptions register where *we* POST. |
| `northbound-events` | Runtime → internal bus | `POST /v1/events/publish` is called by our own workers, not by vendors. |
| `aws-compute` `put_events` | Platform → EventBridge | We *write* to EventBridge today. Nothing reads from it. |
| `postgres-cdc` `stream_changes` | Platform → database | Closest live "event" path, still platform-initiated pull. |
| **This design** | **ServiceNow → EventBridge → platform** | **Missing.** |

> `docs/architecture/truth_table.md` line 67 books inbound webhook legs as "served by the
> northbound webhooks / events / MCP platform planes". Those planes run
> outbound. The same sentence also covers the Monitoring/APM webhook leg. Worth
> correcting alongside this work.

## Architecture

```
ServiceNow instance  (client-hosted, instance region)
  ├─ async Business Rule on incident insert/update
  └─ Event Management alert rule on em_alert
        │  POST + Authorization: Bearer <token>
        │  (via MID server when the instance is on-prem)
        ▼
CLIENT AWS ACCOUNT — IN REGION
  API Gateway  ──► EventBridge custom bus  cf-servicenow-events
   (JWT authorizer)      │
                         │  rule: source = servicenow
                         ▼
                       SQS queue (+ DLQ, FIFO optional)
                         │
                         ▼
PLATFORM (same account/region)
  southbound-events  ◄── NEW SERVICE
   1. consume from SQS via IAM assume-role
   2. dedup on the deterministic event id (durable SeenStore)
   3. dispatch: servicenow / ingest_events, input={"body": …}
        │
        ▼
  connector plan() → execute() → normalised records
        │
        ▼
  EventEnvelope → cf.events.{tenant}.servicenow
        ├─► northbound-webhooks → tenant subscriber URLs   (exists)
        └─► Temporal / agent triggers                      (exists)
```

Two boundaries worth naming. Everything above the SQS queue is **client AWS
infrastructure** — API Gateway, the bus, the rule, the queue. It is Terraform,
not Python, and it is deployed into the client's account. Everything below is
platform code. That split matters for planning: the first half needs the
client's cloud team, and the landscape already assigns L2's contact as the
ServiceNow admin, so a second owner has to be added to that row.

ServiceNow is **not** an EventBridge partner event source — `PutPartnerEvents`
requires the SaaS vendor to onboard with AWS, and ServiceNow has not. So a
customer-side ingress is mandatory, not a design preference. API Gateway
supports a direct AWS-service integration to EventBridge, so no Lambda is
required in the happy path; a Lambda is only worth adding if the payload needs
reshaping before it hits the bus.

## Authentication

The landscape says OAuth2, same OAuth app. That resolves cleanly for a
cloud-hosted instance and **runs into a documented ServiceNow limitation for an
on-prem one**.

### Cloud instance (direct egress)

ServiceNow's outbound REST supports an OAuth 2.0 provider + profile natively.
The Business Rule's REST Message is configured with that profile; ServiceNow
fetches a client-credentials token and presents `Authorization: Bearer …`. API
Gateway validates it with a JWT authorizer against the client's IdP (L26,
line 30 — Entra or whichever IdP is confirmed).

"Same OAuth app" is the right instinct for a different reason than it first
appears. The L1 app registration is an OAuth app *inside ServiceNow* that lets
**us call them**. Presenting a token **to us** is the opposite direction and
strictly needs a client-credentials identity at the client's IdP. What "same
app" should mean in practice is *one app registration to govern, review, and
revoke*, not two — confirm with the client's IAM team whether their existing
registration can carry both grants, because the alternative is a second identity
that the landscape did not budget for.

### On-prem instance (MID server) — the conflict

ServiceNow's own documentation states plainly:

> OAuth 2.0 can be used only with messages that are not configured to use a MID
> Server. You cannot send OAuth 2.0 authenticated messages through a MID Server.

The same page also rules out AWS SigV4 for `RESTMessageV2`, which independently
kills any idea of the instance calling EventBridge `PutEvents` directly.

So the row's two requirements — "OAuth2" and "MID server if on-prem" — are
**mutually exclusive under native configuration**. This is a genuine
contradiction in the landscape, not an implementation detail, and it needs a
decision before build. Three ways out:

1. **Xanadu+ "Connect to Auth Server via MID Server."** Newer releases add this
   option on OAuth credentials. It is the sanctioned path, but community reports
   describe it as fragile and sensitive to unresolved MID server issues. Depends
   on the client's instance version — confirm it first, since it decides the
   other two options away.
2. **Scripted token handling.** Fetch the token through the MID server with an
   explicit `RESTMessageV2` call, cache it, and set the `Authorization` header
   by hand on the event call. Works on any version; it is custom code in the
   client's instance that someone must own and that silently breaks when the
   token endpoint changes.
3. **HMAC instead of OAuth for the on-prem case.** Signature in a header,
   verified at the edge, no token round trip and no MID server restriction.
   Deviates from the row's stated auth model, so it needs sign-off.

Recommendation: confirm the instance version first. If Xanadu+, take option 1
and keep the row's OAuth2 intent intact. If not, option 3 is more robust than
option 2 — hand-rolled token caching inside a Business Rule is a poor place for
credential logic.

### If HMAC is chosen — one encoding trap

Worth recording because it costs an afternoon to discover. ServiceNow's
`CertificateEncryption.generateMac(key, algorithm, data)` **returns base64** and
expects the **key base64-encoded**. The platform's existing scheme in
`services/northbound-webhooks/src/northbound_webhooks/signing.py` is hex.
Producing hex inside ServiceNow means base64-decoding to bytes and re-encoding,
but `atob()` does not exist in server-side scripting and `gs.base64Decode()` is
widely reported not to round-trip binary faithfully.

Do not force hex on the sender. Add a `v1b64=` variant to the existing scheme —
same secret, same canonical `timestamp.body` message, same replay window, only
the digest encoding differs. The signing module already reserves this: the `v1=`
prefix exists so schemes can rotate, and verifiers must parse the prefix and
reject unknown ones.

## Deduplication and ordering

The landscape names the risk for this row precisely: *"Event volume;
ordering/idempotency."* Both need answers, and the EventBridge path does not
solve either for free — EventBridge and SQS standard queues are at-least-once
and unordered.

**Dedup key: `{table}:{sys_id}:{sys_updated_on}`**, set by the sender and
carried as an event attribute. The reasoning:

- `sys_id` alone is wrong — it is stable across every update to a record, so the
  second and third state change of one incident would be swallowed as
  duplicates.
- A UUID minted in the Business Rule is also wrong — a re-driven rule mints a
  fresh one, so the retry it exists to collapse sails through.
- `sys_id` + `sys_updated_on` is deterministic per version of a record: a real
  update changes it, a retry does not.

The shipped key is tenant-scoped as well —
`{tenant}:{table}:{sys_id}:{sys_updated_on}` — because two tenants' instances
can issue the same `sys_id`, and without the prefix one tenant's event would
suppress another's.

**The store is durable.** `SqlSeenStore`
(`services/southbound-events/src/southbound_events/db/store.py`) backs the same
`SeenStore` protocol with a Postgres/SQLite unique index, so a retry arriving
after a pod restart is still recognised. The dedup key is the primary key,
which makes `remember` idempotent under a concurrent second writer without a
check-then-insert race. Rows are retired by `prune(older_than=...)` on a
retention window (default 14 days) rather than evicted by capacity — the window
has to outlast the longest plausible redelivery, including a DLQ message
replayed by hand days later, not merely the visibility timeout.

**Ordering of side effects.** Deliver → remember → ack, in that order.
Remembering first would suppress the retry of a failed delivery; acking first
would let the queue forget it. Both turn a recoverable failure into silent
loss, so the implementation accepts duplicates (which dedup absorbs) to rule
loss out.

**Ordering.** `EventEnvelope.partition_key` is `tenant:connection`, which keeps
one connection's events on one partition downstream. That does not make the
*upstream* ordered: async Business Rules do not guarantee send order, and a
standard SQS queue will reorder under redrive. Two options — an SQS FIFO queue
with `sys_id` as the message group id (per-record order, lower throughput), or
accept unordered arrival and require consumers to sort on `sys_updated_on`.
Recommend the latter unless a downstream consumer genuinely needs strict order,
since FIFO throughput limits interact badly with the unknown volume.

## Reaching the connector

*Exists:* `libs/cf-core/src/cf_core/capability.py` already defines
`CapabilityMode.WEBHOOK` ("push from the target; runtime hosts an inbound edge")
and `Classification.EVENT` ("inbound; no gate — dedup + HMAC verify at the
edge"). The `rest-webhook` CLI template generates the shape: `plan()` reads
`input["body"]` into a partition bound, `execute()` yields it. Before this work
no connector used either; `servicenow` is now the first.

The capability as shipped:

```python
Capability(
    name="ingest_events",
    display_name="Ingest instance events",
    description=(
        "Inbound lane: normalises incident changes and Event "
        "Management alerts pushed from the instance into a "
        "common event shape. Payloads arrive via the client's "
        "in-region AWS ingress, so this lane calls nothing and "
        "needs no outbound credentials."
    ),
    mode=CapabilityMode.WEBHOOK,
    classification=Classification.EVENT,
    traits=frozenset(),
)
```

Incidents and alerts are different subsystems with different field names —
`priority` versus `severity`, `short_description` versus `description` — so
normalisation folds both onto one `severity` and one `short_description`, tags
the record with `event_kind`, and keeps the untouched original under `raw` for
consumers that need the difference.

Running the connector per event is a real choice, since a pass-through echo adds
little. It is still right: normalisation from raw ServiceNow field names to a
stable event shape belongs beside the polling capabilities that already map
those tables, and routing through a run keeps policy, DLP, residency, audit, and
DLQ uniform with every other capability. For volume, dispatch **one run per
batch drained from SQS** rather than per message.

This lifts `servicenow` from `R` to `R / Event`, closing the event half of the
L1 delta. Ticket create/update (`W`) and action execution stay open.

## Credential model

The EventBridge path is significantly better here than a direct webhook would
have been, and it is worth being explicit about why.

| | Direct webhook to us | **Landscape's EventBridge path** |
|---|---|---|
| Platform-side credential | New shared HMAC secret, held by both parties | **AWS IAM role — the pattern `s3` / `aws-compute` already use** |
| Rotation | Two-sided, non-atomic, needs dual-secret support | STS, short-lived, no shared static secret |
| Public exposure | An internet-facing endpoint we operate | None; the only public surface is the client's API Gateway |

So the platform side needs **no new credential shape**: consuming the queue is
`sts:AssumeRole` into a role with `sqs:ReceiveMessage` / `DeleteMessage`, exactly
the base-keys-plus-`role_arn` model documented for the AWS connectors in
[`connector_credentials.md`](./connector_credentials.md). The client side holds
the OAuth client credentials for the ServiceNow → API Gateway leg, which is
their IdP's concern rather than a connection credential of ours.

Only if the HMAC fallback is chosen does a `signing_secret` enter the picture,
and then it needs current-plus-previous acceptance, because the two sides cannot
be rotated atomically.

## What shipped

1. **Client AWS ingress** — `deploy/client-aws/servicenow-event-intake/`.
   API Gateway with a JWT authorizer → custom EventBridge bus → rule filtering
   to `incident` + `em_alert` → SQS with a DLQ redrive policy, plus the
   cross-account reader role (external-id guarded). No Lambda: API Gateway
   integrates with EventBridge directly. **Not `terraform validate`d** — no
   Terraform binary in the build environment.
2. **Durable `SeenStore`** — `southbound_events/db/`, with an Alembic migration
   and a test asserting the migration and the ORM agree.
3. **`southbound-events` service** — SQS consumer, dedup, envelope, publish.
   Follows the `northbound-events` layout, with `create_app()` taking its
   collaborators as arguments so tests wire fakes without env vars. It refuses
   to boot without a tenant and connection id, because inbound events carry no
   attribution we are willing to trust and discovering that at the first real
   event is worse than failing at startup.
4. **`ingest_events` capability** on `servicenow`, normalising incidents and
   alerts into one shape. It sits above the auth call in `execute()`: the lane
   fetches nothing, so event intake must not fail because an unrelated OAuth
   secret is unreachable.
5. **ServiceNow configuration** — `deploy/servicenow/`, one async Business Rule
   per table plus a kill-switch property and a severity threshold for alerts.
6. **Local deployment** — `southbound-events` (+ its one-shot migrate) in
   `deploy/local/docker-compose.yaml` on port 8093, Postgres-backed dedup,
   publishing to `northbound-events`. `CF_SOUTHBOUND_QUEUE_URL` is left unset
   so the local process uses an in-memory source; there is no fake SQS.
7. **Docs** — L2 moved out of the gap list in `connector-landscape-map.md`.

Steps 1–4 are testable without a live instance: the ingress with `curl`, the
consumer with a seeded queue or `POST /v1/inbound/replay`. The local stack
exercises intake end to end — replay an incident, get `delivered: 1` and a
`202` at `northbound-events`; replay it again, get `duplicates: 1`, and still
do so after the container is rebuilt.

### Choices worth revisiting

- **Events from an unlisted table are dropped, not failed.** Failing the batch
  would let one misconfigured Business Rule dead-letter good events behind it.
  The drop count is reported in the plan hints so it is visible rather than
  silent, but a metric would be better than a hint.
- **One queue per connection, so one process per connection.** Simple and
  keeps attribution unambiguous; it will not scale to many tenants without a
  multiplexing story.
- **`truth_table.md` line 67 is still wrong.** It claims inbound webhooks are
  served by `northbound-webhooks` / `northbound-events`; both are outbound.
  Left alone here rather than edited in passing.

## Open decisions

- **The OAuth2 / MID server conflict.** Blocking for on-prem. Needs the
  instance version and the client's appetite for option 1, 2, or 3 above.
- **Is the instance cloud or on-prem?** Decides the above, and the landscape
  hedges with "if on-prem" rather than stating it.
- **Does the existing OAuth app registration cover the inbound direction**, or
  does the IdM team need a second client-credentials identity? "Same OAuth app"
  assumes it does.
- **Event Management scope.** Alerts are named in the row alongside incidents,
  but they are a separate trigger with a different payload and a different
  configuration surface. Confirm both are W1 rather than assuming.
- **Volume.** Unknown, and it decides SQS standard vs FIFO, batch sizes, and
  whether the connector-per-batch dispatch holds up.
- **Delivery-failure visibility.** A failed REST call is logged in ServiceNow's
  system log, which our operators cannot see. The SQS DLQ catches failures after
  the bus, but nothing catches an event that never left the instance. Consider a
  reconciliation sweep against the existing `list_incidents` poll — silent
  inbound failure is the hardest mode to notice.
