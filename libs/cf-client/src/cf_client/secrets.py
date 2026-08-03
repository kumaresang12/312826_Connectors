"""Secret resolvers for local/in-process execution.

Remote mode never needs these — the platform resolves ``vault://`` refs
server-side. Local mode does, so we ship:

- :class:`MappingSecretResolver` — a dict-backed resolver for tests / dev
  (map a ``vault://`` URI straight to its value).
- :class:`VaultSecretResolver` — a HashiCorp Vault KV-v2 resolver, byte-for-
  byte compatible with the platform's ``vault://<mount>/data/<path>#field``
  convention (needs the ``[vault]`` extra for ``hvac``).
- :func:`resolver_from_env` — build a Vault resolver from ``CF_VAULT_ADDR`` /
  ``CF_VAULT_TOKEN``, or ``None`` when unset.

``InMemorySecretResolver`` is re-exported from ``cf_sdk`` for convenience.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any
from urllib.parse import urlparse

from cf_core import SecretRef
from cf_sdk import InMemorySecretResolver

log = logging.getLogger(__name__)

VAULT_ADDR_ENV = "CF_VAULT_ADDR"
VAULT_TOKEN_ENV = "CF_VAULT_TOKEN"

_KV2_PREFIX = "/data/"


class SecretURIError(ValueError):
    """Raised when a ``vault://`` URI can't be parsed into a KV-v2 lookup."""


class MappingSecretResolver:
    """Resolve ``vault://`` refs from an in-process ``{uri: value}`` mapping."""

    __slots__ = ("_mapping",)

    def __init__(self, mapping: dict[str, str]) -> None:
        self._mapping = dict(mapping)

    async def resolve(self, ref: SecretRef) -> str:
        try:
            return self._mapping[ref.uri]
        except KeyError as exc:
            raise KeyError(f"no secret mapped for {ref.uri!r}") from exc


def parse_vault_uri(uri: str) -> tuple[str, str, str | None]:
    """Split ``vault://mount/data/path#field`` into ``(mount, path, field)``."""
    if not uri.startswith("vault://"):
        raise SecretURIError(f"not a vault URI: {uri!r}")
    parsed = urlparse(uri)
    mount = parsed.netloc
    if not mount:
        raise SecretURIError(f"vault URI missing mount: {uri!r}")
    if not parsed.path.startswith(_KV2_PREFIX):
        raise SecretURIError(f"vault URI must use KV v2 '/data/' prefix: {uri!r}")
    secret_path = parsed.path[len(_KV2_PREFIX) :]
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
            raise KeyError(f"vault response missing 'data.data' for {ref.uri!r}") from exc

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
        import hvac  # noqa: PLC0415 - optional [vault] dep, imported lazily

        return hvac.Client(url=self._url, token=self._token)

    def _read_secret(self, mount: str, path: str) -> dict[str, Any]:
        client = self._build_client()
        payload: dict[str, Any] = client.secrets.kv.v2.read_secret_version(
            path=path, mount_point=mount
        )
        return payload


def resolver_from_env() -> VaultSecretResolver | None:
    """Build a :class:`VaultSecretResolver` from env, or ``None`` if unset."""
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
            "%s is set but hvac is not installed; install cf-client[vault]",
            VAULT_ADDR_ENV,
        )
        return None
    return VaultSecretResolver(url=url, token=token)


__all__ = [
    "InMemorySecretResolver",
    "MappingSecretResolver",
    "SecretURIError",
    "VaultSecretResolver",
    "parse_vault_uri",
    "resolver_from_env",
]
