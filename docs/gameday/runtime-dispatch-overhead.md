---
alert: RuntimeDispatchOverheadHigh
slo: runtime_dispatch_overhead
runbook: docs/runbooks/runtime-dispatch-overhead.md
---

# Runtime dispatch overhead

## Preconditions
- A runtime-worker deployment consuming from the bus at steady state
  (>= 20 rps of `execute` invocations on a synthetic connector).
- The `chaos/experiments/delay-kafka-brokers.json` experiment file is
  present (it is, since Phase 5).

## Injection
Run the pre-existing chaos-toolkit experiment that wraps the bus in a
fixed-delay proxy:

```
chaos run chaos/experiments/delay-kafka-brokers.json
```

If the target cluster does not have chaos-toolkit installed, use the
harness probe directly:

```
python -m chaos.harness delay_kafka_brokers --delay-ms 150 --duration 600
```

Both add 150 ms of bus-hop latency for 10 minutes — well above the
alert's dispatch-overhead threshold.

## Expected alert(s)
- `RuntimeDispatchOverheadHigh` fires within its `for` window.
- Downstream **connector**-level SLOs (run success, checkpoint
  cadence) must not fire: dispatch overhead measures runtime cost, not
  connector success.

## Expected runbook step
From `docs/runbooks/runtime-dispatch-overhead.md`:

> Isolate the hop: is it worker-CPU, bus, or plugin cold-start? The
> `cf_dispatch_overhead_seconds_bucket` histogram broken down by
> `stage` label answers this immediately.

Confirm the responder queries the `stage="bus"` bucket first and
correctly identifies the bus as the source.

## Recovery
The chaos experiment cleans itself up on exit; if the harness was
used, stop the process (`SIGINT`) and the fake bus wrapper is torn
down in the `finally` block.

Verify:
- The `bus` stage of the dispatch histogram returns to baseline.
- The alert resolves within 5 minutes.
