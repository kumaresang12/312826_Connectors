"""Typed exceptions raised by the policy engine."""

from __future__ import annotations


class PolicyCompileError(ValueError):
    """Raised when a bundle's Rego source cannot be parsed / is outside
    the supported subset. Message includes line number where possible.
    """


class PolicyEvaluationError(RuntimeError):
    """Raised on unrecoverable evaluation errors (should not happen for
    a successfully compiled bundle — deny-by-default is preferred over
    raising for missing input keys, which just make a condition false).
    """
