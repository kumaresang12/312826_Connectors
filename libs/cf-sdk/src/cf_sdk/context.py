"""RunContext — value object carried into ConnectorPlugin.execute().

Phase 2 shape: identifiers, a `deadline`, and injected runtime
services — `SecretResolver`, `CheckpointHandle`, `Span`. All three
services are optional so:

- Phase 0/1 code that constructed a `RunContext` from just the
  identifier fields keeps working.
- Unit tests can build a context without wiring the whole runtime.
- The runtime worker (Slice 2.3+) always populates them from the
  actual Vault client, checkpoint store, and OTel tracer.

The dataclass stays frozen so it's safe to fan out across asyncio
tasks. It is NOT hashable, because the injected services generally
aren't — use identifier fields as keys where needed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from cf_sdk.checkpoints import CheckpointHandle
from cf_sdk.secrets import SecretResolver
from cf_sdk.telemetry import Span


@dataclass(frozen=True, slots=True, eq=False)
class RunContext:
    """Immutable execution-time context for a single run attempt."""

    run_id: str
    tenant: str
    trace_id: str
    idempotency_key: str
    deadline: datetime
    attempt: int = 1
    # Free-form key/value bag for connector-specific carry-through.
    # Kept string-only so it survives serialisation across the wire.
    attributes: dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Runtime-injected services (Phase 2).
    #
    # All three are optional so that (a) test code can build a context
    # from just identifiers, and (b) older constructors keep working.
    # In production the runtime worker always populates them.
    # ------------------------------------------------------------------
    secrets: SecretResolver | None = None
    checkpoint: CheckpointHandle | None = None
    span: Span | None = None
