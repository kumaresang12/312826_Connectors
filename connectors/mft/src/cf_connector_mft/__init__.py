"""MFT (SFTP) connector package.

Exposes :class:`MftConnector` (the 9-method canonical contract impl) and the
injectable SFTP transport types used by its tests. The entry point
``connector_framework.plugins:mft`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_mft.connector import (
    POISON_MARKER,
    FileEntry,
    MftConnector,
    PutResult,
    SFTPConnection,
    SFTPTransport,
    classify_sftp_error,
)

__all__ = [
    "POISON_MARKER",
    "FileEntry",
    "MftConnector",
    "PutResult",
    "SFTPConnection",
    "SFTPTransport",
    "classify_sftp_error",
]
