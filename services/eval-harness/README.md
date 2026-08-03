# eval-harness — cassette-driven wave scorecards (Phase 14)

`services/eval-harness` is the runner that consumes a **case suite**
(a JSON file describing prompt / expected-selection pairs plus safety
and SoD flags) and emits a signed :class:`cf_eval.WaveScorecard`.

The harness is deliberately narrow:

- It has no LLM inside. The `judge` function is pluggable; the default
  in-process judge is an exact-match on the tool name + input hash.
- It has no network. Cases are `dict[str, Any]` payloads; the plugin
  either accepts a case and returns a plan, or refuses.
- It emits a scorecard verbatim; the control plane decides what to do
  with it via `cf_eval.meets_threshold`.

This split — harness produces, control plane judges — means the same
scorecard file is the authoritative artefact for wheel-gate rejection,
graduation approval, and audit-trail replay.
