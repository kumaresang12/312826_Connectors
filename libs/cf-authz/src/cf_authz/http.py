"""HTTP client for a real OpenFGA server.

Opt-in — requires `pip install cf-authz[http]`. Deferred import so
`import cf_authz` never pulls httpx.

Only the subset used by `cf policy sync` and the runtime edge is
implemented; features like batched checks, list_users, and assertions
can be added when a caller needs them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cf_authz.errors import AuthorizationError
from cf_authz.protocol import CheckRequest, CheckResponse, Tuple

if TYPE_CHECKING:
    import httpx


class HTTPOpenFGAClient:
    """Minimal OpenFGA v1 HTTP client."""

    def __init__(
        self,
        *,
        api_url: str,
        store_id: str,
        model_id: str | None = None,
        timeout: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        import httpx  # noqa: PLC0415 — deferred so the extra stays optional

        self._store_id = store_id
        self._model_id = model_id
        self._client = httpx.AsyncClient(
            base_url=api_url.rstrip("/"),
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def write(self, tuples: tuple[Tuple, ...]) -> None:
        if not tuples:
            return
        body: dict[str, Any] = {
            "writes": {
                "tuple_keys": [
                    {"user": t.user, "relation": t.relation, "object": t.object}
                    for t in tuples
                ]
            }
        }
        if self._model_id is not None:
            body["authorization_model_id"] = self._model_id
        resp = await self._client.post(
            f"/stores/{self._store_id}/write", json=body
        )
        _raise_for_status(resp)

    async def delete(self, tuples: tuple[Tuple, ...]) -> None:
        if not tuples:
            return
        body: dict[str, Any] = {
            "deletes": {
                "tuple_keys": [
                    {"user": t.user, "relation": t.relation, "object": t.object}
                    for t in tuples
                ]
            }
        }
        if self._model_id is not None:
            body["authorization_model_id"] = self._model_id
        resp = await self._client.post(
            f"/stores/{self._store_id}/write", json=body
        )
        _raise_for_status(resp)

    # ------------------------------------------------------------------
    # Checks / reads
    # ------------------------------------------------------------------

    async def check(self, request: CheckRequest) -> CheckResponse:
        body: dict[str, Any] = {
            "tuple_key": {
                "user": request.tuple.user,
                "relation": request.tuple.relation,
                "object": request.tuple.object,
            }
        }
        if request.contextual_tuples:
            body["contextual_tuples"] = {
                "tuple_keys": [
                    {"user": t.user, "relation": t.relation, "object": t.object}
                    for t in request.contextual_tuples
                ]
            }
        if self._model_id is not None:
            body["authorization_model_id"] = self._model_id
        resp = await self._client.post(
            f"/stores/{self._store_id}/check", json=body
        )
        _raise_for_status(resp)
        allowed = bool(resp.json().get("allowed", False))
        return CheckResponse(
            allowed=allowed,
            reason="openfga check" if allowed else "openfga deny",
        )

    async def read(
        self,
        *,
        user: str | None = None,
        relation: str | None = None,
        object: str | None = None,
    ) -> tuple[Tuple, ...]:
        tuple_key: dict[str, str] = {}
        if user is not None:
            tuple_key["user"] = user
        if relation is not None:
            tuple_key["relation"] = relation
        if object is not None:
            tuple_key["object"] = object
        body = {"tuple_key": tuple_key} if tuple_key else {}
        resp = await self._client.post(
            f"/stores/{self._store_id}/read", json=body
        )
        _raise_for_status(resp)
        out: list[Tuple] = []
        for row in resp.json().get("tuples", []):
            key = row.get("key") or row.get("tuple_key") or {}
            out.append(
                Tuple(
                    user=key["user"],
                    relation=key["relation"],
                    object=key["object"],
                )
            )
        return tuple(out)

    async def list_objects(
        self, *, user: str, relation: str, type: str
    ) -> tuple[str, ...]:
        body: dict[str, Any] = {
            "user": user,
            "relation": relation,
            "type": type,
        }
        if self._model_id is not None:
            body["authorization_model_id"] = self._model_id
        resp = await self._client.post(
            f"/stores/{self._store_id}/list-objects", json=body
        )
        _raise_for_status(resp)
        return tuple(resp.json().get("objects", []))


_HTTP_BAD_REQUEST = 400


def _raise_for_status(resp: httpx.Response) -> None:
    if resp.status_code >= _HTTP_BAD_REQUEST:
        raise AuthorizationError(
            f"openfga {resp.request.method} {resp.request.url.path} "
            f"→ {resp.status_code}: {resp.text[:200]}"
        )


__all__ = ["HTTPOpenFGAClient"]