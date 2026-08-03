# Cloud — AWS (EC2 · WorkSpaces · EventBridge)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `connectors/aws-compute`, `connectors/aws-workspaces`.

| Field | Value |
|---|---|
| Domain | Cloud |
| Connector package(s) | `aws-compute` **v0.1.0** (EC2 + EventBridge); `aws-workspaces` **v0.1.0** (VDI) |
| Plan phase | Foundation → W2/W3 |
| Sourcing | Reuse/Build |
| **Overall status** | 🟢 **Built (reference)** — R + Action + EventBridge put; STS role assume implemented; EventBridge→bus rules not wired |

## Plan says
- **HOW**: **P4** SDK with Vault-STS assumed roles per capability tier; **P2** EventBridge rules → bus; tag-allowlisted actions.
- **Auth**: IAM role/STS/IRSA — no static keys.
- **Direction**: **R / W / Action**.

## What's built (code audit)
**`aws-compute`**
| Capability | Mode | Lane |
|---|---|---|
| `list_instances` | BATCH | R |
| `get_instance` | REQUEST_RESPONSE | R |
| `list_rules` | BATCH | R (EventBridge rules) |
| `put_events` | REQUEST_RESPONSE | W/Action (emit to EventBridge bus) |

- **Auth implemented**: IAM base creds in Vault (`access_key_id`/`secret_access_key`) **+ optional `sts:AssumeRole`** (`role_arn`, `external_id`, `session_token`) → short-lived creds on the wire. `endpoint_url` for LocalStack. Real boto3 backend, injectable fake. ✅

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| R | ✓ | ✅ | instances + rules |
| W/Action | ✓ | ✅ | `put_events`; WorkSpaces power ops (see VDI record) |
| Event (P2 EventBridge→bus) | ✓ | ❌ | no rule→`cf.events.*` bridge yet |

## Gaps / deviations
1. Plan prefers **IRSA / no static keys**; impl supports STS assume but the **base credential is still a Vault-held key pair** (then assumes). Pure IRSA (pod identity, no base key) not yet the default.
2. **No EventBridge→bus P2 lane** (inbound cloud events).
3. **No tag-allowlist enforcement** on actions; no `classification`.

## Upgrade path (to production)
1. Support **IRSA / workload identity** as the base auth (drop the static base key where the platform runs in-cluster).
2. Add the **EventBridge → SQS → southbound-events** inbound lane for cloud events.
3. Enforce **tag-allowlisted actions** + approval gating on `put_events` and any future mutate ops; set `classification`.
4. LocalStack e2e already possible via `endpoint_url`; add live-account tiered-role tests.
