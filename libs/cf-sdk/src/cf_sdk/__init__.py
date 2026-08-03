"""cf-sdk \u2014 the developer-facing connector SDK.

Public surface:

- ``ConnectorPlugin`` \u2014 the 9-method canonical runtime contract
  (ADR-0004). Every connector subclasses this.
- ``RunContext`` \u2014 the value object handed into ``execute()``. From
  Phase 2 it optionally carries a ``SecretResolver``, a
  ``CheckpointHandle``, and a ``Span`` \u2014 all populated by the
  runtime worker in production.
- Trait mixin classes (``SupportsPagination`` etc.) so connectors can
  advertise optional capabilities and the runtime / conformance suite
  can ``isinstance``-check them.
- Runtime helpers connectors are expected to use:
    * ``cf_sdk.errors`` \u2014 the retryable/terminal error taxonomy.
    * ``cf_sdk.retry.retry_async`` \u2014 jittered exponential backoff
      decorator matching the platform's retry policy.
    * ``cf_sdk.secrets.SecretResolver`` \u2014 protocol for the
      runtime-injected secret lookup handle.
    * ``cf_sdk.checkpoints.CheckpointHandle`` \u2014 protocol for the
      runtime-injected checkpoint store handle.
    * ``cf_sdk.telemetry.Span`` \u2014 protocol matching OTel's Span
      surface, plus a ``NullSpan`` fallback.
"""

from cf_sdk.cassettes import (
    CASSETTE_VERSION,
    CassetteError,
    CassetteExhaustedError,
    CassetteMismatchError,
    CassettePlayer,
    CassetteRecorder,
    CassetteResponse,
)
from cf_sdk.checkpoints import CheckpointHandle, InMemoryCheckpointHandle
from cf_sdk.context import RunContext
from cf_sdk.errors import (
    AuthError,
    ConfigError,
    ConnectorError,
    NotFoundError,
    RateLimitedError,
    RetryableError,
    SchemaError,
    TerminalError,
    TransientTargetError,
)
from cf_sdk.guard import GuardInputs, PolicyDenied, PolicyGuard
from cf_sdk.plugin import ConnectorPlugin
from cf_sdk.retry import RetryPolicy, retry_async
from cf_sdk.secrets import InMemorySecretResolver, SecretResolver
from cf_sdk.telemetry import NullSpan, Span
from cf_sdk.traits import (
    BatchConfig,
    ChangeEvent,
    ChangeOp,
    Chunk,
    Page,
    StreamHeartbeat,
    SupportsBatching,
    SupportsCDC,
    SupportsChunking,
    SupportsPagination,
    SupportsStreaming,
)

__all__ = [
    "CASSETTE_VERSION",
    "AuthError",
    "BatchConfig",
    "CassetteError",
    "CassetteExhaustedError",
    "CassetteMismatchError",
    "CassettePlayer",
    "CassetteRecorder",
    "CassetteResponse",
    "ChangeEvent",
    "ChangeOp",
    "CheckpointHandle",
    "Chunk",
    "ConfigError",
    "ConnectorError",
    "ConnectorPlugin",
    "GuardInputs",
    "InMemoryCheckpointHandle",
    "InMemorySecretResolver",
    "NotFoundError",
    "NullSpan",
    "Page",
    "PolicyDenied",
    "PolicyGuard",
    "RateLimitedError",
    "RetryPolicy",
    "RetryableError",
    "RunContext",
    "SchemaError",
    "SecretResolver",
    "Span",
    "StreamHeartbeat",
    "SupportsBatching",
    "SupportsCDC",
    "SupportsChunking",
    "SupportsPagination",
    "SupportsStreaming",
    "TerminalError",
    "TransientTargetError",
    "retry_async",
]

__version__ = "0.2.0"
