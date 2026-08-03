"""Narrow error types raised by cf-authz.

Kept in a dedicated module (matching cf-policy's layout) so callers can
`except AuthorizationError` without importing the whole client surface.
"""

from __future__ import annotations


class AuthorizationError(Exception):
    """Raised when an authz backend fails in a way callers can act on.

    Bad tuples, unknown store, transport errors, model mismatch — all
    surface as this so the runtime edge can uniformly log-and-deny.
    """


class AuthorizationModelError(AuthorizationError):
    """Raised when a `.fga` file is malformed or uses an unsupported form.

    We deliberately fail loud on unfamiliar constructs — silently
    accepting them would give a false sense of policy coverage.
    """


__all__ = ["AuthorizationError", "AuthorizationModelError"]
