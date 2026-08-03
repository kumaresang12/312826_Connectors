# Security model

Phase 0 locks the identity, secret, and RBAC model so downstream planes
can be built against it without refactor. Everything below is
enforcement-shaped: the *what*, *where*, and *by whom*, not the
implementation code (which lands with the services in later phases).

## 1. Workload identity — SPIFFE / SPIRE

Every first-party service gets a **SPIFFE ID** issued by an in-cluster
SPIRE server, delivered as a rotating X.509 SVID via the workload API
socket mounted into each pod.

| Plane           | SPIFFE ID pattern                                            |
| --------------- | ------------------------------------------------------------ |
| Control plane   | `spiffe://cf.internal/control/{service}`                     |
| Runtime workers | `spiffe://cf.internal/runtime/worker/{connector}`            |
| Scheduler       | `spiffe://cf.internal/runtime/scheduler`                     |
| Schema plane    | `spiffe://cf.internal/schema/{service}`                      |
| Northbound      | `spiffe://cf.internal/northbound/{rest|mcp|events}`          |

Rules:

- **Every cross-plane call is mTLS with SVID auth.** No shared bearer
  tokens between planes. Ingress at the northbound edge terminates
  external auth (OIDC / API key) and re-issues an internal SVID-signed
  call.
- **Runtime workers are identity-partitioned by connector.** A worker
  loading `salesforce@1.2.3` runs as
  `spiffe://cf.internal/runtime/worker/salesforce`; Vault policies bind
  secret access to this ID, so a compromised worker cannot read another
  connector's secrets.
- **SPIRE trust domain is disjoint from any external SPIFFE domain**;
  external federated SPIFFE (if any) uses a distinct trust domain and
  explicit federation entries.

## 2. Secrets — Vault

Vault is the only secret store. The control plane stores **references**;
runtime workers resolve them **per run** using their SVID.

### Path convention

```
kv/data/tenants/{tenant}/connectors/{connector}/{connection_id}
```

Everything under `kv/data/tenants/{tenant}/**` is tenant-scoped; the
Vault policy attached to a worker SVID grants read only on paths whose
`{connector}` segment matches the worker's own connector.

### Reference form

The control plane stores secret pointers as URIs:

```
vault://kv/data/tenants/acme/connectors/salesforce/prod#token
```

- The path before `#` is a Vault KV path.
- The fragment after `#` is the field within the KV blob.
- Only a `SecretRef` (see `cf_core.SecretRef`) is ever stored in
  Postgres; the literal value never touches control-plane storage.

### Resolution rules

- **Per-run, not per-worker.** Workers resolve secrets on each
  `Execute`, cache them for the duration of that run only, and drop
  them at run end.
- **No secrets in gRPC payloads.** The scheduler passes `secret_refs`
  as URIs (see `runtime.proto`); the worker resolves them itself. This
  keeps secret material off the scheduler and off the wire beyond the
  worker↔Vault leg.
- **No secrets in logs.** Structured-log middleware redacts values of
  any field whose `ConfigField.type == "secret"`.

## 3. Package trust — Sigstore

See ADR-0006. Summary:

- Every wheel is signed with `sigstore-python` using the CI OIDC
  identity of the publishing repo.
- The control plane verifies the signature on upload before allowing
  `draft -> verified`.
- Runtime workers re-verify the signature at install time against the
  expected OIDC issuer+subject recorded in the catalog entry.
- Trust rotation is a policy-list update, not a key rotation.

## 4. RBAC — control plane

Roles are scoped to the control plane API and evaluated by OPA
(`opa-python-client`) with the following default set:

| Role                     | Grants                                                                                     |
| ------------------------ | ------------------------------------------------------------------------------------------ |
| `platform-admin`         | Everything, including tenant creation, package retirement, policy edits.                   |
| `connector-publisher`    | Upload / version / sign packages within an allowlist of connector names.                   |
| `tenant-admin`           | Full control within one tenant: connections, secrets refs, RBAC bindings, run history.     |
| `tenant-operator`        | Invoke capabilities, view runs, view logs — no config changes, no secret ref changes.      |
| `tenant-auditor`         | Read-only across the tenant, including audit log; cannot invoke capabilities.              |

Rules:

- **Every mutating endpoint requires a role.** No implicit allow.
- **Every action writes an audit record** (`audit_log` table)
  including caller SPIFFE ID or human subject, tenant, action, target,
  and result. The audit log is append-only at the DB level (`REVOKE
  UPDATE, DELETE ON audit_log FROM <app_role>`).
- **Cross-tenant reads are forbidden** at the API layer; row-level
  security in Postgres is the belt-and-braces backstop.

## 5. Egress policy — OPA

Every outbound call a connector makes goes through an egress-policy
check enforced at the worker's HTTP client (a wrapper around
`httpx.AsyncClient` in `cf-sdk` Phase 2). The policy input is:

```json
{
  "tenant": "...",
  "connector": "...",
  "capability": "...",
  "url": "https://api.example.com/...",
  "method": "POST"
}
```

The default policy denies all egress except URLs matching the
connector's declared `allowed_hosts` (added to the manifest in Phase 1)
and the tenant's per-connection allowlist. This blocks a compromised
connector from exfiltrating to arbitrary hosts.

## 6. Threat model summary

| Threat                                             | Mitigation                                                                 |
| -------------------------------------------------- | -------------------------------------------------------------------------- |
| Malicious connector wheel                          | Sigstore verification + one-connector-per-worker identity + egress policy. |
| Compromised worker reading other tenants' secrets  | Vault policy scoped to worker's connector; per-run resolution.             |
| Control-plane operator reading secrets             | Control plane stores refs only; has no Vault policy for KV values.         |
| Cross-tenant data leakage via runtime bug          | Runs are stateless per tenant; checkpoints keyed by tenant; RLS in Postgres. |
| Package tampering in transit                       | Sigstore signature re-verified at install time by the worker.              |
| Northbound token replay                            | Idempotency-Key store; short-TTL OIDC access tokens; mTLS internal legs.   |
