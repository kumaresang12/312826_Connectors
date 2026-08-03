"""Unit tests for AwsWorkspacesConnector.

Every test injects a fake ``AwsWorkspacesBackend`` so the connector never
touches AWS (boto3 is not required). The 9-method contract is exercised by
``TestContract``; STS assume-role, DescribeWorkspaces pagination, get_workspace,
the reboot/start/stop action lane, the error taxonomy, and the poison path get
their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_aws_workspaces import (
    POISON_MARKER,
    AwsCredentials,
    AwsError,
    AwsWorkspacesConnector,
    PowerActionResult,
    WorkspacePage,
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

_AK_REF = "vault://kv/data/tenants/acme/aws-workspaces#access_key_id"
_SK_REF = "vault://kv/data/tenants/acme/aws-workspaces#secret_access_key"
_EID_REF = "vault://kv/data/tenants/acme/aws-workspaces#external_id"


class FakeAwsWorkspacesBackend:
    def __init__(
        self,
        *,
        pages: list[WorkspacePage] | None = None,
        power: PowerActionResult | None = None,
        raise_on: str | None = None,
        error: AwsError | None = None,
        assumed: AwsCredentials | None = None,
    ) -> None:
        self._pages = pages or [WorkspacePage(workspaces=(), next_token=None)]
        self._power = power
        self._raise_on = raise_on
        self._error = error or AwsError("Unknown", "boom")
        self._assumed = assumed or AwsCredentials("ASIA", "assumed", "token")
        self.calls: list[str] = []
        self.assume_kwargs: dict[str, Any] | None = None
        self.describe_kwargs: dict[str, Any] | None = None
        self.power_kwargs: dict[str, Any] | None = None
        self._idx = 0

    async def assume_role(self, **kwargs: Any) -> AwsCredentials:
        self.calls.append("assume_role")
        self.assume_kwargs = kwargs
        if self._raise_on == "assume_role":
            raise self._error
        return self._assumed

    async def describe_workspaces(self, **kwargs: Any) -> WorkspacePage:
        self.calls.append("describe_workspaces")
        self.describe_kwargs = kwargs
        if self._raise_on == "describe_workspaces":
            raise self._error
        page = self._pages[min(self._idx, len(self._pages) - 1)]
        self._idx += 1
        return page

    async def power_action(self, **kwargs: Any) -> PowerActionResult:
        self.calls.append("power_action")
        self.power_kwargs = kwargs
        if self._raise_on == "power_action":
            raise self._error
        return self._power or PowerActionResult(
            action=kwargs["action"], workspace_id=kwargs["workspace_id"]
        )


def _refs(*, external_id: bool = False) -> dict[str, SecretRef]:
    refs = {
        "access_key_id": SecretRef(uri=_AK_REF),
        "secret_access_key": SecretRef(uri=_SK_REF),
    }
    if external_id:
        refs["external_id"] = SecretRef(uri=_EID_REF)
    return refs


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"region": "eu-west-2"}
    for key in (
        "region", "directory_id", "role_arn", "role_session_name",
        "endpoint_url", "max_results",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="aws-workspaces",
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
    conn: AwsWorkspacesConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _ws(ws_id: str, **extra: Any) -> dict[str, Any]:
    # The backend (real or fake) returns already-flattened records; the
    # connector yields them as-is (flattening lives in _Boto3Backend).
    return {
        "workspace_id": ws_id,
        "directory_id": "d-1",
        "user_name": "alice",
        "state": "AVAILABLE",
        "bundle_id": "wsb-1",
        "running_mode": "AUTO_STOP",
        "compute_type": "STANDARD",
        **extra,
    }


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(AwsWorkspacesConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await AwsWorkspacesConnector().spec()
        assert pkg.name == "aws-workspaces"
        assert {c.name for c in pkg.capabilities} == {
            "list_workspaces", "get_workspace",
            "reboot_workspace", "start_workspace", "stop_workspace",
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await AwsWorkspacesConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "list_workspaces"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_region(self) -> None:
        with pytest.raises(ConfigError, match="region"):
            await AwsWorkspacesConnector().validate(make_config(region=""))

    async def test_validate_requires_keys(self) -> None:
        with pytest.raises(ConfigError, match="access_key_id"):
            await AwsWorkspacesConnector().validate(make_config(secret_refs={}))

    async def test_validate_rejects_bad_role_arn(self) -> None:
        with pytest.raises(ConfigError, match="role_arn"):
            await AwsWorkspacesConnector().validate(make_config(role_arn="nope"))

    async def test_validate_rejects_bad_max_results(self) -> None:
        with pytest.raises(ConfigError, match="max_results"):
            await AwsWorkspacesConnector().validate(make_config(max_results=99))

    async def test_validate_accepts_good_config(self) -> None:
        await AwsWorkspacesConnector().validate(make_config())

    async def test_discover_objects(self) -> None:
        cat = await AwsWorkspacesConnector().discover(make_config())
        assert cat["objects"][0]["name"] == "WorkSpace"

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="workspace_id"):
            await AwsWorkspacesConnector().plan(make_config(), "get_workspace", {})

    async def test_plan_action_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="workspace_id"):
            await AwsWorkspacesConnector().plan(make_config(), "reboot_workspace", {})

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await AwsWorkspacesConnector().plan(make_config(), "terminate_workspace", {})

    async def test_health(self) -> None:
        assert (await AwsWorkspacesConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await AwsWorkspacesConnector().health(make_config(region=""))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth / STS
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_no_role_uses_base_creds(self) -> None:
        backend = FakeAwsWorkspacesBackend(pages=[WorkspacePage(workspaces=(_ws("ws-1"),))])
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        await _drain(conn, make_context(), cfg, plan)
        assert "assume_role" not in backend.calls

    async def test_role_arn_triggers_assume_role_with_external_id(self) -> None:
        backend = FakeAwsWorkspacesBackend(pages=[WorkspacePage(workspaces=(_ws("ws-1"),))])
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config(
            role_arn="arn:aws:iam::123456789012:role/platform-workspaces-ops",
            secret_refs=_refs(external_id=True),
        )
        plan = await conn.plan(cfg, "list_workspaces", {})
        await _drain(conn, make_context(), cfg, plan)
        assert backend.calls[0] == "assume_role"
        assert backend.assume_kwargs is not None
        assert backend.assume_kwargs["external_id"] == "ext-id-123"

    async def test_missing_resolver_raises_auth(self) -> None:
        backend = FakeAwsWorkspacesBackend()
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_paginates_and_flattens(self) -> None:
        backend = FakeAwsWorkspacesBackend(
            pages=[
                WorkspacePage(workspaces=(_ws("ws-1"),), next_token="p2"),
                WorkspacePage(workspaces=(_ws("ws-2"),)),
            ]
        )
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["workspace_id"] for r in rows] == ["ws-1", "ws-2"]
        assert rows[0]["running_mode"] == "AUTO_STOP"
        assert rows[0]["compute_type"] == "STANDARD"

    async def test_directory_scope_passed(self) -> None:
        backend = FakeAwsWorkspacesBackend(pages=[WorkspacePage(workspaces=(_ws("ws-1"),))])
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config(directory_id="d-9067")
        plan = await conn.plan(cfg, "list_workspaces", {})
        await _drain(conn, make_context(), cfg, plan)
        assert backend.describe_kwargs is not None
        assert backend.describe_kwargs["directory_id"] == "d-9067"

    async def test_max_events_caps(self) -> None:
        backend = FakeAwsWorkspacesBackend(
            pages=[WorkspacePage(workspaces=tuple(_ws(f"ws-{i}") for i in range(10)))]
        )
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_workspace_passes_id(self) -> None:
        backend = FakeAwsWorkspacesBackend(pages=[WorkspacePage(workspaces=(_ws("ws-7"),))])
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_workspace", {"workspace_id": "ws-7"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["workspace_id"] == "ws-7"
        assert backend.describe_kwargs is not None
        assert backend.describe_kwargs["workspace_ids"] == ("ws-7",)

    async def test_get_workspace_missing_is_not_found(self) -> None:
        backend = FakeAwsWorkspacesBackend(pages=[WorkspacePage(workspaces=())])
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_workspace", {"workspace_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Actions (reboot / start / stop)
# ---------------------------------------------------------------------------


class TestActions:
    @pytest.mark.parametrize(
        ("capability", "action"),
        [
            ("reboot_workspace", "reboot"),
            ("start_workspace", "start"),
            ("stop_workspace", "stop"),
        ],
    )
    async def test_power_action_dispatch(self, capability: str, action: str) -> None:
        backend = FakeAwsWorkspacesBackend()
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, capability, {"workspace_id": "ws-1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["action"] == action
        assert backend.power_kwargs is not None
        assert backend.power_kwargs["action"] == action
        assert backend.power_kwargs["workspace_id"] == "ws-1"

    async def test_power_action_reports_failures(self) -> None:
        backend = FakeAwsWorkspacesBackend(
            power=PowerActionResult(
                action="stop",
                workspace_id="ws-1",
                failed_requests=({"workspace_id": "ws-1", "error_code": "X"},),
            )
        )
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "stop_workspace", {"workspace_id": "ws-1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is False
        assert rows[0]["failed_requests"][0]["error_code"] == "X"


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
            ("InternalServerException", TransientTargetError),
            ("ValidationException", TerminalError),
        ],
    )
    async def test_aws_codes_map(self, code: str, exc: type[Exception]) -> None:
        backend = FakeAwsWorkspacesBackend(
            raise_on="describe_workspaces", error=AwsError(code, "x")
        )
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_action_error_maps(self) -> None:
        backend = FakeAwsWorkspacesBackend(
            raise_on="power_action", error=AwsError("AccessDeniedException", "x")
        )
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "reboot_workspace", {"workspace_id": "ws-1"})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_http_5xx_is_transient(self) -> None:
        backend = FakeAwsWorkspacesBackend(
            raise_on="describe_workspaces",
            error=AwsError("Weird", "x", http_status=502),
        )
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        with pytest.raises(TransientTargetError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        backend = FakeAwsWorkspacesBackend(
            pages=[WorkspacePage(workspaces=(_ws("ws-1", **{POISON_MARKER: True}),))]
        )
        conn = AwsWorkspacesConnector(backend=backend)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)
