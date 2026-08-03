# cf-connector-email-smtp

**Email (SMTP)** connector — Wave 1 *notification* lane. Send-only (direction
*W* in the integration landscape): one action capability, no reads.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `send_email` | REQUEST_RESPONSE | Send a message to one or more recipients. |

## Auth

**SMTP username + password.** The password is a Vault-backed secret resolved at
run time. STARTTLS (port 587) is the default; implicit TLS / SMTPS (port 465)
is opt-in via `use_ssl`. `use_tls` and `use_ssl` are mutually exclusive.

## Config

| Field | Required | Description |
|---|---|---|
| `host` | yes | SMTP server hostname. |
| `port` | no | Port (default 587). |
| `use_tls` | no | STARTTLS upgrade (default `true`). |
| `use_ssl` | no | Implicit TLS/SMTPS (default `false`). |
| `username` | yes | SMTP auth username. |
| `from_address` | yes | Default envelope/from address. |
| `timeout_seconds` | no | Socket timeout (default 30). |
| `password` | yes (secret) | Vault ref for the SMTP password. |

## `send_email` input

```json
{
  "to": ["ops@acme.io"],
  "cc": [],
  "bcc": [],
  "subject": "Deploy finished",
  "body": "Plain-text body",
  "body_html": "<p>optional HTML alternative</p>",
  "from": "noreply@acme.io"
}
```

`to`/`cc`/`bcc` accept a single string or a list. `from` falls back to
`from_address`. Provide `body` (text), `body_html`, or both.

## Transport & error mapping

SMTP I/O goes through an injectable `SMTPTransport`; the default uses stdlib
`smtplib` on a worker thread. `classify_smtp_error` maps failures onto the SDK
taxonomy: auth → `AuthError`, 4xx / disconnect → `TransientTargetError`
(retried), 5xx refusal → `TerminalError` (DLQ).

## Tests

```bash
pytest connectors/email-smtp
```

Tests inject a fake `SMTPTransport`, so they never open a socket.
