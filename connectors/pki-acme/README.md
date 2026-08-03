# cf-connector-pki-acme

**PKI / Certificate Authority** connector — Wave 2 *identity/security* lane
(certificate renewal; R / Action). Certificate lifecycle over a CA management
REST API (EJBCA / step-ca / Venafi / an ACME proxy).

> **Scope guardrail:** this connector never touches the CA's own root/issuing
> private keys (the landscape's "no root/CA key ops" rule). Only leaf
> request + renew — no revoke/key-management capability.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_certificates` | BATCH (pagination) | Flexible envelope + cursor; optional `status` filter. |
| `get_certificate` | REQUEST_RESPONSE | Fetch one by id/serial. |
| `request_certificate` | REQUEST_RESPONSE | Submit a PEM CSR to issue a cert (action lane). |
| `renew_certificate` | REQUEST_RESPONSE | Renew an existing cert by id (action lane). |

## Auth

An **API key / token** presented via a configurable header (default
`Authorization: Bearer <key>`), Vault-backed.

## Config

| Field | Required | Description |
|---|---|---|
| `base_url` | yes | CA management API base URL. |
| `certificates_path` | no | Certificate resource path (default `/certificates`). |
| `api_key_header` / `api_key_prefix` | no | How the key is presented. |
| `page_size` | no | Items per page, `1..1000` (default 100). |
| `api_key` | yes (secret) | Vault ref for the CA API key. |

## Inputs

```jsonc
// request_certificate  (csr must be a PEM CERTIFICATE REQUEST)
{"csr": "-----BEGIN CERTIFICATE REQUEST-----\n...\n-----END CERTIFICATE REQUEST-----",
 "profile": "server", "validity_days": 90, "subject_alt_names": ["api.acme.io"]}
// renew_certificate
{"certificate_id": "cert-4711", "validity_days": 90}
```

## Tests

```bash
pytest connectors/pki-acme
```

Tests inject a fake `HTTPClient`, so they never touch a CA.
