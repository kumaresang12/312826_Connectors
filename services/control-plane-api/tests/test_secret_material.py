"""Tests for the write-through credential path (`POST /v1/secrets/material`).

The invariant under test throughout: the control plane forwards secret
*values* to Vault and returns only ``vault://`` refs — it never persists,
echoes, or audits a value.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from control_plane_api.app import create_app
from control_plane_api.opa import AllowAllOPAClient
from control_plane_api.repository import InMemoryRepository
from control_plane_api.settings import get_settings
from httpx import ASGITransport, AsyncClient

VAULT_URL = "http://vault.test:8200"
PATH = "tenants/acme/connectors/servicenow/acme-snow-dev"


class _Vault:
    """Recording Vault KV v2 stub."""

    def __init__(
        self,
        *,
        existing: dict[str, Any] | None = None,
        version: int = 0,
        write_status: int = 200,
        read_status: int | None = None,
    ) -> None:
        self.existing = existing
        self.version = version
        self.write_status = write_status
        self.read_status = read_status
        self.writes: list[dict[str, Any]] = []
        self.paths: list[str] = []
        self.tokens: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.tokens.append(request.headers.get("X-Vault-Token", ""))
        self.paths.append(request.url.path)
        if request.method == "GET":
            if self.read_status is not None:
                return httpx.Response(self.read_status, json={"errors": []})
            if self.existing is None:
                return httpx.Response(404, json={"errors": []})
            return httpx.Response(
                200,
                json={
                    "data": {
                        "data": self.existing,
                        "metadata": {"version": self.version},
                    }
                },
            )
        if request.method == "POST":
            self.writes.append(json.loads(request.content))
            if self.write_status >= 400:
                return httpx.Response(
                    self.write_status,
                    json={"errors": ["check-and-set parameter did not match"]},
                )
            return httpx.Response(200, json={"data": {"version": self.version + 1}})
        return httpx.Response(500, json={"errors": ["unexpected"]})


@asynccontextmanager
async def _stack(
    monkeypatch: pytest.MonkeyPatch,
    vault: _Vault | None,
    *,
    url: str | None = VAULT_URL,
    token: str | None = "cf-dev-token",
) -> AsyncIterator[AsyncClient]:
    """Build a control plane wired to the Vault stub (or to nothing)."""
    if url:
        monkeypatch.setenv("CF_CONTROL_VAULT_URL", url)
    else:
        monkeypatch.delenv("CF_CONTROL_VAULT_URL", raising=False)
    if token:
        monkeypatch.setenv("CF_CONTROL_VAULT_TOKEN", token)
    else:
        monkeypatch.delenv("CF_CONTROL_VAULT_TOKEN", raising=False)
    monkeypatch.setenv("CF_CONTROL_VAULT_KV_MOUNT", "secret")
    get_settings.cache_clear()
    try:
        app = create_app(
            repository=InMemoryRepository(), opa_client=AllowAllOPAClient()
        )
        if vault is not None:
            app.state.vault_client = httpx.AsyncClient(
                base_url=url or VAULT_URL,
                transport=httpx.MockTransport(vault.handler),
            )
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            await client.post(
                "/v1/tenants", json={"id": "acme", "display_name": "Acme"}
            )
            yield client
        if vault is not None:
            await app.state.vault_client.aclose()
    finally:
        get_settings.cache_clear()


def _body(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tenant_id": "acme",
        "connector": "servicenow",
        "connection": "acme-snow-dev",
        "values": {"token": "s3cr3t", "username": "svc_bot"},
    }
    payload.update(overrides)
    return payload


@pytest.mark.asyncio
async def test_store_writes_to_vault_and_returns_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _Vault()  # nothing stored yet
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post("/v1/secrets/material", json=_body())

    assert resp.status_code == 201
    out = resp.json()
    assert out["path"] == PATH
    assert out["mount"] == "secret"
    assert out["refs"] == {
        "token": f"vault://secret/data/{PATH}#token",
        "username": f"vault://secret/data/{PATH}#username",
    }
    # The values reached Vault...
    assert vault.writes[0]["data"] == {"token": "s3cr3t", "username": "svc_bot"}
    # ...at the canonical path, as a first write (cas=0).
    assert vault.writes[0]["options"] == {"cas": 0}
    assert f"/v1/secret/data/{PATH}" in vault.paths
    # ...and never came back to the caller.
    assert "s3cr3t" not in resp.text
    assert "svc_bot" not in resp.text


@pytest.mark.asyncio
async def test_refs_are_resolvable_by_the_platform_convention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refs we mint must parse under the workers' vault:// parser."""
    from cf_client.secrets import parse_vault_uri

    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post("/v1/secrets/material", json=_body())

    for field, uri in resp.json()["refs"].items():
        mount, path, fragment = parse_vault_uri(uri)
        assert mount == "secret"
        assert path == PATH
        assert fragment == field


