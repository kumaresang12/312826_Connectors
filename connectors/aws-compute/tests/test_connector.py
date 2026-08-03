"""Unit tests for AwsComputeConnector.

Every test injects a ``FakeAwsComputeBackend`` so the connector never touches
AWS (no boto3, no moto). The 9-method contract is exercised by
``TestContract``; credentials/assume-role, EC2 + EventBridge reads, put_events,
error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_aws_compute import (
    POISON_MARKER,
    AwsComputeConnector,
    AwsCredentials,
    AwsError,
    InstancePage,
    PutEventsResult,
    RulePage,
)
from cf_core import (
    Capability,
    CapabilityMode,
    ConnectionConfig,
    ExecutionPlan,
    HealthStatus,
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

_AK = "vault://kv/data/tenants/acme/aws-compute#access_key_id"
_SK = "vault://kv/data/tenants/acme/aws-compute#secret_access_key"


class FakeAwsComputeBackend:
    """Deterministic EC2/EventBridge fake."""

    def __init__(
        self,
        *,
        instance_pages: list[InstancePage] | None = None,
        rule_pages: list[RulePage] | None = None,
        put_result: PutEventsResult | None = None,
        raise_code: str | None = None,
    ) -> None:
        self._instance_pages = list(instance_pages or [])
        self._rule_pages = list(rule_pages or [])
        self._put_result = put_result or PutEventsResult()
        self._raise = raise_code
        self.describe_calls: list[dict[str, Any]] = []
        self.list_rule_calls: list[dict[str, Any]] = []
        self.put_calls: list[tuple[dict[str, Any], ...]] = []
        self.assume_calls: list[dict[str, Any]] = []
        self._inst_idx = 0
        self._rule_idx = 0

    async def assume_role(self, **kwargs: Any) -> AwsCredentials:
        self.assume_calls.append(kwargs)
        if self._raise:
            raise AwsError(self._raise)
        return AwsCredentials("ASIA-assumed", "secret", session_token="tok")

    async def describe_instances(self, **kwargs: Any) -> InstancePage:
        self.describe_calls.append(kwargs)
        if self._raise:
            raise AwsError(self._raise)
        if self._inst_idx >= len(self._instance_pages):
            return InstancePage()
        page = self._instance_pages[self._inst_idx]
        self._inst_idx += 1
        return page

    async def list_rules(self, **kwargs: Any) -> RulePage:
        self.list_rule_calls.append(kwargs)
        if self._raise:
            raise AwsError(self._raise)
        if self._rule_idx >= len(self._rule_pages):
            return RulePage()
        page = self._rule_pages[self._rule_idx]
        self._rule_idx += 1
        return page

    async def put_events(self, **kwargs: Any) -> PutEventsResult:
        self.put_calls.append(kwargs["entries"])
        if self._raise:
            raise AwsError(self._raise)
        return self._put_result


def _refs() -> dict[str, SecretRef]:
    return {
        "access_key_id": SecretRef(uri=_AK),
        "secret_access_key": SecretRef(uri=_SK),
    }


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"region": overrides.pop("region", "eu-west-2")}
    for key in ("role_arn", "endpoint_url", "event_bus_name", "max_results"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="aws-compute",
        connector_version="0.1.0",
        tenant="acme",
        values=values,
        secret_refs=secret_refs,
        **overrides,
    )


def make_context(*, with_resolver: bool = True) -> RunContext:
    resolver = None
    if with_resolver:
        resolver = InMemorySecretResolver()
        resolver.register(_AK, "AKIA-base")
        resolver.register(_SK, "base-secret")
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


async def _drain(
    conn: AwsComputeConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _inst(iid: str, **extra: Any) -> dict[str, Any]:
    rec = {"instance_id": iid, "instance_type": "t3.micro", "state": "running"}
    rec.update(extra)
    return rec


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(AwsComputeConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await AwsComputeConnector().spec()
        assert pkg.name == "aws-compute"
        assert pkg.version == "0.1.0"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {"list_instances", "get_instance", "list_rules", "put_events"}

    async def test_spec_list_instances_advertises_pagination(self) -> None:
        pkg = await AwsComputeConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_instances")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_declares_no_ingestion_corpus(self) -> None:
        pkg = await AwsComputeConnector().spec()
        assert pkg.ingestion == ()

    async def test_spec_base_credentials_are_required_secrets(self) -> None:
        pkg = await AwsComputeConnector().spec()
        by_name = {f.name: f for f in pkg.config_schema.fields}
        assert by_name["access_key_id"].type == "secret"
        assert by_name["secret_access_key"].required is True

    async def test_validate_requires_region(self) -> None:
        cfg = ConnectionConfig(
            connector="aws-compute",
            connector_version="0.1.0",
            tenant="acme",
            values={},
            secret_refs=_refs(),
        )
        with pytest.raises(ConfigError, match="region"):
            await AwsComputeConnector().validate(cfg)

    async def test_validate_requires_base_creds(self) -> None:
        cfg = ConnectionConfig(
            connector="aws-compute",
            connector_version="0.1.0",
            tenant="acme",
            values={"region": "eu-west-2"},
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="access_key_id"):
            await AwsComputeConnector().validate(cfg)

    async def test_validate_rejects_bad_role_arn(self) -> None:
        with pytest.raises(ConfigError, match="role_arn"):
            await AwsComputeConnector().validate(make_config(role_arn="not-an-arn"))

    async def test_validate_accepts_good_config(self) -> None:
        await AwsComputeConnector().validate(make_config())

    async def test_discover_returns_static_catalog(self) -> None:
        cat = await AwsComputeConnector().discover(make_config())
        names = {o["name"] for o in cat["objects"]}
        assert names == {"Instance", "Rule"}

    async def test_plan_get_instance_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="instance_id"):
            await AwsComputeConnector().plan(make_config(), "get_instance", {})

    async def test_plan_put_events_requires_entries(self) -> None:
        with pytest.raises(ConfigError, match="entries"):
            await AwsComputeConnector().plan(make_config(), "put_events", {})

    async def test_plan_put_events_caps_entries(self) -> None:
        entries = [{"source": "s", "detail_type": "d"}] * 11
        with pytest.raises(ConfigError, match="at most"):
            await AwsComputeConnector().plan(
                make_config(), "put_events", {"entries": entries}
            )

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await AwsComputeConnector().plan(make_config(), "terminate_instance", {})

    async def test_health_healthy_and_unhealthy(self) -> None:
        ok = await AwsComputeConnector().health(make_config())
        assert ok.status is HealthStatus.HEALTHY
        bad = await AwsComputeConnector().health(make_config(role_arn="nope"))
        assert bad.status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Credentials / assume-role
# ---------------------------------------------------------------------------


class TestCredentials:
    async def test_no_role_uses_base_creds(self) -> None:
        backend = FakeAwsComputeBackend(instance_pages=[InstancePage((_inst("i-1"),))])
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_instances", {})
        await _drain(conn, make_context(), cfg, plan)
        assert backend.assume_calls == []
        assert backend.describe_calls[0]["creds"].access_key_id == "AKIA-base"

    async def test_role_arn_triggers_assume(self) -> None:
        backend = FakeAwsComputeBackend(instance_pages=[InstancePage((_inst("i-1"),))])
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config(role_arn="arn:aws:iam::123456789012:role/ec2-ro")
        plan = await conn.plan(cfg, "list_instances", {})
        await _drain(conn, make_context(), cfg, plan)
        assert len(backend.assume_calls) == 1
        assert backend.describe_calls[0]["creds"].access_key_id == "ASIA-assumed"

    async def test_missing_resolver_raises_auth_error(self) -> None:
        backend = FakeAwsComputeBackend(instance_pages=[InstancePage()])
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_instances", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# EC2 + EventBridge reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_instances_paginates_next_token(self) -> None:
        backend = FakeAwsComputeBackend(
            instance_pages=[
                InstancePage((_inst("i-1"), _inst("i-2")), next_token="t2"),
                InstancePage((_inst("i-3"),)),
            ]
        )
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_instances", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["instance_id"] for r in rows] == ["i-1", "i-2", "i-3"]
        assert backend.describe_calls[1]["next_token"] == "t2"

    async def test_list_instances_max_events_caps(self) -> None:
        backend = FakeAwsComputeBackend(
            instance_pages=[InstancePage(tuple(_inst(f"i-{i}") for i in range(10)))]
        )
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_instances", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_instance_found(self) -> None:
        backend = FakeAwsComputeBackend(instance_pages=[InstancePage((_inst("i-42"),))])
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_instance", {"instance_id": "i-42"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 1
        assert rows[0]["instance_id"] == "i-42"
        assert backend.describe_calls[0]["instance_ids"] == ("i-42",)

    async def test_get_instance_missing_raises_not_found(self) -> None:
        backend = FakeAwsComputeBackend(instance_pages=[InstancePage()])
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_instance", {"instance_id": "i-none"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_list_rules_paginates(self) -> None:
        backend = FakeAwsComputeBackend(
            rule_pages=[
                RulePage(({"name": "r1"},), next_token="n2"),
                RulePage(({"name": "r2"},)),
            ]
        )
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config(event_bus_name="app-bus")
        plan = await conn.plan(cfg, "list_rules", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["name"] for r in rows] == ["r1", "r2"]
        assert backend.list_rule_calls[0]["event_bus_name"] == "app-bus"


# ---------------------------------------------------------------------------
# put_events (action lane)
# ---------------------------------------------------------------------------


class TestPutEvents:
    async def test_put_events_normalizes_and_reports(self) -> None:
        backend = FakeAwsComputeBackend(
            put_result=PutEventsResult(
                failed_entry_count=0, entries=({"event_id": "ev-1"},)
            )
        )
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config(event_bus_name="app-bus")
        plan = await conn.plan(
            cfg,
            "put_events",
            {"entries": [{"source": "cf.demo", "detail_type": "Ping", "detail": {"x": 1}}]},
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 1
        assert rows[0]["failed_entry_count"] == 0
        assert rows[0]["submitted"] == 1
        sent = backend.put_calls[0]
        assert sent[0]["source"] == "cf.demo"
        assert sent[0]["detail"] == '{"x": 1}'
        assert sent[0]["event_bus_name"] == "app-bus"


# ---------------------------------------------------------------------------
# Error taxonomy + poison
# ---------------------------------------------------------------------------


class TestErrorTaxonomy:
    @pytest.mark.parametrize(
        ("code", "exc"),
        [
            ("Throttling", RateLimitedError),
            ("AccessDenied", AuthError),
            ("UnauthorizedOperation", AuthError),
            ("InvalidInstanceID.NotFound", NotFoundError),
            ("ServiceUnavailable", TransientTargetError),
            ("ValidationException", TerminalError),
        ],
    )
    async def test_aws_code_maps_to_taxonomy(
        self, code: str, exc: type[Exception]
    ) -> None:
        backend = FakeAwsComputeBackend(raise_code=code)
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_instances", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_record_trips_terminal_error(self) -> None:
        backend = FakeAwsComputeBackend(
            instance_pages=[InstancePage((_inst("i-1", **{POISON_MARKER: True}),))]
        )
        conn = AwsComputeConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_instances", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)
