"""Microsoft SQL Server connector package.

Exposes :class:`MssqlConnector` (the 9-method canonical contract impl) plus the
injectable :class:`SqlBackend` transport types and the read-only guardrail used
by its tests. The entry point ``connector_framework.plugins:mssql`` points at
the connector so the runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_mssql.connector import (
    POISON_MARKER,
    MssqlConnector,
    SqlBackend,
    SqlConnection,
    classify_db_error,
    ensure_read_only,
)

__all__ = [
    "POISON_MARKER",
    "MssqlConnector",
    "SqlBackend",
    "SqlConnection",
    "classify_db_error",
    "ensure_read_only",
]
