# runtime-worker

Runtime plane worker for the connector framework.

## What it does

- Loads connector plugins from installed wheels via Python entry
  points (`connector_framework.plugins`) using `importlib.metadata`
  — **no service restart to add a connector**.
- Drives each plugin through the canonical contract for one run:
  `validate → plan → execute → checkpoint`, with retries on
  `RetryableError`, DLQ on `TerminalError`.
- Injects a fully populated `RunContext` into `execute()`:
  `SecretResolver`, `CheckpointHandle`, and `Span`. Slice 2.3 wires
  in-memory implementations; Slices 2.4–2.6 swap them for Kafka,
  SQL-backed checkpoints, and Vault respectively.

## Layout

    src/runtime_worker/
      loader.py       # entry-point plugin loader
      executor.py     # RunRequest/RunResult + Executor.run_once()
      worker.py       # async Worker with pluggable source/sink
      settings.py     # pydantic-settings config
      bus.py          # in-memory bus for tests; Kafka lands in Slice 2.4

## Status

- **Slice 2.3 (this commit).** Skeleton: loader + executor + worker,
  in-memory bus. No Kafka yet.
- **Slice 2.4.** Kafka source/sink (`aiokafka`), DLQ producer.
- **Slice 2.5.** SQL-backed checkpoint store.
- **Slice 2.6.** Vault-backed secret resolver.
