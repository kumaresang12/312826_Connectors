"""Golden-test cassettes for connector HTTP interactions.

Purpose
-------
Phase 6 promised "recorded HTTP interactions via ``respx`` / VCR-style
cassettes checked into each connector". This module is the offline-safe
implementation of that seam:

- A *cassette* is a JSON file on disk that lists ``(request -> response)``
  pairs in the order the connector will play them.
- ``CassettePlayer`` implements the same ``HTTPClient`` Protocol the
  reference connectors already accept (see
  ``connectors/salesforce-orders``). Injecting it into a connector's
  constructor gives you a deterministic HTTP fake with no network and
  no extra dependency.
- ``CassetteRecorder`` wraps a real ``HTTPClient`` (e.g. an httpx-backed
  one) and appends every ``(request, response)`` pair it observes to a
  cassette file. That's the "record" side; tests run in "replay" against
  the resulting JSON.

Design constraints
------------------
- **Zero non-stdlib deps.** No ``respx``, no ``vcrpy``. Cassettes are
  plain JSON; a text editor is a valid tool for tweaking them.
- **Protocol-compatible with the reference connectors.** The signature
  matches the ``HTTPClient`` Protocol in
  ``cf_connector_salesforce_orders.connector`` (``async def get(...) ->
  HTTPResponse``) but without importing it — cassettes stay a leaf
  utility that connectors depend on, never the other way round.
- **Loud on drift.** Replay compares the observed ``(url, params)`` to
  the next cassette entry; a mismatch raises ``CassetteMismatchError``
  with the diff, so a refactor that changes URL shape fails the test
  instead of silently passing.

Cassette format
---------------
::

    {
        "version": 1,
        "interactions": [
            {
                "request":  {"method": "GET", "url": "...", "params": {...}},
                "response": {"status_code": 200, "body": {...}, "headers": {...}}
            },
            ...
        ]
    }

Only fields the connector reads are recorded. That keeps cassettes small
and their diffs reviewable.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

CASSETTE_VERSION = 1


class CassetteError(Exception):
    """Base error for cassette machinery."""


class CassetteMismatchError(CassetteError):
    """Raised when replay observes a request that doesn't match the next entry."""


class CassetteExhaustedError(CassetteError):
    """Raised when replay runs out of interactions but the connector kept going."""


# ---------------------------------------------------------------------------
# Response shape
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CassetteResponse:
    """The subset of an HTTP response the reference connectors consume.

    Mirrors the shape of ``HTTPResponse`` in the salesforce-orders
    connector without importing it (so ``cf-sdk`` stays free of any
    connector-package dep).
    """

    status_code: int
    body: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# HTTPClient Protocol (duck-typed against the reference connectors)
# ---------------------------------------------------------------------------


@runtime_checkable
class _HTTPClient(Protocol):
    """The async HTTP interface used by declarative REST connectors."""

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any: ...


# ---------------------------------------------------------------------------
# On-disk cassette I/O
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Interaction:
    request: dict[str, Any]
    response: CassetteResponse


def _load_interactions(path: Path) -> list[_Interaction]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("version") != CASSETTE_VERSION:
        raise CassetteError(
            f"{path}: not a valid cassette (missing version={CASSETTE_VERSION})"
        )
    interactions = raw.get("interactions")
    if not isinstance(interactions, list):
        raise CassetteError(f"{path}: 'interactions' must be a list")
    parsed: list[_Interaction] = []
    for i, entry in enumerate(interactions):
        if not isinstance(entry, dict):
            raise CassetteError(f"{path}: interaction #{i} is not an object")
        req = entry.get("request")
        resp = entry.get("response")
        if not isinstance(req, dict) or not isinstance(resp, dict):
            raise CassetteError(f"{path}: interaction #{i} missing request/response")
        parsed.append(
            _Interaction(
                request=dict(req),
                response=CassetteResponse(
                    status_code=int(resp.get("status_code", 200)),
                    body=dict(resp.get("body") or {}),
                    headers=dict(resp.get("headers") or {}),
                ),
            )
        )
    return parsed


