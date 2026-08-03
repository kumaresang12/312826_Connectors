# policy-plane

Phase 9's HTTP facade over the two-tier authorization model:

- `POST /v1/authz/check` — delegates to a `cf_authz.FGAClient`
  (in-memory by default; wire an OpenFGA-backed client when the
  deployment declares one).
- `POST /v1/policy/evaluate` — delegates to `cf_policy.PolicyEngine`
  with the five typed evaluators shipped in `deploy/policy/opa/`
  (sod, residency, blast_radius, wave, change_window).
- `GET /healthz` — liveness.
- `/metrics` — Prometheus exposition via `cf-telemetry`.

Neither route persists state on its own — the service is a thin,
horizontally scalable adapter over `cf-authz` and `cf-policy`.
Bundles and tuples are loaded at startup (from `deploy/policy/`) or
pushed via `cf policy sync`.
