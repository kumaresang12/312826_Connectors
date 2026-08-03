# ServiceNow event intake — client AWS ingress

Terraform for the inbound edge, deployed **in the client's AWS account,
in the client's region**. This is not platform infrastructure.

## Why the edge is here and not on the platform

The obvious design is a platform HTTPS endpoint that ServiceNow POSTs to,
with an HMAC signature. Landscape row L2 rules it out: inbound events must
travel "via client AWS EventBridge (in-region)". Putting the edge in the
client's account buys two things that a platform receiver cannot:

- **Residency is structural.** Event data is on the client's own bus
  before anything crosses a region or account boundary. It is a property
  of the topology, not a policy we promise to enforce.
- **The platform holds no ServiceNow credential** in this direction.
  ServiceNow authenticates to the client's gateway with a token from the
  client's IdP; the platform assumes a read-only role to drain one queue.
  The client can revoke us without a rotation on our side.

```
ServiceNow ──POST(OAuth2 bearer)──► API Gateway (JWT authorizer)
                                         │
                                         ▼
                                 EventBridge custom bus
                                         │  rule: incident + em_alert
                                         ▼
                                     SQS queue ──► DLQ (redrive)
                                         │
                                         ▼
                     platform assumes cf_reader role, drains queue
```

There is no Lambda. API Gateway integrates with EventBridge directly, so
there is no function to own, patch, or pay for.

## Usage

```hcl
module "snow_event_intake" {
  source = "./deploy/client-aws/servicenow-event-intake"

  name_prefix = "acme"

  oauth_issuer    = "https://login.acme.example/oauth2/default"
  oauth_audiences = ["cf-event-intake"]

  platform_principal_arn = "arn:aws:iam::927382858966:role/cf-southbound-events"
  platform_external_id   = var.cf_external_id

  tags = { Owner = "platform-team" }
}
```

No provider block is declared; apply with the client's own provider and
backend configuration.

## Wiring the two sides together

| Output | Goes to |
|---|---|
| `ingress_url` | ServiceNow REST Message endpoint |
| `queue_url` | `CF_SOUTHBOUND_QUEUE_URL` on the platform consumer |
| `reader_role_arn` | `CF_SOUTHBOUND_ROLE_ARN` on the platform consumer |
| `dlq_url` | Alarm on its depth |

Then follow [`deploy/servicenow`](../../servicenow) for the instance-side
Business Rules.

## Things worth getting right

**`visibility_timeout_seconds` must exceed the consumer's worst-case
batch time.** Set too low, a slow batch is redelivered while it is still
being processed. The consumer's dedup absorbs the duplicate, but only by
doing the work twice.

**`event_tables` must match the connection's `event_tables` config.** The
connector drops events from tables outside its own allowlist, so widening
one without the other silently discards events.

**Throttling is the bill's only ceiling.** A bulk update touching
thousands of incidents fires the Business Rule for every one of them.

**Alarm on DLQ depth, not just queue depth.** A poison event fails
quietly: the main queue drains normally while the DLQ fills.
