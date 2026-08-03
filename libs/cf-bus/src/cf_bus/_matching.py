"""Subject-matching helper shared by the InMemory and JetStream backends.

Supports the same wildcards NATS JetStream itself supports:

- ``*`` matches exactly one token (``conn.orders.*`` matches
  ``conn.orders.created`` but not ``conn.orders.created.v1``).
- ``>`` matches one or more tokens, only as the final segment
  (``conn.orders.>`` matches every deeper subject).

Kafka doesn't natively support hierarchical subjects, so the Kafka
backend translates ``conn.orders.>`` into a subscription over every
matching topic prefix on its own.
"""

from __future__ import annotations


def subject_matches(pattern: str, subject: str) -> bool:
    """Return True if ``subject`` matches ``pattern`` under NATS rules."""
    if pattern == subject:
        return True
    p_parts = pattern.split(".")
    s_parts = subject.split(".")
    for idx, token in enumerate(p_parts):
        if token == ">":
            # ``>`` must be the last token and matches one-or-more tokens.
            return idx < len(s_parts) and idx == len(p_parts) - 1
        if idx >= len(s_parts):
            return False
        if token == "*":
            continue
        if token != s_parts[idx]:
            return False
    return len(p_parts) == len(s_parts)


__all__ = ["subject_matches"]
