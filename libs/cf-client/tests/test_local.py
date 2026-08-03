from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from cf_client import (
    AsyncClient,
    CfPluginNotInstalled,
    Client,
    ConnectionInfo,
    MappingSecretResolver,
)
from cf_core import Checkpoint, ConnectionConfig, ConnectorPackage, ExecutionPlan
from cf_sdk import ConnectorPlugin, RunContext

_INFO = ConnectionInfo(
    id="c1",
    tenant="dev",
    name="acme",
    connector="fake",
    connector_version="1.0.0",
    config_values={"base_url": "https://x"},
    secret_refs={"token": "vault://secret/data/x#token"},
)

_SECRETS = MappingSecretResolver({"vault://secret/data/x#token": "s3cr3t"})


class _FakePlugin(ConnectorPlugin):
    """Minimal connector: echoes the resolved secret + input into records."""

    async def spec(self) -> ConnectorPackage:  # pragma: no cover - not on the local path
        raise NotImplementedError

    async def validate(self, config: ConnectionConfig) -> None:
        if "base_url" not in config.values:
            raise ValueError("base_url is required")

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {}

    async def plan(
        self, config: ConnectionConfig, capability: str, input: dict[str, Any]
    ) -> ExecutionPlan:
        return ExecutionPlan(plan_id="p1", capability=capability, hints={"input": dict(input)})

    async def execute(
        self, context: RunContext, config: ConnectionConfig, plan: ExecutionPlan
    ) -> AsyncIterator[dict[str, Any]]:
        data = plan.hints.get("input", {})
        count = int(data.get("count", 1))
        token = None
        ref = config.secret_refs.get("token")
        if ref is not None and context.secrets is not None:
            token = await context.secrets.resolve(ref)
        for i in range(count):
            yield {"i": i, "capability": plan.capability, "token": token, "tenant": config.tenant}

    async def checkpoint(self, context: RunContext) -> Checkpoint:  # pragma: no cover
        raise NotImplementedError


def _client(**kw: Any) -> AsyncClient:
    return AsyncClient("http://cp", mode="local", plugins={"fake": _FakePlugin}, **kw)


async def test_local_execute_collects_records_and_resolves_secret() -> None:
    cf = _client(secrets=_SECRETS)
    result = await cf.execute(_INFO, "list_things", {"count": 3})
    assert result.ok
    assert len(result) == 3
    assert [r["i"] for r in result] == [0, 1, 2]
    assert result.records[0]["token"] == "s3cr3t"
    assert result.records[0]["tenant"] == "dev"
    assert result.run_id is None


async def test_local_stream_yields_live() -> None:
    cf = _client(secrets=_SECRETS)
    got = [record async for record in cf.stream(_INFO, "list_things", {"count": 2})]
    assert len(got) == 2


async def test_local_connection_handle() -> None:
    cf = _client(secrets=_SECRETS)
    conn = await cf.connection(_INFO)
    assert conn.id == "c1"
    assert conn.connector == "fake"
    result = await conn.execute("list_things", {"count": 1})
    assert len(result) == 1


async def test_local_missing_plugin_raises() -> None:
    cf = AsyncClient("http://cp", mode="local", plugins={})
    try:
        await cf.execute(_INFO, "list_things", {})
    except CfPluginNotInstalled as exc:
        assert exc.connector == "fake"
    else:  # pragma: no cover
        raise AssertionError("expected CfPluginNotInstalled")


def test_sync_client_local_records() -> None:
    cf = Client("http://cp", mode="local", plugins={"fake": _FakePlugin}, secrets=_SECRETS)
    records = cf.connection(_INFO).records("list_things", {"count": 2})
    assert len(records) == 2
    assert records[1]["i"] == 1
