"""Tests for the Vault-backed secret resolver (Slice 2.6).

The URI parsing and cache/coercion logic run without ``hvac`` \u2014 they
exercise pure-Python code paths. The Vault-integration tests use a
fake ``Client`` injected via ``client_factory``; that lets us cover
the KV v2 read path, the ``asyncio.to_thread`` boundary, and the
error shapes without installing hvac.

An always-on protocol conformance test pins that
``VaultSecretResolver`` satisfies ``cf_sdk.SecretResolver`` \u2014 same
guardrail as the checkpoint-store tests.
"""

from __future__ import annotations

from typing import Any

import pytest
from cf_core import SecretRef
from cf_sdk import SecretResolver
from runtime_worker.secrets import (
    SecretURIError,
    StaticTokenProvider,
    VaultSecretResolver,
    parse_vault_uri,
)

# ---------------------------------------------------------------------------
# URI parsing
# ---------------------------------------------------------------------------


class TestParseVaultURI:
    def test_full_uri_with_field(self) -> None:
        mount, path, field = parse_vault_uri(
            "vault://kv/data/tenants/acme/connectors/salesforce/prod#token"
        )
        assert mount == "kv"
        assert path == "tenants/acme/connectors/salesforce/prod"
        assert field == "token"

    def test_uri_without_field(self) -> None:
        mount, path, field = parse_vault_uri(
            "vault://kv/data/tenants/acme/connectors/echo/default"
        )
        assert mount == "kv"
        assert path == "tenants/acme/connectors/echo/default"
        assert field is None

    def test_alternate_kv_mount(self) -> None:
        mount, path, _ = parse_vault_uri("vault://secret/data/foo/bar#k")
        assert mount == "secret"
        assert path == "foo/bar"

    def test_missing_data_prefix_is_rejected(self) -> None:
        # KV v2 always requires the /data/ prefix; missing it means the
        # caller passed a v1 path or forgot the KV v2 convention.
        with pytest.raises(SecretURIError):
            parse_vault_uri("vault://kv/tenants/acme/connectors/echo/default")

    def test_non_vault_scheme_is_rejected(self) -> None:
        with pytest.raises(SecretURIError):
            parse_vault_uri("https://kv/data/foo")

    def test_missing_mount_is_rejected(self) -> None:
        with pytest.raises(SecretURIError):
            parse_vault_uri("vault:///data/foo")

    def test_missing_path_is_rejected(self) -> None:
        with pytest.raises(SecretURIError):
            parse_vault_uri("vault://kv/data/")


# ---------------------------------------------------------------------------
# StaticTokenProvider
# ---------------------------------------------------------------------------


async def test_static_token_provider_returns_token() -> None:
    provider = StaticTokenProvider("s.abc123")
    assert await provider.token() == "s.abc123"


def test_static_token_provider_rejects_empty() -> None:
    with pytest.raises(ValueError):
        StaticTokenProvider("")


# ---------------------------------------------------------------------------
# Fake hvac client for VaultSecretResolver tests
# ---------------------------------------------------------------------------


class _FakeKVv2:
    def __init__(self, store: dict[str, dict[str, Any]]) -> None:
        self._store = store
        self.calls: list[tuple[str, str, str]] = []  # (path, mount, token)

    def read_secret_version(
        self,
        *,
        path: str,
        mount_point: str,
    ) -> dict[str, Any]:
        # ``token`` is captured via the closure in _FakeClient.
        self.calls.append((path, mount_point, ""))
        if path not in self._store:
            raise KeyError(f"no secret at {path!r}")
        return {"data": {"data": self._store[path]}}


class _FakeKV:
    def __init__(self, v2: _FakeKVv2) -> None:
        self.v2 = v2


class _FakeSecretsAPI:
    def __init__(self, kv: _FakeKV) -> None:
        self.kv = kv


class _FakeClient:
    def __init__(self, url: str, token: str, store: dict[str, dict[str, Any]]) -> None:
        self.url = url
        self.token = token
        self.secrets = _FakeSecretsAPI(_FakeKV(_FakeKVv2(store)))


def _factory(store: dict[str, dict[str, Any]]) -> Any:
    def make(url: str, token: str) -> _FakeClient:
        return _FakeClient(url, token, store)

    return make


# ---------------------------------------------------------------------------
# Protocol conformance
# ---------------------------------------------------------------------------


