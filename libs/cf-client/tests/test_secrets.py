from __future__ import annotations

import pytest
from cf_client.secrets import (
    MappingSecretResolver,
    SecretURIError,
    VaultSecretResolver,
    parse_vault_uri,
)
from cf_core import SecretRef


def test_parse_vault_uri_splits_mount_path_field() -> None:
    assert parse_vault_uri("vault://secret/data/tenants/dev/x#token") == (
        "secret",
        "tenants/dev/x",
        "token",
    )


def test_parse_vault_uri_without_field() -> None:
    assert parse_vault_uri("vault://secret/data/x") == ("secret", "x", None)


def test_parse_vault_uri_rejects_non_vault() -> None:
    with pytest.raises(SecretURIError):
        parse_vault_uri("https://secret/data/x#token")


def test_parse_vault_uri_rejects_non_kv2_prefix() -> None:
    with pytest.raises(SecretURIError):
        parse_vault_uri("vault://secret/tenants/dev/x#token")


async def test_mapping_resolver_returns_mapped_value() -> None:
    resolver = MappingSecretResolver({"vault://a#b": "value"})
    assert await resolver.resolve(SecretRef(uri="vault://a#b")) == "value"


async def test_mapping_resolver_raises_on_miss() -> None:
    resolver = MappingSecretResolver({})
    with pytest.raises(KeyError):
        await resolver.resolve(SecretRef(uri="vault://a#b"))


class _FakeVaultClient:
    def __init__(self) -> None:
        self.reads = 0

    class _KV:
        def __init__(self, outer: _FakeVaultClient) -> None:
            self._outer = outer

        def read_secret_version(self, path: str, mount_point: str) -> dict:
            self._outer.reads += 1
            return {"data": {"data": {"token": "s3cr3t", "n": 7}}}

    @property
    def secrets(self):
        kv2 = _FakeVaultClient._KV(self)
        return type("S", (), {"kv": type("K", (), {"v2": kv2})()})()


async def test_vault_resolver_reads_field_and_caches() -> None:
    client = _FakeVaultClient()
    resolver = VaultSecretResolver(
        url="http://vault", token="t", client_factory=lambda _u, _t: client
    )
    ref = SecretRef(uri="vault://secret/data/x#token")
    assert await resolver.resolve(ref) == "s3cr3t"
    assert await resolver.resolve(ref) == "s3cr3t"  # cache hit
    assert client.reads == 1


async def test_vault_resolver_serialises_whole_payload_when_no_field() -> None:
    resolver = VaultSecretResolver(
        url="http://vault", token="t", client_factory=lambda _u, _t: _FakeVaultClient()
    )
    value = await resolver.resolve(SecretRef(uri="vault://secret/data/x"))
    assert value == '{"n":7,"token":"s3cr3t"}'
