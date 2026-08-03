"""Connector error taxonomy.

The runtime uses these exception classes to decide whether a failing
`execute()` call should be retried or sent straight to the DLQ. This
separation is the SDK-side half of the platform's at-least-once
delivery guarantee (ADR-0003): retryable errors are retried with
jittered backoff up to a bounded ceiling, terminal errors are not.

Connectors SHOULD raise one of these (or a subclass) rather than a
bare `Exception`. Anything the runtime does not recognise as retryable
is treated as terminal — the conservative choice.
"""

from __future__ import annotations


class ConnectorError(Exception):
    """Base class for every SDK-defined error.

    Direct instantiation is allowed but discouraged; prefer one of the
    concrete subclasses below.
    """


# ---------------------------------------------------------------------------
# Retryable — the runtime WILL retry these with jittered exponential
# backoff, subject to the per-run attempt ceiling.
# ---------------------------------------------------------------------------


class RetryableError(ConnectorError):
    """Transient failure. The runtime will retry the operation."""


class RateLimitedError(RetryableError):
    """The target signalled rate-limiting (HTTP 429, `Retry-After`, ...).

    Carries an optional `retry_after_seconds` hint that overrides the
    default backoff schedule for the next attempt.
    """

    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class TransientTargetError(RetryableError):
    """The target system is momentarily unavailable (503, connection reset)."""


# ---------------------------------------------------------------------------
# Terminal — the runtime WILL NOT retry; goes to DLQ.
# ---------------------------------------------------------------------------


class TerminalError(ConnectorError):
    """Non-recoverable failure. The runtime will NOT retry."""


class ConfigError(TerminalError):
    """The connection configuration is invalid or incomplete."""


class AuthError(TerminalError):
    """Authentication or authorisation failed against the target."""


class NotFoundError(TerminalError):
    """The requested resource does not exist on the target."""


class SchemaError(TerminalError):
    """The connector received data that does not match its declared schema."""


__all__ = [
    "AuthError",
    "ConfigError",
    "ConnectorError",
    "NotFoundError",
    "RateLimitedError",
    "RetryableError",
    "SchemaError",
    "TerminalError",
    "TransientTargetError",
]