def _dump_interactions(path: Path, interactions: list[_Interaction]) -> None:
    payload = {
        "version": CASSETTE_VERSION,
        "interactions": [
            {"request": dict(i.request), "response": asdict(i.response)}
            for i in interactions
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


class CassettePlayer:
    """Deterministic HTTP fake driven by a JSON cassette.

    Usage::

        player = CassettePlayer.from_path(Path("tests/cassettes/happy.json"))
        connector = SalesforceOrdersConnector(http=player)
        # ... exercise the connector ...
        player.assert_fully_consumed()
    """

    __slots__ = ("_interactions", "_cursor", "_strict_params")

    def __init__(
        self,
        interactions: list[_Interaction],
        *,
        strict_params: bool = True,
    ) -> None:
        self._interactions = list(interactions)
        self._cursor = 0
        self._strict_params = strict_params

    @classmethod
    def from_path(cls, path: Path, *, strict_params: bool = True) -> "CassettePlayer":
        return cls(_load_interactions(path), strict_params=strict_params)

    @property
    def remaining(self) -> int:
        return len(self._interactions) - self._cursor

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> CassetteResponse:
        if self._cursor >= len(self._interactions):
            raise CassetteExhaustedError(
                f"cassette exhausted; connector still requested GET {url!r}"
            )
        expected = self._interactions[self._cursor]
        self._cursor += 1
        self._check(expected.request, "GET", url, params)
        return expected.response

    def assert_fully_consumed(self) -> None:
        if self._cursor != len(self._interactions):
            raise CassetteMismatchError(
                f"cassette not fully consumed: {self.remaining} interaction(s) "
                f"remain unplayed"
            )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _check(
        self,
        expected: dict[str, Any],
        method: str,
        url: str,
        params: dict[str, Any] | None,
    ) -> None:
        exp_method = str(expected.get("method", "GET")).upper()
        exp_url = str(expected.get("url", ""))
        if exp_method != method or exp_url != url:
            raise CassetteMismatchError(
                f"cassette mismatch at #{self._cursor - 1}: "
                f"expected {exp_method} {exp_url!r}, got {method} {url!r}"
            )
        if self._strict_params:
            exp_params = expected.get("params")
            # Normalise to a dict-or-None for a stable comparison.
            if _normalise_params(exp_params) != _normalise_params(params):
                raise CassetteMismatchError(
                    f"cassette mismatch at #{self._cursor - 1}: "
                    f"params differ (expected {exp_params!r}, got {params!r})"
                )


def _normalise_params(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        return {k: value[k] for k in sorted(value)}
    return value


# ---------------------------------------------------------------------------
# Record
# ---------------------------------------------------------------------------


class CassetteRecorder:
    """Wraps a real ``HTTPClient`` and appends observed interactions.

    Call :meth:`save` at the end of the test to flush to disk. Recording
    is opt-in — production runs never touch this module.
    """

    __slots__ = ("_wrapped", "_path", "_interactions")

    def __init__(self, wrapped: _HTTPClient, *, path: Path) -> None:
        self._wrapped = wrapped
        self._path = path
        self._interactions: list[_Interaction] = []

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        response = await self._wrapped.get(url, headers=headers, params=params)
        self._interactions.append(
            _Interaction(
                request={
                    "method": "GET",
                    "url": url,
                    "params": dict(params) if params else None,
                },
                response=CassetteResponse(
                    status_code=int(getattr(response, "status_code", 200)),
                    body=dict(getattr(response, "body", {}) or {}),
                    headers=dict(getattr(response, "headers", {}) or {}),
                ),
            )
        )
        return response

    def save(self) -> Path:
        _dump_interactions(self._path, self._interactions)
        return self._path


__all__ = [
    "CASSETTE_VERSION",
    "CassetteError",
    "CassetteExhaustedError",
    "CassetteMismatchError",
    "CassettePlayer",
    "CassetteRecorder",
    "CassetteResponse",
]
