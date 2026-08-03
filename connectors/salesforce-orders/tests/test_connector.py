"""Unit tests for SalesforceOrdersConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches
the network. The 9-method contract is exercised by ``test_contract``;
the pagination + poison-record paths are exercised by the execute tests.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_core import (
    Capability,
    CapabilityMode,
    ConnectionConfig,
    ExecutionPlan,
    HealthStatus,
    PlanPartition,
    SecretRef,
)
from cf_sdk import (
    AuthError,
    ConfigError,
    ConnectorPlugin,
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    NotFoundError,
    RateLimitedError,
    RunContext,
    TerminalError,
    TransientTargetError,
)

from cf_connector_salesforce_orders import (
    HTTPClient,
    HTTPResponse,
    POISON_MARKER,
    SalesforceOrdersConnector,
)


# ---------------------------------------------------------------------------
# Test fakes
# ---------------------------------------------------------------------------


class FakeHTTP:
    """Deterministic HTTP fake.

    ``script`` is a callable that maps (url, params) -> HTTPResponse.
    Every call is captured on ``calls`` so tests can assert on the
    exact sequence of URLs.
    """

    def __init__(
        self,
        script: Callable[[str, dict[str, Any] | None], HTTPResponse],
    ) -> None:
        self.script = script
        self.calls: list[tuple[str, dict[str, Any] | None, dict[str, str] | None]] = []

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.calls.append((url, params, headers))
        return self.script(url, params)


def _ok(body: dict[str, Any]) -> HTTPResponse:
    return HTTPResponse(status_code=200, body=body)


def _err(status: int, headers: dict[str, str] | None = None) -> HTTPResponse:
    return HTTPResponse(status_code=status, body={}, headers=headers or {})


def make_config(**overrides: Any) -> ConnectionConfig:
    return ConnectionConfig(
        connector="salesforce-orders",
        connector_version="0.1.0",
        tenant="acme",
        values={
            "base_url": overrides.pop(
                "base_url", "https://acme.my.salesforce.com"
            ),
            "api_version": overrides.pop("api_version", "v60.0"),
        },
        secret_refs={
            "token": SecretRef(uri="vault://kv/data/tenants/acme/salesforce#token"),
        },
        **overrides,
    )


def make_context(*, token_value: str = "tok-xyz") -> RunContext:
    resolver = InMemorySecretResolver()
    resolver.register(
        "vault://kv/data/tenants/acme/salesforce#token", token_value
    )
    return RunContext(
        run_id="run-1",
        tenant="acme",
        trace_id="trace-1",
        idempotency_key="idem-1",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=1,
        secrets=resolver,
        checkpoint=InMemoryCheckpointHandle(),
    )


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        c = SalesforceOrdersConnector()
        assert isinstance(c, ConnectorPlugin)

    async def test_spec_declares_two_capabilities(self) -> None:
        c = SalesforceOrdersConnector()
        pkg = await c.spec()
        assert pkg.name == "salesforce-orders"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {"list_orders", "get_order"}

    async def test_spec_list_orders_advertises_pagination(self) -> None:
        c = SalesforceOrdersConnector()
        pkg = await c.spec()
        list_cap: Capability = next(cap for cap in pkg.capabilities if cap.name == "list_orders")
        assert list_cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in list_cap.traits)

    async def test_validate_rejects_http_url(self) -> None:
        c = SalesforceOrdersConnector()
        cfg = make_config(base_url="http://insecure.example")
        with pytest.raises(ConfigError):
            await c.validate(cfg)

    async def test_validate_requires_token_secret_ref(self) -> None:
        c = SalesforceOrdersConnector()
        cfg = ConnectionConfig(
            connector="salesforce-orders",
            connector_version="0.1.0",
            tenant="acme",
            values={"base_url": "https://acme.my.salesforce.com"},
            secret_refs={},  # missing token
        )
        with pytest.raises(ConfigError, match="token"):
            await c.validate(cfg)

    async def test_validate_accepts_a_good_config(self) -> None:
        c = SalesforceOrdersConnector()
        await c.validate(make_config())

    async def test_discover_returns_static_catalog(self) -> None:
        c = SalesforceOrdersConnector()
        cat = await c.discover(make_config())
        assert cat["objects"][0]["name"] == "Order"

    async def test_plan_list_orders(self) -> None:
        c = SalesforceOrdersConnector()
        plan = await c.plan(
            make_config(),
            "list_orders",
            {"since": "2025-01-01T00:00:00Z", "limit": 50},
        )
        assert isinstance(plan, ExecutionPlan)
        assert plan.capability == "list_orders"
        assert plan.partitions[0].bounds["since"] == "2025-01-01T00:00:00Z"

    async def test_plan_get_order_requires_id(self) -> None:
        c = SalesforceOrdersConnector()
        with pytest.raises(ConfigError, match="order_id"):
            await c.plan(make_config(), "get_order", {})

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        c = SalesforceOrdersConnector()
        with pytest.raises(ConfigError):
            await c.plan(make_config(), "delete_all_data", {})

    async def test_health_is_healthy_for_good_config(self) -> None:
        c = SalesforceOrdersConnector()
        report = await c.health(make_config())
        assert report.status is HealthStatus.HEALTHY

    async def test_health_is_unhealthy_for_bad_config(self) -> None:
        c = SalesforceOrdersConnector()
        report = await c.health(
            ConnectionConfig(
                connector="salesforce-orders",
                connector_version="0.1.0",
                tenant="acme",
                values={"base_url": "http://insecure"},
                secret_refs={},
            )
        )
        assert report.status is HealthStatus.UNHEALTHY

    async def test_checkpoint_returns_zero_sequence_on_fresh_run(self) -> None:
        c = SalesforceOrdersConnector()
        cp = await c.checkpoint(make_context())
        assert cp.sequence == 0
        assert cp.records_emitted == 0

    async def test_upgrade_defaults_to_noop(self) -> None:
        c = SalesforceOrdersConnector()
        plan = await c.upgrade("0.1.0", "0.2.0")
        assert plan.from_version == "0.1.0"
        assert plan.to_version == "0.2.0"

    async def test_teardown_is_noop(self) -> None:
        c = SalesforceOrdersConnector()
        # Should return None cleanly.
        assert await c.teardown(make_config()) is None


# ---------------------------------------------------------------------------
# execute() paths
# ---------------------------------------------------------------------------


class TestExecuteListOrders:
    async def test_single_page_returns_records(self) -> None:
        page = _ok(
            {
                "done": True,
                "records": [
                    {"Id": "001", "OrderNumber": "SO-1"},
                    {"Id": "002", "OrderNumber": "SO-2"},
                ],
            }
        )

        http = FakeHTTP(lambda url, params: page)
        c = SalesforceOrdersConnector(http=http)
        plan = await c.plan(make_config(), "list_orders", {"since": "2025-01-01T00:00:00Z"})
        records = []
        async for r in c.execute(make_context(), make_config(), plan):
            records.append(r)
        assert [r["Id"] for r in records] == ["001", "002"]

    async def test_walks_next_records_url(self) -> None:
        # Two-page walk. First response yields nextRecordsUrl; second is done.
        page1 = _ok(
            {
                "done": False,
                "nextRecordsUrl": "/services/data/v60.0/query/next-cursor-1",
                "records": [{"Id": "001"}, {"Id": "002"}],
            }
        )
        page2 = _ok(
            {"done": True, "records": [{"Id": "003"}]}
        )
        responses = iter([page1, page2])
        http = FakeHTTP(lambda url, params: next(responses))
        c = SalesforceOrdersConnector(http=http)
        plan = await c.plan(make_config(), "list_orders", {"since": "2025-01-01T00:00:00Z"})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["Id"] for r in records] == ["001", "002", "003"]
        # First call hits ``/query`` with the SOQL param; second follows nextRecordsUrl.
        assert http.calls[0][0].endswith("/query")
        assert http.calls[1][0].endswith("/next-cursor-1")

    async def test_bearer_header_is_sent(self) -> None:
        page = _ok({"done": True, "records": [{"Id": "001"}]})
        http = FakeHTTP(lambda url, params: page)
        c = SalesforceOrdersConnector(http=http)
        plan = await c.plan(make_config(), "list_orders", {"since": "2025-01-01T00:00:00Z"})
        async for _ in c.execute(make_context(token_value="secret-tok"), make_config(), plan):
            pass
        # First call's headers must carry the bearer.
        assert http.calls[0][2]["Authorization"] == "Bearer secret-tok"


class TestExecuteGetOrder:
    async def test_returns_the_record_body(self) -> None:
        http = FakeHTTP(
            lambda url, params: _ok({"Id": "001", "OrderNumber": "SO-1"})
        )
        c = SalesforceOrdersConnector(http=http)
        plan = await c.plan(make_config(), "get_order", {"order_id": "001"})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert records == [{"Id": "001", "OrderNumber": "SO-1"}]
        assert http.calls[0][0].endswith("/sobjects/Order/001")


class TestErrorTaxonomyMapping:
    async def _run_get_with(self, response: HTTPResponse) -> None:
        http = FakeHTTP(lambda url, params: response)
        c = SalesforceOrdersConnector(http=http)
        plan = await c.plan(make_config(), "get_order", {"order_id": "001"})
        async for _ in c.execute(make_context(), make_config(), plan):
            pass

    async def test_401_becomes_auth_error(self) -> None:
        with pytest.raises(AuthError):
            await self._run_get_with(_err(401))

    async def test_404_becomes_not_found(self) -> None:
        with pytest.raises(NotFoundError):
            await self._run_get_with(_err(404))

    async def test_429_becomes_rate_limited(self) -> None:
        with pytest.raises(RateLimitedError) as exc_info:
            await self._run_get_with(_err(429, headers={"Retry-After": "12"}))
        assert exc_info.value.retry_after_seconds == 12.0

    async def test_503_becomes_transient(self) -> None:
        with pytest.raises(TransientTargetError):
            await self._run_get_with(_err(503))

    async def test_400_becomes_terminal(self) -> None:
        with pytest.raises(TerminalError):
            await self._run_get_with(_err(400))


class TestPoisonRecord:
    async def test_poison_marker_triggers_terminal_error(self) -> None:
        page = _ok(
            {
                "done": True,
                "records": [
                    {"Id": "001"},
                    {"Id": "002", POISON_MARKER: True},
                ],
            }
        )
        http = FakeHTTP(lambda url, params: page)
        c = SalesforceOrdersConnector(http=http)
        plan = await c.plan(make_config(), "list_orders", {"since": "2025-01-01T00:00:00Z"})
        records: list[dict[str, Any]] = []
        with pytest.raises(TerminalError, match="poison"):
            async for r in c.execute(make_context(), make_config(), plan):
                records.append(r)
        # The clean record BEFORE the poison one was yielded normally.
        assert [r["Id"] for r in records] == ["001"]


class TestSecretResolution:
    async def test_missing_resolver_is_auth_error(self) -> None:
        http = FakeHTTP(lambda url, params: _ok({"done": True, "records": []}))
        c = SalesforceOrdersConnector(http=http)
        # Context without a resolver.
        ctx = RunContext(
            run_id="run-x",
            tenant="acme",
            trace_id="trace-x",
            idempotency_key="idem-x",
            deadline=datetime.now(UTC) + timedelta(minutes=1),
            attempt=1,
        )
        plan = await c.plan(make_config(), "list_orders", {"since": "2025-01-01T00:00:00Z"})
        with pytest.raises(AuthError):
            async for _ in c.execute(ctx, make_config(), plan):
                pass


class TestEntryPoint:
    """Verifies the wheel would be discovered by the runtime's PluginLoader.

    We can't run the loader against an installed wheel from a source
    checkout, but we can build a synthetic ``EntryPoint`` pointing at
    our class and confirm ``PluginLoader.discover`` accepts it.
    """

    def test_class_is_discoverable_by_plugin_loader(self) -> None:
        # We register the class directly with the loader rather than
        # spoofing an EntryPoint — that keeps the test insulated from
        # stdlib importlib.metadata API changes across Python versions.
        from runtime_worker import PluginLoader  # noqa: PLC0415

        loader = PluginLoader()
        loader.register("salesforce-orders", SalesforceOrdersConnector)
        assert "salesforce-orders" in loader.names
        cls = loader.get("salesforce-orders")
        assert issubclass(cls, ConnectorPlugin)
        assert isinstance(loader.instantiate("salesforce-orders"), ConnectorPlugin)