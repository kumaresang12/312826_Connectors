# cf-eval — Wave-graduation scorecards (Phase 14)

`cf-eval` is the shared data model for wave-graduation eval scorecards.
It ships:

- `WaveScorecard` — the immutable, JSON-serialisable record a harness
  emits when it finishes a case suite.
- `ScorecardMetric` — one measured quantity (accuracy, p95 latency,
  safety-refusal rate, SoD-attempts-caught, dry-run parity).
- `WaveThreshold` / `WAVE_THRESHOLDS` — the ladder every scorecard
  is judged against: W1 ≥ 95% tool-selection, p95 < 800 ms; W2 adds
  dry-run parity ≥ 99%; W3 adds fresh-JIT-approval invariants.
- `scorecard_hash(sc)` — deterministic sha256 over the canonical JSON
  form, used by the control plane's `AuditLog` to bind a graduation
  decision to a specific run of the harness.

The library is deliberately **wire-free**: no HTTP client, no cassette
I/O, no Rego. The harness *service* (`services/eval-harness`) reads
cassettes and computes scorecards; the control plane reads scorecards
and decides transitions; both share this vocabulary.
