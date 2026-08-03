"""Connection Handles — our "PCID" (see docs/connectors/connector_discovery.md §2).

A *Connection Handle* is an opaque, stable, tenant-scoped identifier for a
single connection instance. It carries **no secrets** — it is a pointer the
server resolves to the connection's stored config + ``vault://`` refs.

    cxn_<base32(instance_id)>        e.g. cxn_k7q2f8x3m1a9...

Properties (per the design doc):

- **Opaque** — agents treat it as a bearer-free handle; they never parse it.
- **Stable** — derived deterministically from the durable connection instance
  id (Postgres-backed as of B.M5), so it survives restarts.
- **Deterministic** — same instance id always yields the same handle, so the
  MCP dispatcher can resolve a handle by matching the value the API surfaces
  (``GET /v1/connectors``) without a reverse index.

The encoding is a plain base32 of the instance id's bytes (lowercased, no
padding). For the common UUID case we encode the 16 raw bytes (26 chars); any
other id shape falls back to encoding the UTF-8 bytes. Opaqueness — not
compactness — is the contract, so either form is acceptable.
"""

from __future__ import annotations

import base64
import uuid

HANDLE_PREFIX = "cxn_"


def to_handle(instance_id: str) -> str:
    """Return the stable Connection Handle for a connection instance id."""
    try:
        raw = uuid.UUID(instance_id).bytes
    except (ValueError, AttributeError, TypeError):
        raw = str(instance_id).encode("utf-8")
    encoded = base64.b32encode(raw).decode("ascii").rstrip("=").lower()
    return f"{HANDLE_PREFIX}{encoded}"


def is_handle(value: str) -> bool:
    """True if ``value`` looks like a Connection Handle (``cxn_…``)."""
    return isinstance(value, str) and value.startswith(HANDLE_PREFIX)


__all__ = ["HANDLE_PREFIX", "is_handle", "to_handle"]
