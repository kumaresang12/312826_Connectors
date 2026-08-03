# ServiceNow-side configuration for inbound event intake

Scripts an administrator installs **in the ServiceNow instance** to push
incidents and Event Management alerts to the client's AWS ingress. Nothing
here runs on the platform.

| File | Table | Purpose |
|---|---|---|
| `business_rule_incident.js` | `incident` | Forward incident inserts and updates |
| `business_rule_alert.js` | `em_alert` | Forward Critical/Major alerts |

## Setup

1. **Deploy the client AWS ingress** first — see
   [`deploy/client-aws/servicenow-event-intake`](../client-aws/servicenow-event-intake).
   Note its `ingress_url` output.

2. **Create the OAuth2 application registry entry** for the client's IdP
   (System OAuth ▸ Application Registry ▸ Connect to a third party OAuth
   Provider). The token's `iss` and `aud` must match the `oauth_issuer`
   and `oauth_audiences` variables the gateway was deployed with, or every
   request is rejected at the authorizer with a 401.

3. **Create a REST Message** named exactly `CF Event Intake`:
   - Endpoint: the `ingress_url` output
   - Authentication: the OAuth2 profile from step 2
   - Add an HTTP method named `post` (lowercase), verb `POST`

4. **Create the system properties**:

   | Property | Type | Default | Purpose |
   |---|---|---|---|
   | `x_cf.event_intake_enabled` | true/false | `false` | Kill switch |
   | `x_cf.alert_severity_threshold` | integer | `2` | Highest severity number forwarded |

   The kill switch exists so intake can be stopped during a storm without
   deactivating the rules and losing their configuration.

5. **Install the Business Rules**, both `async`, insert and update true.

6. **Enable** by setting `x_cf.event_intake_enabled` to `true`.

## Verifying

Update any incident, then on the platform side:

```bash
curl -X POST localhost:8093/v1/inbound/drain
```

A `delivered` count of 1 means the whole path worked. If it stays 0, work
backwards: the SQS queue depth, then the EventBridge rule's
`MatchedEvents` metric, then the gateway's access log, then the instance's
outbound HTTP log (System Logs ▸ Outbound HTTP Requests).

## Why async rules, and what follows from it

A synchronous Business Rule runs inside the user's save transaction — a
slow endpoint would make agents wait for an incident to save. Async runs
after commit, and ServiceNow retries the job if it fails.

That retry is why the platform dedupes on
`{table}:{sys_id}:{sys_updated_on}` rather than on a per-delivery id: a
retried rule sends the same record change again, and only the record's own
update stamp identifies it as the same change.

## On-premise instances

An on-prem instance that cannot reach the internet directly needs a MID
Server, and a MID Server cannot use the OAuth2 profile these rules rely
on — the two are mutually exclusive in a native outbound REST
configuration. That contradiction sits in landscape row L2 and is called
out in
[`docs/connectors/servicenow-event-intake-design.md`](../../docs/connectors/servicenow-event-intake-design.md);
it needs a client decision before an on-prem rollout.
