"""Unit tests for AwsCostConnector.

Every test injects a fake ``AwsCostBackend`` so the connector never touches AWS
(boto3 is not required). The 9-method contract is exercised by ``TestContract``;
STS assume-role, cost-and-usage pagination, forecast, the error taxonomy, and
the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_aws_cost import (
    POISON_MARKER,
    AwsCostConnector,
    AwsCredentials,
    AwsError,
    CostPage,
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

_AK_REF = "vault://kv/data/tenants/acme/aws-cost#access_key_id"
_SK_REF = "vault://kv/data/tenants/acme/aws-cost#secret_access_key"
_EID_REF = "vault://kv/data/tenants/acme/aws-cost#external_id"
_WINDOW = {"start": "2026-06-01", "end": "2026-07-01"}


class FakeAwsCostBackend:
    def __init__(
        self,
        *,
        pages: list[CostPage] | None = None,
        forecast: dict[str, Any] | None = None,
        raise_on: str | None = None,
        error: AwsError | None = None,
        assumed: AwsCredentials | None = None,
    ) -> None:
        self._pages = pages or [CostPage(results_by_time=(), next_token=None)]
        self._forecast = forecast or {"total": {"Amount": "42.0"}}
        self._raise_on = raise_on
        self._error = error or AwsError("Unknown", "boom")
        self._assumed = assumed or AwsCredentials("ASIA", "assumed", "token")
        self.calls: list[str] = []
        self.assume_kwargs: dict[str, Any] | None = None
        self.usage_kwargs: dict[str, Any] | None = None
        self._idx = 0

    async def assume_role(self, **kwargs: Any) -> AwsCredentials:
        self.calls.append("assume_role")
        self.assume_kwargs = kwargs
        if self._raise_on == "assume_role":
            raise self._error
        return self._assumed

    async def get_cost_and_usage(self, **kwargs: Any) -> CostPage:
        self.calls.append("get_cost_and_usage")
        self.usage_kwargs = kwargs
        if self._raise_on == "get_cost_and_usage":
            raise self._error
        page = self._pages[min(self._idx, len(self._pages) - 1)]
        self._idx += 1
        return page

    async def get_cost_forecast(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("get_cost_forecast")
        if self._raise_on == "get_cost_forecast":
            raise self._error
        return self._forecast


def _refs(*, external_id: bool = False) -> dict[str, SecretRef]:
    refs = {
        "access_key_id": SecretRef(uri=_AK_REF),
        "secret_access_key": SecretRef(uri=_SK_REF),
    }
    if external_id:
        refs["external_id"] = SecretRef(uri=_EID_REF)
    return refs


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"region": "us-east-1"}
    for key in ("region", "role_arn", "role_session_name", "endpoint_url", "granularity"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="aws-cost",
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
        resolver.register(_AK_REF, "AKIAEXAMPLE")
        resolver.register(_SK_REF, "secret")
        resolver.register(_EID_REF, "ext-id-123")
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
    conn: AwsCostConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _bucket(start: str, amount: str, **extra: Any) -> dict[str, Any]:
    return {
        "TimePeriod": {"Start": start, "End": start},
        "Total": {"UnblendedCost": {"Amount": amount, "Unit": "USD"}},
        "Estimated": False,
        "Groups": [],
        **extra,
    }


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(AwsCostConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await AwsCostConnector().spec()
        assert pkg.name == "aws-cost"
        assert {c.name for c in pkg.capabilities} == {
            "get_cost_and_usage", "get_cost_forecast"
        }

    async def test_spec_usage_paginates(self) -> None:
        pkg = await AwsCostConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "get_cost_and_usage"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_has_no_ingestion_or_action(self) -> None:
        pkg = await AwsCostConnector().spec()
        assert pkg.ingestion == ()

    async def test_validate_requires_keys(self) -> None:
        with pytest.raises(ConfigError, match="access_key_id"):
            await AwsCostConnector().validate(make_config(secret_refs={}))

    async def test_validate_rejects_bad_role_arn(self) -> None:
        with pytest.raises(ConfigError, match="role_arn"):
            await AwsCostConnector().validate(make_config(role_arn="not-an-arn"))

    async def test_validate_rejects_bad_granularity(self) -> None:
        with pytest.raises(ConfigError, match="granularity"):
            await AwsCostConnector().validate(make_config(granularity="YEARLY"))

    async def test_validate_accepts_good_config(self) -> None:
        await AwsCostConnector().validate(make_config())

    async def test_discover_objects(self) -> None:
        cat = await AwsCostConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"CostAndUsage", "CostForecast"}

    async def test_plan_requires_time_period(self) -> None:
        with pytest.raises(ConfigError, match="time_period"):
            await AwsCostConnector().plan(make_config(), "get_cost_and_usage", {})

    async def test_plan_rejects_reversed_window(self) -> None:
        with pytest.raises(ConfigError, match="before"):
            await AwsCostConnector().plan(
                make_config(),
                "get_cost_and_usage",
                {"time_period": {"start": "2026-07-01", "end": "2026-06-01"}},
            )

    async def test_plan_rejects_bad_date(self) -> None:
        with pytest.raises(ConfigError, match="YYYY-MM-DD"):
            await AwsCostConnector().plan(
                make_config(),
                "get_cost_forecast",
                {"time_period": {"start": "2026-6-1", "end": "2026-07-01"}},
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await AwsCostConnector().plan(
                make_config(), "delete_budget", {"time_period": _WINDOW}
            )

    async def test_health(self) -> None:
        assert (await AwsCostConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await AwsCostConnector().health(make_config(granularity="YEARLY"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth / STS
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_no_role_uses_base_creds(self) -> None:
        backend = FakeAwsCostBackend(
            pages=[CostPage(results_by_time=(_bucket("2026-06-01", "10"),))]
        )
        conn = AwsCostConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_cost_and_usage", {"time_period": _WINDOW})
        await _drain(conn, make_context(), cfg, plan)
        assert "assume_role" not in backend.calls

    async def test_role_arn_triggers_assume_role_with_external_id(self) -> None:
        backend = FakeAwsCostBackend(
            pages=[CostPage(results_by_time=(_bucket("2026-06-01", "10"),))]
        )
        conn = AwsCostConnector(backend=backend)
        cfg = make_config(
            role_arn="arn:aws:iam::123456789012:role/platform-cost-readonly",
            secret_refs=_refs(external_id=True),
        )
        plan = await conn.plan(cfg, "get_cost_and_usage", {"time_period": _WINDOW})
        await _drain(conn, make_context(), cfg, plan)
        assert backend.calls[0] == "assume_role"
        assert backend.assume_kwargs is not None
        assert backend.assume_kwargs["external_id"] == "ext-id-123"

    async def test_missing_resolver_raises_auth(self) -> None:
        backend = FakeAwsCostBackend()
        conn = AwsCostConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_cost_and_usage", {"time_period": _WINDOW})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)

    async def test_assume_role_error_maps(self) -> None:
        backend = FakeAwsCostBackend(
            raise_on="assume_role", error=AwsError("AccessDenied", "nope")
        )
        conn = AwsCostConnector(backend=backend)
        cfg = make_config(role_arn="arn:aws:iam::123456789012:role/x")
        plan = await conn.plan(cfg, "get_cost_and_usage", {"time_period": _WINDOW})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_cost_and_usage_paginates(self) -> None:
        backend = FakeAwsCostBackend(
            pages=[
                CostPage(results_by_time=(_bucket("2026-06-01", "10"),), next_token="p2"),
                CostPage(results_by_time=(_bucket("2026-06-02", "12"),)),
            ]
        )
        conn = AwsCostConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_cost_and_usage", {"time_period": _WINDOW})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["time_period_start"] for r in rows] == ["2026-06-01", "2026-06-02"]
        assert rows[0]["total"]["UnblendedCost"]["Amount"] == "10"

    async def test_group_by_passed_to_backend(self) -> None:
        backend = FakeAwsCostBackend(
            pages=[CostPage(results_by_time=(_bucket("2026-06-01", "10"),))]
        )
        conn = AwsCostConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "get_cost_and_usage",
            {
                "time_period": _WINDOW,
                "group_by": [{"type": "DIMENSION", "key": "SERVICE"}],
                "metrics": ["UnblendedCost", "UsageQuantity"],
            },
        )
        await _drain(conn, make_context(), cfg, plan)
        assert backend.usage_kwargs is not None
        assert backend.usage_kwargs["group_by"] == ({"type": "DIMENSION", "key": "SERVICE"},)
        assert backend.usage_kwargs["metrics"] == ("UnblendedCost", "UsageQuantity")

    async def test_max_events_caps(self) -> None:
        backend = FakeAwsCostBackend(
            pages=[
                CostPage(
                    results_by_time=tuple(
                        _bucket(f"2026-06-{i:02d}", "1") for i in range(1, 11)
                    )
                )
            ]
        )
        conn = AwsCostConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "get_cost_and_usage", {"time_period": _WINDOW, "max_events": 3}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_forecast_returns_body(self) -> None:
        backend = FakeAwsCostBackend(forecast={"total": {"Amount": "99.5"}})
        conn = AwsCostConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "get_cost_forecast",
            {"time_period": {"start": "2026-07-25", "end": "2026-08-25"}},
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["forecast"]["total"]["Amount"] == "99.5"
        assert rows[0]["metric"] == "UnblendedCost"


# ---------------------------------------------------------------------------
# Error taxonomy + poison
# ---------------------------------------------------------------------------


class TestErrorTaxonomy:
    @pytest.mark.parametrize(
        ("code", "exc"),
        [
            ("ThrottlingException", RateLimitedError),
            ("AccessDeniedException", AuthError),
            ("ResourceNotFoundException", NotFoundError),
            ("ServiceUnavailable", TransientTargetError),
            ("ValidationException", TerminalError),
        ],
    )
    async def test_aws_codes_map(self, code: str, exc: type[Exception]) -> None:
        backend = FakeAwsCostBackend(
            raise_on="get_cost_and_usage", error=AwsError(code, "x")
        )
        conn = AwsCostConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_cost_and_usage", {"time_period": _WINDOW})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_http_5xx_is_transient(self) -> None:
        backend = FakeAwsCostBackend(
            raise_on="get_cost_and_usage",
            error=AwsError("Weird", "x", http_status=502),
        )
        conn = AwsCostConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_cost_and_usage", {"time_period": _WINDOW})
        with pytest.raises(TransientTargetError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        backend = FakeAwsCostBackend(
            pages=[
                CostPage(
                    results_by_time=(_bucket("2026-06-01", "10", **{POISON_MARKER: True}),)
                )
            ]
        )
        conn = AwsCostConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_cost_and_usage", {"time_period": _WINDOW})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)
