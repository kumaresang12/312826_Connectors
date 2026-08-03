# Starter repo — REST connector family

This directory is the **public entry point** for building a v1.0 REST
connector on the connector framework. It exists so that anyone
cloning the repo, or landing on the docs site, can point at a single
place that answers "how do I start a REST connector?".

Two templates cover the family:

| Template       | Mode    | Trait                | Pick when                                                |
|----------------|---------|----------------------|----------------------------------------------------------|
| `rest-pull`    | BATCH   | `SupportsPagination` | The target is a paginated JSON REST API you poll.        |
| `rest-webhook` | WEBHOOK | —                    | The target pushes events to a URL you host.              |

Both templates ship with the `cf` CLI. This directory does **not**
duplicate them; it references them and runs a conformance smoke test
against each so a regression is caught in CI.

## Quick start

```
cf new --template rest-pull path/to/my-connector \
    --var connector_slug=acme-crm \
    --var vendor=acme \
    --var base_url=https://api.acme.example
cd path/to/my-connector
cf validate
cf test
```

`cf validate` calls the generated plugin's `spec()` and asserts every
capability declares the four governance fields the wheel gate requires
(`classification`, `blast_radius`, `gate`, `wave_target`).

## Files here

- `manifest.yaml` — declares which CLI templates this starter aggregates
  and which conformance smoke checks are enforced in CI.
- `tests/test_conformance.py` — renders each template into a
  `tmp_path` and runs the platform's conformance smoke suite against
  the generated plugin.
- `README.md` — this file.

## Where the reference implementation lives

`connectors/salesforce-orders/` — a production-shape `rest-pull`
connector against Salesforce, including cassette-driven golden tests.
Copy patterns from there when you outgrow the generated skeleton.

## Governance requirements the wheel gate enforces

Every capability declared by a REST connector must set:

- `classification` — `READ` or `ACTION`. A webhook that ingests is
  `READ`; a webhook that mutates is `ACTION`.
- `blast_radius` — `NONE`, `LOW`, `MEDIUM`, `HIGH`, or `CRITICAL`.
- `gate` — `AUTO`, `POLICY`, `HUMAN`, or `JIT`. If
  `classification=ACTION`, the gate must be `HUMAN` or `JIT`.
- `wave_target` — `FOUNDATION`, `W1`, `W2`, or `W3`. Publishing a
  wheel that declares a wave beyond the latest approved eval-harness
  scorecard is rejected 409.

See `docs/site/docs/capability-metadata.md` for the full field
reference.
