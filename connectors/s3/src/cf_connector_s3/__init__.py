"""AWS S3 connector package.

Exposes :class:`S3Connector` (the 9-method canonical contract impl) and
the injectable AWS backend types used by its tests. The entry point
``connector_framework.plugins:s3`` points at ``S3Connector`` so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_s3.connector import (
    POISON_MARKER,
    AwsBackend,
    AwsCredentials,
    AwsError,
    GetResult,
    ListResult,
    S3Connector,
)

__all__ = [
    "POISON_MARKER",
    "AwsBackend",
    "AwsCredentials",
    "AwsError",
    "GetResult",
    "ListResult",
    "S3Connector",
]
