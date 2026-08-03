"""Email/SMTP connector package.

Exposes :class:`EmailSmtpConnector` (the 9-method canonical contract impl) and
the injectable SMTP transport types used by its tests. The entry point
``connector_framework.plugins:email-smtp`` points at the connector so the
runtime worker's plugin loader discovers it at boot.
"""

from __future__ import annotations

from cf_connector_email_smtp.connector import (
    POISON_MARKER,
    EmailEnvelope,
    EmailSmtpConnector,
    SendResult,
    SMTPConnection,
    SMTPTransport,
    classify_smtp_error,
)

__all__ = [
    "POISON_MARKER",
    "EmailEnvelope",
    "EmailSmtpConnector",
    "SMTPConnection",
    "SMTPTransport",
    "SendResult",
    "classify_smtp_error",
]
