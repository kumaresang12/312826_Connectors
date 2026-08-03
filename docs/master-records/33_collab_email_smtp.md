# Collab — Email / SMTP (Graph)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/email-smtp/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Collab |
| Connector package | `email-smtp` **v0.1.0** |
| Plan phase | W1 |
| Sourcing | Vendor-official |
| **Overall status** | 🟡 **Partial** — send-only built via SMTP; plan specifies Graph `sendMail` + DLP scan (not implemented) |

## Plan says
- **HOW**: **P1** send-scoped Graph `sendMail`; template-based, DLP-scanned; fallback channel for approvals.
- **Auth**: Graph OAuth send-scoped.
- **Direction**: **W**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `send_email` | REQUEST_RESPONSE | W (outbound) |

- **Auth implemented**: **SMTP** username + Vault `password`; STARTTLS (587) or implicit TLS (465). Injectable `SMTPTransport` (stdlib `smtplib`). ❌ **not Graph OAuth**.
- **Ingestion**: none (send-only). **Tests**: 1 file (~28 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| W (send) | ✓ | ✅ (via SMTP, not Graph) |

## Gaps / deviations
1. **Transport differs** — plan wants Graph `sendMail` (send-scoped OAuth); built is classic SMTP. Functionally sends mail, but not the Graph path or scope model.
2. **No DLP scan** on outbound content (plan requires it); no templating engine; no `classification`.

## Upgrade path (to production)
1. Add a **Graph `sendMail`** auth/transport mode (send-scoped OAuth) alongside SMTP.
2. Invoke **DLP scan** (`/v1/dlp/scan`) on the body before send; add template support.
3. Wire as the **approval fallback channel**; SPF/DKIM + application access policy (per §W1).
