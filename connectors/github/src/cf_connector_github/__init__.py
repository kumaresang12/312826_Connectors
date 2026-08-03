"""GitHub connector package.

Exposes :class:`GitHubConnector` (the 9-method canonical contract impl) and
the injectable HTTP transport types used by its tests. The entry point
``connector_framework.plugins:github`` points at ``GitHubConnector`` so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_github.connector import (
    HTTPClient,
    HTTPResponse,
    POISON_MARKER,
    GitHubConnector,
)

__all__ = [
    "GitHubConnector",
    "HTTPClient",
    "HTTPResponse",
    "POISON_MARKER",
]
