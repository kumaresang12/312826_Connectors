"""OPA client wrapper.

If `Settings.opa_url` is configured, `HTTPOPAClient` forwards decision
queries to OPA's `/v1/data/{package_path}` endpoint. Otherwise the API
uses `AllowAllOPAClient` (tests / local dev).

The client interface is intentionally small: one `evaluate(package,
input) -> Decision` call. Real policy content lives in OPA itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx


@dataclass(frozen=True, slots=True)
class Decision:
    """OPA decision. `allow=True` means the action is permitted."""

    allow: bool
    reasons: tuple[str, ...] = ()
    raw: dict[str, Any] | None = None


class OPAClient(Protocol):
    async def evaluate(self, package: str, payload: dict[str, Any]) -> Decision: ...


class AllowAllOPAClient:
    """Test/dev stub. Always allows."""

    async def evaluate(self, package: str, payload: dict[str, Any]) -> Decision:
        return Decision(allow=True, reasons=(), raw={"stub": True})


class HTTPOPAClient:
    """Real OPA client over HTTP."""

    def __init__(self, base_url: str, *, timeout_s: float = 2.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_s

    async def evaluate(self, package: str, payload: dict[str, Any]) -> Decision:
        path = package.replace(".", "/")
        url = f"{self._base_url}/v1/data/{path}"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, json={"input": payload})
            resp.raise_for_status()
            body = resp.json()
        result = body.get("result") or {}
        allow = bool(result.get("allow", False))
        reasons_field = result.get("reasons") or []
        reasons: tuple[str, ...] = tuple(str(r) for r in reasons_field)
        return Decision(allow=allow, reasons=reasons, raw=body)


def build_default_client(opa_url: str | None) -> OPAClient:
    """Pick the right client for the current settings."""

    if opa_url:
        return HTTPOPAClient(opa_url)
    return AllowAllOPAClient()
