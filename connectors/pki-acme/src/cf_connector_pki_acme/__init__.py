"""PKI / Certificate Authority connector package.

Exposes :class:`PkiAcmeConnector` (the 9-method canonical contract impl) and the
injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:pki-acme`` points at the connector so the runtime
worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_pki_acme.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    PkiAcmeConnector,
)

__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "PkiAcmeConnector",
]
