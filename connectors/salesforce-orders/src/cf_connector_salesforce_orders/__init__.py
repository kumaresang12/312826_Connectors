"""Salesforce Orders — reference declarative REST connector."""

from cf_connector_salesforce_orders.connector import (
    POISON_MARKER,
    HTTPClient,
    HTTPResponse,
    SalesforceOrdersConnector,
)

__all__ = [
    "HTTPClient",
    "HTTPResponse",
    "POISON_MARKER",
    "SalesforceOrdersConnector",
]

__version__ = "0.1.0"
