"""Workstream C, slice C-1b: live worker bootstrap tests (offline).

Covers the three bootstrap steps without a live control-plane or Temporal:

1. ``fetch_connections`` against a fake httpx transport (real /v1/connectors
   JSON shape, config split into values + vault refs).
2. ``discover_plugins`` skipping malformed entry points.
3. ``build_registry`` grouping multi-tenant connections into one tenant-aware
   provider per (connector, corpus), and skipping connectors with no plugin /
   no declared ingestion corpora — then a real end-to-end ingest through the
   built registry.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from cf_connector_servicenow import ServiceNowConnector
from cf_connector_servicenow.connector import HTTPResponse
from ingestion import IngestRequest, InMemoryEnterpriseMemory, run_ingestion
from ingestion.bootstrap import (
    ConnectionInfo,
    build_registry,
    discover_plugins,
    fetch_connections,
    partition_config,
)

# ---------------------------------------------------------------------------
# partition_config
# ---------------------------------------------------------------------------


def test_partition_config_splits_vault_refs() -> None:
    values, refs = partition_config(
        {
            "instance_url": "https://x.service-now.com",
            "page_size": 100,
            "client_secret": "vault://kv/data/tenants/acme/servicenow#client_secret",
        }
    )
    assert values == {"instance_url": "https://x.service-now.com", "page_size": 100}
    assert refs == {
        "client_secret": "vault://kv/data/tenants/acme/servicenow#client_secret"
    }


# ---------------------------------------------------------------------------
# fetch_connections
# ---------------------------------------------------------------------------


def _instance_row(
    *, name: str, tenant: str, package: str = "servicenow", version: str = "0.1.0"
) -> dict[str, Any]:
    return {
        "id": f"ci-{name}",
        "tenant_id": tenant,
        "name": name,
        "package_name": package,
        "package_version": version,
        "display_name": name,
        "default_capability": "sync_kb",
        "config": {
            "instance_url": f"https://{tenant}.service-now.com",
            "client_id": "cid",
            "grant_type": "client_credentials",
            "client_secret": f"vault://kv/data/tenants/{tenant}/servicenow#client_secret",
        },
        "state": "active",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }


async def test_fetch_connections_parses_and_splits() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(
            200,
            json=[
                _instance_row(name="snow-acme", tenant="acme"),
                _instance_row(name="snow-globex", tenant="globex"),
            ],
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        base_url="http://cp", transport=transport
    ) as client:
        conns = await fetch_connections("http://cp", client=client)

    assert "state=active" in captured["url"]
    assert [c.name for c in conns] == ["snow-acme", "snow-globex"]
    acme = conns[0]
    assert acme.id == "ci-snow-acme"  # the UUID the console keys runs by
    assert acme.connector == "servicenow"
    assert acme.connector_version == "0.1.0"
    assert "client_secret" in acme.secret_refs
    assert "client_secret" not in acme.config_values
    assert acme.config_values["instance_url"] == "https://acme.service-now.com"


# ---------------------------------------------------------------------------
# discover_plugins
# ---------------------------------------------------------------------------


class _FakeEP:
    def __init__(self, name: str, obj: object, *, boom: bool = False) -> None:
        self.name = name
        self._obj = obj
        self._boom = boom

    def load(self) -> object:
        if self._boom:
            raise ImportError("bad wheel")
        return self._obj


def test_discover_plugins_skips_bad_entry_points() -> None:
    eps = [
        _FakeEP("servicenow", ServiceNowConnector),
        _FakeEP("broken", object, boom=True),
        _FakeEP("not_a_plugin", object),  # loads, but not a ConnectorPlugin
    ]
    plugins = discover_plugins(entry_points=eps)  # type: ignore[arg-type]
    assert set(plugins) == {"servicenow"}
    assert plugins["servicenow"] is ServiceNowConnector


# ---------------------------------------------------------------------------
# build_registry
# ---------------------------------------------------------------------------


def _snow_connection(tenant: str, name: str) -> ConnectionInfo:
    return ConnectionInfo(
        id=f"id-{name}",
        tenant=tenant,
        name=name,
        connector="servicenow",
        connector_version="0.1.0",
        config_values={
            "instance_url": f"https://{tenant}.service-now.com",
            "client_id": "cid",
            "grant_type": "client_credentials",
            "page_size": 200,
        },
        secret_refs={
            "client_secret": f"vault://kv/data/tenants/{tenant}/servicenow#client_secret"
        },
    )


async def test_build_registry_groups_tenants_and_skips_unknown() -> None:
    connections = [
        _snow_connection("acme", "snow-acme"),
        _snow_connection("globex", "snow-globex"),
        # A connector with no installed plugin -> skipped.
        ConnectionInfo(
            id="id-ghost",
            tenant="acme",
            name="ghost",
            connector="does-not-exist",
            connector_version="1.0.0",
            config_values={},
            secret_refs={},
        ),
    ]
    plugins = {"servicenow": ServiceNowConnector}

    registry, registrations = await build_registry(
        memory=InMemoryEnterpriseMemory(),
        connections=connections,
        plugins=plugins,
    )

    # One registration for (servicenow, kb_knowledge) covering BOTH tenants.
    assert len(registrations) == 1
    reg = registrations[0]
    assert (reg.connector, reg.corpus) == ("servicenow", "kb_knowledge")
    assert reg.capability == "sync_kb"
    assert reg.tenants == ("acme", "globex")
    assert set(reg.connections) == {"snow-acme", "snow-globex"}

    # Registry resolves the corpus and the provider is tenant-aware.
    entry = registry.resolve("servicenow", "kb_knowledge")
    assert entry.provider.tenants == ("acme", "globex")  # type: ignore[attr-defined]


async def test_build_registry_refreshes_existing_in_place() -> None:
    # Gap #1: the periodic reconcile loop re-runs build_registry against the
    # SAME registry so a connection created after boot becomes ingestible
    # without a worker restart.
    plugins = {"servicenow": ServiceNowConnector}
    memory = InMemoryEnterpriseMemory()

    registry, _ = await build_registry(
        memory=memory,
        connections=[_snow_connection("acme", "snow-acme")],
        plugins=plugins,
    )
    entry = registry.resolve("servicenow", "kb_knowledge")
    assert entry.provider.tenants == ("acme",)  # type: ignore[attr-defined]

    # A second connection appears; refresh the SAME registry object.
    same_registry, registrations = await build_registry(
        memory=memory,
        connections=[
            _snow_connection("acme", "snow-acme"),
            _snow_connection("globex", "snow-globex"),
        ],
        plugins=plugins,
        registry=registry,
    )
    assert same_registry is registry  # populated in place, not replaced
    refreshed = registry.resolve("servicenow", "kb_knowledge")
    # The new tenant is now bound on the live provider the worker resolves.
    assert refreshed.provider.tenants == ("acme", "globex")  # type: ignore[attr-defined]
    assert registrations[0].tenants == ("acme", "globex")


class _FakeSnowHTTP:
    """ServiceNow token + one-KB-page transport keyed by instance host."""

    async def post(self, url: str, **_: Any) -> HTTPResponse:
        return HTTPResponse(status_code=200, body={"access_token": "t"})

    async def get(
        self, url: str, *, params: dict[str, Any] | None = None, **_: Any
    ) -> HTTPResponse:
        offset = int((params or {}).get("sysparm_offset", 0))
        rows = (
            [
                {
                    "sys_id": "a1",
                    "sys_updated_on": "2024-01-01 00:00:00",
                    "text": "<p>reset the widget</p>",
                    "short_description": "Reset widget",
                    "kb_knowledge_base": "kb-internal",
                }
            ]
            if offset == 0
            else []
        )
        return HTTPResponse(status_code=200, body={"result": rows})


async def test_registry_from_bootstrap_ingests_end_to_end() -> None:
    # Plugin factory injects the fake transport so build() produces a working
    # ServiceNow plugin without touching the network.
    plugins = {"servicenow": lambda: ServiceNowConnector(http=_FakeSnowHTTP())}

    memory = InMemoryEnterpriseMemory()
    registry, registrations = await build_registry(
        memory=memory,
        connections=[_snow_connection("acme", "snow-acme")],
        plugins=plugins,  # type: ignore[arg-type]
        secret_resolver=_StaticResolver("shhh"),
    )
    assert len(registrations) == 1

    result = await run_ingestion(
        registry,
        IngestRequest(
            tenant="acme",
            connector="servicenow",
            connector_version="0.1.0",
            corpus="kb_knowledge",
            mode="backfill",
        ),
    )
    assert result.documents_seen == 1
    assert memory.document_count() == 1


class _StaticResolver:
    def __init__(self, value: str) -> None:
        self._value = value

    async def resolve(self, ref: Any) -> str:
        _ = ref
        return self._value


@pytest.mark.parametrize("state", ["active", None])
async def test_fetch_connections_state_param(state: str | None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if state:
            assert f"state={state}" in str(request.url)
        else:
            assert "state=" not in str(request.url)
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(
        base_url="http://cp", transport=httpx.MockTransport(handler)
    ) as client:
        conns = await fetch_connections("http://cp", client=client, state=state)
    assert conns == []
