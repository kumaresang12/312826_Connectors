"""Vault-backed ``SecretResolver`` for the ingestion worker.

Workstream C: a *real* backfill needs the connector's live credentials, and
those are stored as ``vault://`` refs on the connection (e.g. the S3
``access_key_id`` / ``secret_access_key``). The worker's bootstrap previously
defaulted to an in-memory resolver, which can resolve nothing — so this module
wires the same direct-KV read the runtime worker uses.

URI convention (platform-wide, identical to ``runtime_worker.secrets``)
-----------------------------------------------------------------------
``vault://<mount>/data/tenants/{tenant}/connectors/{connector}/{connection}#field``

- ``<mount>`` is a KV v2 mount (``secret`` in the dev stack). ``/data/`` is KV
  v2's read-path prefix; ``#field`` names a single key in the payload.

Posture
-------
- **Injected at registry-build time, reused across runs.** Unlike the runtime
  worker's per-``RunContext`` resolver, the ingestion registry binds one
  resolver per connection; values are cached in-process only (never persisted,
  never logged).
- **Async wrapper around sync hvac** via ``asyncio.to_thread`` so a slow Vault
  read never starves the worker event loop.
- **hvac is optional** (root ``dev`` extra). :func:`resolver_from_env` returns
  ``None`` when Vault isn't configured (or hvac is missing), letting the
  bootstrap fall back to the in-memory resolver for a credential-free dev boot.

This intentionally mirrors ``runtime_worker.secrets.VaultSecretResolver``; the
two should be consolidated into a shared lib (e.g. ``cf-sdk[vault]``) once a
second consumer beyond these two exists.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any
from urllib.parse import urlparse

from cf_core import SecretRef

log = logging.getLogger(__name__)

#: Env the compose ``ingestion-worker`` service sets to point at the dev Vault.
VAULT_ADDR_ENV = "CF_INGEST_VAULT_ADDR"
VAULT_TOKEN_ENV = "CF_INGEST_VAULT_TOKEN"


class SecretURIError(ValueError):
    """Raised when a ``vault://`` URI can't be parsed into a KV v2 lookup."""


def parse_vault_uri(uri: str) -> tuple[str, str, str | None]:
    """Split ``vault://mount/data/path#field`` into ``(mount, path, field)``."""
    if not uri.startswith("vault://"):
        raise SecretURIError(f"not a vault URI: {uri!r}")
    parsed = urlparse(uri)
    mount = parsed.netloc
    if not mount:
        raise SecretURIError(f"vault URI missing mount: {uri!r}")
    if not parsed.path.startswith("/data/"):
        raise SecretURIError(f"vault URI must use KV v2 '/data/' prefix: {uri!r}")
    secret_path = parsed.path[len("/data/") :]
    if not secret_path:
        raise SecretURIError(f"vault URI missing secret path: {uri!r}")
    return mount, secret_path, parsed.fragment or None


class VaultSecretResolver:
    """``SecretResolver`` backed by HashiCorp Vault KV v2 (static token)."""

    __slots__ = ("_cache", "_client_factory", "_token", "_url")

    def __init__(
        self,
        *,
        url: str,
        token: str,
        client_factory: Any | None = None,
    ) -> None:
        if not url:
            raise ValueError("vault url must be non-empty")
        if not token:
            raise ValueError("vault token must be non-empty")
        self._url = url
        self._token = token
        self._client_factory = client_factory
        self._cache: dict[str, str] = {}

    async def resolve(self, ref: SecretRef) -> str:
        if ref.uri in self._cache:
            return self._cache[ref.uri]

        mount, path, field = parse_vault_uri(ref.uri)
        payload = await asyncio.to_thread(self._read_secret, mount, path)
        try:
            data = payload["data"]["data"]  # KV v2 nests twice.
        except (KeyError, TypeError) as exc:
            raise KeyError(
                f"vault response missing 'data.data' for {ref.uri!r}"
            ) from exc

        if field is None:
            value = json.dumps(data, sort_keys=True, separators=(",", ":"))
        elif field not in data:
            raise KeyError(f"vault secret {ref.uri!r} has no field {field!r}")
        else:
            raw = data[field]
            value = (
                raw
                if isinstance(raw, str)
                else json.dumps(raw, sort_keys=True, separators=(",", ":"))
            )

        self._cache[ref.uri] = value
        return value

    def _build_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory(self._url, self._token)
        import hvac  # noqa: PLC0415 - optional dep, imported lazily

        return hvac.Client(url=self._url, token=self._token)

    def _read_secret(self, mount: str, path: str) -> dict[str, Any]:
        client = self._build_client()
        payload: dict[str, Any] = client.secrets.kv.v2.read_secret_version(
            path=path, mount_point=mount
        )
        return payload


def resolver_from_env() -> VaultSecretResolver | None:
    """Build a :class:`VaultSecretResolver` from env, or ``None`` if unset.

    Returns ``None`` (so the bootstrap keeps its in-memory default) when the
    Vault address isn't configured or ``hvac`` isn't installed — a
    credential-free dev boot still discovers + registers corpora. Raises when
    an address is set but the token is empty (refusing an unauthenticated
    client is safer than silently failing every resolve).
    """
    url = os.environ.get(VAULT_ADDR_ENV, "").strip()
    if not url:
        return None
    token = os.environ.get(VAULT_TOKEN_ENV, "").strip()
    if not token:
        raise ValueError(
            f"{VAULT_ADDR_ENV} is set but {VAULT_TOKEN_ENV} is empty; refusing "
            "to build an unauthenticated Vault client"
        )
    try:
        import hvac  # noqa: F401, PLC0415 - presence probe
    except ImportError:
        log.warning(
            "%s is set but hvac is not installed; falling back to the "
            "in-memory resolver (no vault:// ref will resolve)",
            VAULT_ADDR_ENV,
        )
        return None
    return VaultSecretResolver(url=url, token=token)


__all__ = [
    "SecretURIError",
    "VaultSecretResolver",
    "parse_vault_uri",
    "resolver_from_env",
]
