"""Vault-backed ``SecretResolver`` for the runtime worker.

URI convention
--------------
``vault://<mount>/data/tenants/{tenant}/connectors/{connector}/{connection}#field``

- ``<mount>`` is a KV v2 mount (``kv`` in dev, ``secret`` in some prod
  installs). The literal ``/data/`` segment is KV v2's read-path prefix.
- ``tenants/{tenant}/connectors/{connector}/{connection}`` is the
  platform-wide layout \u2014 same one the control plane audits when
  registering a secret ref.
- ``#field`` names a single key within the KV secret. Omitted means
  "return the whole JSON payload as a compact JSON string", which is
  what a connector rarely wants \u2014 the ``#field`` form is strongly
  recommended.

Design
------
- **Per-run cache.** A resolver is constructed once per ``RunContext``
  and torn down at the end of the run. Values are cached in-process
  ONLY \u2014 they never touch disk, never cross runs, never span tenants.
- **Async wrapper around sync hvac.** ``hvac`` is a blocking HTTP
  client; we call it in a threadpool via ``asyncio.to_thread`` so a
  slow Vault read doesn't starve the event loop.
- **SPIFFE identity.** Slice 2.6 provides a ``TokenProvider`` Protocol
  so operators can plug in an SPIFFE JWT-SVID exchange without changing
  this class. The default provider takes a static token (for local
  dev / tests); a SPIRE-backed provider will land alongside the
  runtime deployment work.

Availability
------------
``hvac`` is behind the ``runtime-worker[vault]`` extra. Importing this
module is safe without it \u2014 the ``VaultSecretResolver`` constructor
raises ``RuntimeError`` if the extra is missing, matching the pattern
used for ``KafkaSource``/``KafkaSink``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.parse import urlparse

from cf_core import SecretRef

if TYPE_CHECKING:  # pragma: no cover - types only
    import hvac  # noqa: F401

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# URI parsing
# ---------------------------------------------------------------------------


class SecretURIError(ValueError):
    """Raised when a ``vault://`` URI can't be parsed into a KV v2 lookup."""


def parse_vault_uri(uri: str) -> tuple[str, str, str | None]:
    """Split a ``vault://mount/data/path#field`` URI into its components.

    Returns ``(mount_point, secret_path, field)`` where:

    - ``mount_point`` is the KV v2 mount (e.g. ``kv``, ``secret``).
    - ``secret_path`` is the path passed to
      ``client.secrets.kv.v2.read_secret_version(path=...)`` \u2014 i.e.
      everything AFTER ``/data/``.
    - ``field`` is the fragment name, or ``None`` for the whole payload.

    Raises ``SecretURIError`` for malformed URIs.
    """
    if not uri.startswith("vault://"):
        raise SecretURIError(f"not a vault URI: {uri!r}")
    parsed = urlparse(uri)
    # urlparse packs the leading ``//<mount>`` into ``netloc``.
    mount = parsed.netloc
    if not mount:
        raise SecretURIError(f"vault URI missing mount: {uri!r}")
    # ``parsed.path`` starts with a leading '/'. We require the KV v2
    # ``/data/`` prefix; strip it to get the secret path.
    if not parsed.path.startswith("/data/"):
        raise SecretURIError(
            f"vault URI must use KV v2 ``/data/`` prefix: {uri!r}"
        )
    secret_path = parsed.path[len("/data/") :]
    if not secret_path:
        raise SecretURIError(f"vault URI missing secret path: {uri!r}")
    field = parsed.fragment or None
    return mount, secret_path, field


# ---------------------------------------------------------------------------
# Token providers (SPIFFE-ready seam)
# ---------------------------------------------------------------------------


@runtime_checkable
class TokenProvider(Protocol):
    """Yields a Vault token for the current worker identity."""

    async def token(self) -> str:  # pragma: no cover - protocol
        ...


class StaticTokenProvider:
    """A trivial ``TokenProvider`` that returns a pre-supplied token.

    Useful for local dev and tests. In production the runtime deployment
    will use an SPIFFE-JWT-SVID provider that exchanges the worker's
    SVID for a short-lived Vault token via the JWT auth backend.
    """

    __slots__ = ("_token",)

    def __init__(self, token: str) -> None:
        if not token:
            raise ValueError("token must be non-empty")
        self._token = token

    async def token(self) -> str:
        return self._token


# ---------------------------------------------------------------------------
# VaultSecretResolver
# ---------------------------------------------------------------------------


def _require_hvac() -> None:
    try:
        import hvac  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised via monkeypatch
        raise RuntimeError(
            "hvac is not installed \u2014 install the `[vault]` extra "
            "(`uv pip install 'runtime-worker[vault]'`) to use the Vault "
            "secret resolver."
        ) from exc


class VaultSecretResolver:
    """SecretResolver backed by HashiCorp Vault KV v2.

    Parameters
    ----------
    url:
        Vault base URL, e.g. ``https://vault.example.com:8200``.
    token_provider:
        Yields the Vault token to attach to each read. Slice 2.6 ships
        ``StaticTokenProvider``; production plugs in an SPIFFE-backed
        provider.
    client_factory:
        Injection point for tests. Callable ``(url, token) -> hvac.Client``.
        Default constructs a real ``hvac.Client``.
    """

    __slots__ = ("_cache", "_client_factory", "_token_provider", "_url")

    def __init__(
        self,
        *,
        url: str,
        token_provider: TokenProvider,
        client_factory: object | None = None,
    ) -> None:
        if client_factory is None:
            _require_hvac()

        self._url = url
        self._token_provider = token_provider
        self._client_factory = client_factory
        self._cache: dict[str, str] = {}

    async def resolve(self, ref: SecretRef) -> str:
        """Return the plaintext for ``ref``, caching the result per-run."""
        # Cache hit \u2014 skip the network round-trip entirely.
        if ref.uri in self._cache:
            return self._cache[ref.uri]

        mount, path, field = parse_vault_uri(ref.uri)
        token = await self._token_provider.token()

        payload = await asyncio.to_thread(self._read_secret, mount, path, token)
        try:
            data = payload["data"]["data"]  # KV v2 nests twice.
        except (KeyError, TypeError) as exc:
            raise KeyError(
                f"vault response missing 'data.data' for {ref.uri!r}"
            ) from exc

        if field is None:
            value = json.dumps(data, sort_keys=True, separators=(",", ":"))
        else:
            if field not in data:
                raise KeyError(f"vault secret {ref.uri!r} has no field {field!r}")
            value = data[field]
            if not isinstance(value, str):
                # Coerce non-string KV values (int, bool) to their JSON form so
                # callers get a stable type. Nested objects are stringified too.
                value = json.dumps(value, sort_keys=True, separators=(",", ":"))

        self._cache[ref.uri] = value
        return value

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _build_client(self, token: str) -> Any:
        if self._client_factory is not None:
            factory = self._client_factory
            return factory(self._url, token)  # type: ignore[operator]
        import hvac

        return hvac.Client(url=self._url, token=token)

    def _read_secret(self, mount: str, path: str, token: str) -> dict[str, Any]:
        client = self._build_client(token)
        payload: dict[str, Any] = client.secrets.kv.v2.read_secret_version(
            path=path,
            mount_point=mount,
        )
        return payload


__all__ = [
    "SecretURIError",
    "StaticTokenProvider",
    "TokenProvider",
    "VaultSecretResolver",
    "parse_vault_uri",
]