def test_vault_resolver_satisfies_secret_resolver_protocol() -> None:
    resolver = VaultSecretResolver(
        url="http://vault.local:8200",
        token_provider=StaticTokenProvider("s.abc"),
        client_factory=_factory({}),
    )
    assert isinstance(resolver, SecretResolver)


# ---------------------------------------------------------------------------
# VaultSecretResolver.resolve
# ---------------------------------------------------------------------------


async def test_resolve_returns_named_field() -> None:
    store = {
        "tenants/acme/connectors/salesforce/prod": {"token": "top-secret", "user": "svc"},
    }
    resolver = VaultSecretResolver(
        url="http://vault.local:8200",
        token_provider=StaticTokenProvider("s.abc"),
        client_factory=_factory(store),
    )
    ref = SecretRef(uri="vault://kv/data/tenants/acme/connectors/salesforce/prod#token")
    assert await resolver.resolve(ref) == "top-secret"


async def test_resolve_returns_whole_payload_when_no_field() -> None:
    store = {"tenants/acme/connectors/echo/default": {"a": 1, "b": 2}}
    resolver = VaultSecretResolver(
        url="http://vault.local:8200",
        token_provider=StaticTokenProvider("s.abc"),
        client_factory=_factory(store),
    )
    ref = SecretRef(uri="vault://kv/data/tenants/acme/connectors/echo/default")
    payload = await resolver.resolve(ref)
    # Canonical JSON \u2014 keys sorted, no whitespace.
    assert payload == '{"a":1,"b":2}'


async def test_resolve_coerces_non_string_field_to_json() -> None:
    store = {"tenants/acme/connectors/echo/default": {"port": 5432}}
    resolver = VaultSecretResolver(
        url="http://vault.local:8200",
        token_provider=StaticTokenProvider("s.abc"),
        client_factory=_factory(store),
    )
    ref = SecretRef(uri="vault://kv/data/tenants/acme/connectors/echo/default#port")
    assert await resolver.resolve(ref) == "5432"


async def test_resolve_raises_key_error_for_missing_field() -> None:
    store = {"tenants/acme/connectors/echo/default": {"token": "x"}}
    resolver = VaultSecretResolver(
        url="http://vault.local:8200",
        token_provider=StaticTokenProvider("s.abc"),
        client_factory=_factory(store),
    )
    ref = SecretRef(uri="vault://kv/data/tenants/acme/connectors/echo/default#missing")
    with pytest.raises(KeyError):
        await resolver.resolve(ref)


async def test_resolve_caches_repeated_lookups() -> None:
    store = {"tenants/acme/connectors/echo/default": {"token": "x"}}
    factory = _factory(store)
    captured: list[_FakeClient] = []

    def wrap(url: str, token: str) -> _FakeClient:
        client = factory(url, token)
        captured.append(client)
        return client

    resolver = VaultSecretResolver(
        url="http://vault.local:8200",
        token_provider=StaticTokenProvider("s.abc"),
        client_factory=wrap,
    )
    ref = SecretRef(uri="vault://kv/data/tenants/acme/connectors/echo/default#token")

    v1 = await resolver.resolve(ref)
    v2 = await resolver.resolve(ref)
    assert v1 == v2 == "x"
    # Only one hvac client should have been built \u2014 the second call is
    # a pure cache hit and never touches the factory.
    assert len(captured) == 1


async def test_resolve_uses_current_token_from_provider() -> None:
    """Each miss re-fetches the token so short-lived SVIDs stay honoured."""

    store = {"tenants/acme/connectors/echo/default": {"token": "x"}}
    tokens = iter(["t1", "t2"])

    class RotatingProvider:
        async def token(self) -> str:
            return next(tokens)

    seen_tokens: list[str] = []

    def factory(url: str, token: str) -> _FakeClient:
        seen_tokens.append(token)
        return _FakeClient(url, token, store)

    resolver = VaultSecretResolver(
        url="http://vault.local:8200",
        token_provider=RotatingProvider(),
        client_factory=factory,
    )
    ref1 = SecretRef(uri="vault://kv/data/tenants/acme/connectors/echo/default#token")
    ref2 = SecretRef(
        uri="vault://kv/data/tenants/acme/connectors/other/default#token",
    )
    await resolver.resolve(ref1)
    # First call served from network \u2014 token t1 fetched. Second lookup
    # of a different URI causes a fresh fetch \u2014 token t2.
    store["tenants/acme/connectors/other/default"] = {"token": "y"}
    await resolver.resolve(ref2)

    assert seen_tokens == ["t1", "t2"]
