"""Workstream C: ingestion Vault KV v2 resolver tests (offline, fake client).

Covers URI parsing, a KV v2 read via an injected fake ``hvac`` client (so no
Vault is needed), per-ref caching, error branches, and the env-driven
constructor's fall-back-to-in-memory behaviour.
"""

from __future__ import annotations

from typing import Any

import pytest
from cf_core import SecretRef
from ingestion.vault_secrets import (
    VAULT_ADDR_ENV,
    VAULT_TOKEN_ENV,
    SecretURIError,
    VaultSecretResolver,
    parse_vault_uri,
    resolver_from_env,
)


class _FakeKvV2:
    def __init__(self, payload: dict[str, Any], calls: list[tuple[str, str]]) -> None:
        self._payload = payload
        self._calls = calls

    def read_secret_version(self, *, path: str, mount_point: str) -> dict[str, Any]:
        self._calls.append((mount_point, path))
        return self._payload


class _FakeClient:
    def __init__(self, payload: dict[str, Any], calls: list[tuple[str, str]]) -> None:
        self.secrets = type("S", (), {"kv": type("K", (), {})()})()
        self.secrets.kv.v2 = _FakeKvV2(payload, calls)


def _factory(payload: dict[str, Any], calls: list[tuple[str, str]]):
    def make(_url: str, _token: str) -> _FakeClient:
        return _FakeClient(payload, calls)

    return make


def test_parse_vault_uri_splits_mount_path_field() -> None:
    mount, path, field = parse_vault_uri(
        "vault://secret/data/tenants/dev/connectors/aws-s3/aws-s3-demo#access_key_id"
    )
    assert mount == "secret"
    assert path == "tenants/dev/connectors/aws-s3/aws-s3-demo"
    assert field == "access_key_id"


@pytest.mark.parametrize(
    "bad",
    [
        "https://example.com",
        "vault://#field",
        "vault://secret/tenants/x",  # missing /data/ prefix
    ],
)
def test_parse_vault_uri_rejects_malformed(bad: str) -> None:
    with pytest.raises(SecretURIError):
        parse_vault_uri(bad)


@pytest.mark.asyncio
async def test_resolve_reads_field_and_caches() -> None:
    calls: list[tuple[str, str]] = []
    payload = {"data": {"data": {"access_key_id": "AKIA123", "secret": "s3cr3t"}}}
    resolver = VaultSecretResolver(
        url="http://vault:8200", token="t", client_factory=_factory(payload, calls)
    )
    ref = SecretRef(
        uri="vault://secret/data/tenants/dev/connectors/aws-s3/aws-s3-demo#access_key_id"
    )
    assert await resolver.resolve(ref) == "AKIA123"
    # Second resolve is served from cache — no extra Vault read.
    assert await resolver.resolve(ref) == "AKIA123"
    assert len(calls) == 1
    assert calls[0] == ("secret", "tenants/dev/connectors/aws-s3/aws-s3-demo")


@pytest.mark.asyncio
async def test_resolve_missing_field_raises_keyerror() -> None:
    payload = {"data": {"data": {"other": "x"}}}
    resolver = VaultSecretResolver(
        url="http://vault:8200", token="t", client_factory=_factory(payload, [])
    )
    with pytest.raises(KeyError):
        await resolver.resolve(SecretRef(uri="vault://secret/data/p#nope"))


def test_resolver_from_env_returns_none_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(VAULT_ADDR_ENV, raising=False)
    assert resolver_from_env() is None


def test_resolver_from_env_raises_when_token_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(VAULT_ADDR_ENV, "http://vault:8200")
    monkeypatch.delenv(VAULT_TOKEN_ENV, raising=False)
    with pytest.raises(ValueError, match="refusing"):
        resolver_from_env()
