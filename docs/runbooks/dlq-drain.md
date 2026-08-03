# DLQ drain

## Summary
Manual procedure for draining the DLQ topics after an incident. The
runtime worker's DLQ receives `terminal_error` runs and any run whose
plugin the loader could not resolve.

## Symptoms
- DLQ size is elevated after a fast-burn incident resolves.

## First check
`kafka-consumer-groups --group cf-dlq-inspector --describe` to see
per-partition offsets across `cf.dlq.<connector>` topics.

## Diagnosis
1. Sample five messages from the DLQ; distinguish "connector bug"
   from "input error" from "platform bug."
2. For each class, decide whether to reprocess, discard, or refile.

## Mitigation
- Reprocess: republish the original `RunRequest` (payload embedded
  in the DLQ envelope, see `chaos/actions/runtime.py` for the shape)
  through the northbound REST dispatcher.
- Discard: nothing to do; the DLQ retention window will roll them
  off.
- Refile: hand a bug to the connector owner with the payload
  attached.

## Rollback
Not applicable — DLQ operations are additive on the target topics.

## References
- Kafka wire: `services/runtime-worker/src/runtime_worker/kafka.py`.
- Related runbooks: `run-success-fast-burn.md`.
