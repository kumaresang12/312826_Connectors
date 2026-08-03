# cf-dlp

Phase 12 (P-16) DLP primitives for the connector framework.

`cf-dlp` provides the **inline scanner** the runtime worker, the
northbound REST / MCP planes, and the ingestion pipeline call before
letting a record leave a boundary. It is deliberately a **library**
(not just a service) so callers with a low-latency budget can inline
the regex baseline without a network hop and reserve the
`services/dlp` HTTP surface for cross-service or ML-classifier calls.

## Public surface

- **Verdicts:** `ScanVerdict`, `ScanHit`, `Action` (`ALLOW` /
  `REDACT` / `REFUSE`).
- **Scanners:** `Scanner` protocol, `RegexScanner` (baseline),
  `CompositeScanner`. Register additional scanners (e.g. ML
  classifier) through the same protocol.
- **Profiles:** `DlpProfile` -- per-tenant policy that maps
  `DataClass` -> `Action`. `PROFILE_STRICT`, `PROFILE_PERMISSIVE`,
  and `PROFILE_SHADOW` are shipped as defaults.
- **Helpers:** `scan_payload(...)`, `scan_record(...)`,
  `redact(text, hits)`.

## Wire-free by construction

`import cf_dlp` pulls only `pydantic` + `cf_core`. HTTP clients used
by `services/dlp` live under `cf_dlp.adapters.http` behind the
`service` extra.
