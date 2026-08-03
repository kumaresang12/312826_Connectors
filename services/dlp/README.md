# services/dlp

Phase 12 (P-16) DLP service.

Exposes a small HTTP surface backed by `cf-dlp` so callers that
cannot inline the scanner (e.g. cross-language services, or callers
that want the ML classifier that only lives on the DLP node pool)
can still get a verdict.

## Endpoints

- `GET  /healthz` -- liveness.
- `GET  /readyz` -- readiness (scanner constructed, profile loaded).
- `POST /v1/scan` -- scan a payload; body:
  ```json
  {
    "tenant": "acme",
    "payload": "email jane@example.com",
    "declared": ["pii"],
    "profile": "strict"
  }
  ```
  Returns a `ScanVerdict` (action, hits, redacted payload, reason).

## Wiring

The concrete scanner and per-tenant profile map are DI'd at
`create_app()` time; `settings.py` only carries operator-facing knobs
(default profile, bind address, telemetry). Tests inject a
`RegexScanner` + `PROFILE_STRICT` and drive the app via
`fastapi.testclient` without a network.
