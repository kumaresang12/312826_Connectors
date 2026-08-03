"""Typed error hierarchy for :mod:`cf_client`.

Every failure mode a caller can reasonably branch on is its own class, so
``except cf_client.CfConnectionNotFound`` reads cleanly and a broad
``except cf_client.CfClientError`` still catches everything the SDK raises.
"""

from __future__ import annotations

from typing import Any


class CfClientError(Exception):
    """Base class for every error raised by :mod:`cf_client`."""


class CfConnectionNotFound(CfClientError):
    """No connection matched the supplied id or name."""

    def __init__(self, ref: str) -> None:
        super().__init__(f"no connection found matching {ref!r}")
        self.ref = ref


class CfRemoteError(CfClientError):
    """A control-plane HTTP call returned a non-2xx response.

    Mirrors the platform's RFC 7807 ``ProblemDetail`` so ``status`` /
    ``code`` are branchable without re-parsing the body.
    """

    def __init__(
        self,
        *,
        status: int,
        title: str,
        detail: str,
        code: str | None = None,
    ) -> None:
        super().__init__(f"{status} {title}: {detail}".rstrip(": "))
        self.status = status
        self.title = title
        self.detail = detail
        self.code = code


class CfExecutionError(CfClientError):
    """A run finished in a non-``succeeded`` terminal state (or timed out)."""

    def __init__(
        self,
        message: str,
        *,
        status: str,
        run_id: str | None = None,
        records: list[dict[str, Any]] | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.run_id = run_id
        self.records = records or []
        self.error_type = error_type
        self.error_message = error_message


class CfPluginNotInstalled(CfClientError):
    """Local mode was asked to run a connector whose wheel isn't installed."""

    def __init__(self, connector: str) -> None:
        super().__init__(
            f"connector {connector!r} has no installed plugin in this process; "
            "install its wheel (e.g. `pip install cf-connector-"
            f"{connector.replace('_', '-')}`) or use mode='remote'"
        )
        self.connector = connector


__all__ = [
    "CfClientError",
    "CfConnectionNotFound",
    "CfExecutionError",
    "CfPluginNotInstalled",
    "CfRemoteError",
]
