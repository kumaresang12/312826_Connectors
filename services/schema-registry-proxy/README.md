# schema-registry-proxy

Thin FastAPI wrapper around a Confluent-compatible schema registry that
enforces the connector-framework's compatibility policy in front of every
mutating call. Backends can be a real registry (via HTTP) or an in-memory
store for local dev / tests.

## Compatibility policy

The proxy applies one of three modes per subject (default: `backward`):

- `backward` — a new schema must accept data written by the previous version.
  Concretely: no required field may be added, and no existing field may be
  removed, renamed, or narrowed in type.
- `forward` — data written under the new schema must be readable by the
  previous version. Concretely: no field may be removed, and no new required
  field with no default may be added.
- `full` — both of the above.

The proxy is deliberately schema-shape aware but avro-lite: it operates on
JSON-Schema-like documents that already exist in `cf-schemas` (the canonical
record set). That matches the reality that every connector-emitted record
already carries a JSON-Schema ref in its capability manifest.

## Endpoints

- `GET  /v1/subjects`                                 list subjects
- `GET  /v1/subjects/{subject}/versions`              list versions for a subject
- `GET  /v1/subjects/{subject}/versions/{version}`    fetch a specific version (or `latest`)
- `POST /v1/subjects/{subject}/versions`              register a new version (compat-checked)
- `POST /v1/subjects/{subject}/compatibility/{ver}`   dry-run a compat check without persisting
- `GET  /v1/subjects/{subject}/config`                read the per-subject compat mode
- `PUT  /v1/subjects/{subject}/config`                update the per-subject compat mode
- `GET  /v1/healthz` / `GET /v1/readyz`               liveness/readiness
- `GET  /metrics`                                     Prometheus (only if the extra is installed)

Register responses carry the assigned integer version id; compatibility
violations return `409 Conflict` with a machine-readable reason list.

## Deferred to Phase 6

- Real Confluent Schema Registry HTTP backend behind the same `SubjectStore`
  Protocol (Phase 5.5 ships the in-memory backend + Protocol only).
- Avro binary schema handling — Phase 6 will add an Avro adapter that reuses
  the compat checker via a canonical JSON projection.
