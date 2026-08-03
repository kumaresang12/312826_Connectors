"""Shared HTTP helpers for the remote/control-plane path."""

from __future__ import annotations

import httpx

from cf_client.errors import CfRemoteError


def raise_for_status(resp: httpx.Response) -> None:
    """Raise :class:`CfRemoteError` for a non-2xx response.

    Best-effort parse of the platform's RFC 7807 ``ProblemDetail`` body so
    ``title`` / ``detail`` / ``code`` survive onto the exception; falls back
    to the reason phrase and a truncated text body when the response isn't
    JSON (e.g. a proxy 502).
    """
    if resp.is_success:
        return

    title: str | None = None
    detail: str | None = None
    code: str | None = None
    body: object = None
    try:
        body = resp.json()
    except (ValueError, httpx.DecodingError):
        body = None
    if isinstance(body, dict):
        title = _str_or_none(body.get("title"))
        detail = _str_or_none(body.get("detail"))
        code = _str_or_none(body.get("code"))

    raise CfRemoteError(
        status=resp.status_code,
        title=title or resp.reason_phrase or "HTTP error",
        detail=detail or ("" if isinstance(body, dict) else resp.text[:500]),
        code=code,
    )


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


__all__ = ["raise_for_status"]