@pytest.mark.asyncio
async def test_write_merges_with_existing_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storing one field must not drop its siblings."""
    vault = _Vault(existing={"username": "old_bot", "extra": "keep"}, version=3)
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post(
            "/v1/secrets/material", json=_body(values={"token": "rotated"})
        )

    assert resp.status_code == 201
    assert vault.writes[0]["data"] == {
        "username": "old_bot",
        "extra": "keep",
        "token": "rotated",
    }
    # CAS pinned to the version we read.
    assert vault.writes[0]["options"] == {"cas": 3}
    assert resp.json()["version"] == 4
    # Only the field we wrote is advertised as a ref.
    assert set(resp.json()["refs"]) == {"token"}


@pytest.mark.asyncio
async def test_cas_conflict_is_409(monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _Vault(existing={"token": "a"}, version=2, write_status=400)
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post("/v1/secrets/material", json=_body())
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_caller_supplied_token_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    """X-Vault-Token preserves the 'framework mints nothing' posture."""
    vault = _Vault()
    async with _stack(monkeypatch, vault, token="control-plane-token") as client:
        resp = await client.post(
            "/v1/secrets/material",
            json=_body(),
            headers={"X-Vault-Token": "operator-token"},
        )
    assert resp.status_code == 201
    assert set(vault.tokens) == {"operator-token"}


@pytest.mark.asyncio
async def test_configured_token_is_used_when_header_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _Vault()
    async with _stack(monkeypatch, vault, token="control-plane-token") as client:
        resp = await client.post("/v1/secrets/material", json=_body())
    assert resp.status_code == 201
    assert set(vault.tokens) == {"control-plane-token"}


@pytest.mark.asyncio
async def test_401_when_no_token_available(monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _Vault()
    async with _stack(monkeypatch, vault, token=None) as client:
        resp = await client.post("/v1/secrets/material", json=_body())
    assert resp.status_code == 401
    assert vault.writes == []


@pytest.mark.asyncio
async def test_503_when_vault_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _stack(monkeypatch, None, url=None) as client:
        resp = await client.post("/v1/secrets/material", json=_body())
    assert resp.status_code == 503
    assert resp.json()["code"] == "vault_not_configured"


@pytest.mark.asyncio
async def test_forbidden_from_vault_surfaces_as_403(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _Vault(read_status=403)
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post("/v1/secrets/material", json=_body())
    assert resp.status_code == 403
    assert vault.writes == []


@pytest.mark.asyncio
async def test_missing_tenant_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post(
            "/v1/secrets/material", json=_body(tenant_id="ghost")
        )
    assert resp.status_code == 404
    assert vault.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field",
    ["bad field", "with/slash", "with#hash", "", "a" * 65],
)
async def test_rejects_field_names_unusable_in_a_uri_fragment(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    """Semantic rejection → 400 (422 is FastAPI's request-schema code)."""
    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post(
            "/v1/secrets/material", json=_body(values={field: "x"})
        )
    assert resp.status_code == 400
    assert vault.writes == []


@pytest.mark.asyncio
async def test_rejects_empty_value(monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post(
            "/v1/secrets/material", json=_body(values={"token": ""})
        )
    assert resp.status_code == 400
    assert vault.writes == []


@pytest.mark.asyncio
async def test_rejects_empty_values_map(monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post("/v1/secrets/material", json=_body(values={}))
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_path_is_derived_not_caller_controlled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A caller cannot smuggle a path — extra keys are rejected outright."""
    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        resp = await client.post(
            "/v1/secrets/material", json=_body(path="tenants/other/escape")
        )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_stored_refs_appear_in_the_metadata_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        await client.post("/v1/secrets/material", json=_body())
        listed = await client.get("/v1/secrets/refs", params={"tenant_id": "acme"})

    aliases = {row["alias"]: row["uri"] for row in listed.json()}
    assert aliases["acme-snow-dev-token"] == f"vault://secret/data/{PATH}#token"
    assert aliases["acme-snow-dev-username"] == f"vault://secret/data/{PATH}#username"


@pytest.mark.asyncio
async def test_ref_registration_does_not_duplicate_the_connector_create_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storing then creating the connection must leave ONE row per field.

    `POST /v1/connectors` registers the `vault://` values it finds in a
    config, so the wizard hits the registry twice for the same credential.
    Sharing the alias builder is what keeps that from doubling up.
    """
    from control_plane_api.routers.connectors import _secret_alias

    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        stored = await client.post("/v1/secrets/material", json=_body())
        refs = stored.json()["refs"]
        listed = await client.get("/v1/secrets/refs", params={"tenant_id": "acme"})

    aliases = [row["alias"] for row in listed.json()]
    assert sorted(aliases) == sorted(
        _secret_alias("acme-snow-dev", field) for field in refs
    )
    assert len(aliases) == len(set(aliases))


@pytest.mark.asyncio
async def test_registered_aliases_satisfy_the_public_alias_grammar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refs minted here must be creatable via POST /v1/secrets/refs too."""
    from control_plane_api.schemas import SecretRefCreate

    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        await client.post(
            "/v1/secrets/material",
            json=_body(connection="a.weird_name-01", values={"api.key": "x"}),
        )
        listed = await client.get("/v1/secrets/refs", params={"tenant_id": "acme"})

    for row in listed.json():
        # Round-trips through the public DTO without a validation error.
        SecretRefCreate(tenant_id="acme", alias=row["alias"], uri=row["uri"])


@pytest.mark.asyncio
async def test_repeat_store_does_not_conflict_on_ref_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-storing (rotating) the same field must not 409 on the alias."""
    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        first = await client.post("/v1/secrets/material", json=_body())
        second = await client.post("/v1/secrets/material", json=_body())
    assert first.status_code == 201
    assert second.status_code == 201


@pytest.mark.asyncio
async def test_audit_records_field_names_but_never_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        await client.post("/v1/secrets/material", json=_body())
        audit = await client.get("/v1/audit", params={"tenant_id": "acme"})

    raw = audit.text
    assert "secret_material.store" in raw
    assert "token" in raw  # the field NAME is recorded
    assert "s3cr3t" not in raw  # the VALUE never is
    assert "svc_bot" not in raw


@pytest.mark.asyncio
async def test_skip_ref_registration_when_opted_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _Vault()
    async with _stack(monkeypatch, vault) as client:
        await client.post(
            "/v1/secrets/material", json=_body(register_refs=False)
        )
        listed = await client.get("/v1/secrets/refs", params={"tenant_id": "acme"})
    assert listed.json() == []
