"""Tests for the Phase 10 anti-token-passthrough guard in the executor.

The guard is the last line of defence: even if northbound-mcp regressed
and forwarded an inbound Keycloak bearer as a ``config_values`` entry,
or a rogue caller stuffed a bearer into ``secret_refs``, the executor
must refuse to run and record a ``passthrough`` mint-failure metric.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from cf_core import ExecutionPlan

from runtime_worker.bus import RunRequest
from runtime_worker.executor import Executor, TokenPassthroughError, _scrub_for_passthrough


class _NoopPlugin:
    async def validate(self, _config) -> None:  # noqa: D401
        return None

    async def plan(self, _config, _capability, _input) -> ExecutionPlan:
        return ExecutionPlan(plan_id="noop", capability="orders_pull")

    async def execute(self, _ctx, _config, _plan):
        if False:  # pragma: no cover
            yield {}

    async def checkpoint(self, _ctx):
        return None

    async def health(self, _config):
        return None


def _base_request(**overrides: object) -> RunRequest:
    defaults: dict[str, object] = {
        "run_id": "run-1",
        "tenant": "acme",
        "connector": "salesforce",
        "connector_version": "1.0.0",
        "capability": "orders_pull",
        "config_values": {},
        "secret_refs": {},
        "input": {},
        "idempotency_key": "idem",
        "trace_id": "trace-xyz",
        "deadline": datetime.now(UTC) + timedelta(minutes=5),
        "attempt": 1,
    }
    defaults.update(overrides)
    return RunRequest(**defaults)  # type: ignore[arg-type]


class TestScrubHelper:
    def test_clean_request_passes(self) -> None:
        _scrub_for_passthrough(
            _base_request(
                config_values={"account": "acme"},
                secret_refs={"token": "vault://kv/data/x#token"},
            )
        )

    def test_bearer_in_config_values_rejected(self) -> None:
        req = _base_request(config_values={"authz": "Bearer eyJhbGciOiJSUzI1"})
        with pytest.raises(TokenPassthroughError):
            _scrub_for_passthrough(req)

    def test_raw_jwt_in_config_values_rejected(self) -> None:
        req = _base_request(
            config_values={"session": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9"}
        )
        with pytest.raises(TokenPassthroughError):
            _scrub_for_passthrough(req)

    def test_basic_auth_in_config_values_rejected(self) -> None:
        req = _base_request(config_values={"legacy": "Basic dXNlcjpwYXNz"})
        with pytest.raises(TokenPassthroughError):
            _scrub_for_passthrough(req)

    def test_short_string_not_flagged(self) -> None:
        # A very short string that happens to start with 'bearer' is
        # not a token; skipping keeps false-positives at bay.
        _scrub_for_passthrough(_base_request(config_values={"code": "bear"}))


class TestExecutorRefusesPassthrough:
    @pytest.mark.asyncio
    async def test_passthrough_becomes_terminal_error(self) -> None:
        executor = Executor()
        req = _base_request(config_values={"authz": "Bearer eyJraWQiOiJhIn0"})
        result = await executor.run_once(_NoopPlugin(), req)
        assert result.status == "terminal_error"
        assert result.error_type == "TerminalError"
        assert "forwarded auth token" in (result.error_message or "")

    @pytest.mark.asyncio
    async def test_clean_request_still_runs(self) -> None:
        executor = Executor()
        req = _base_request(secret_refs={"token": "vault://kv/data/x#token"})
        result = await executor.run_once(_NoopPlugin(), req)
        assert result.status == "ok"


class TestBrokerBuilder:
    def test_empty_url_returns_in_memory_broker(self) -> None:
        from cf_auth import InMemoryAuthBroker

        from runtime_worker.broker import build_broker
        from runtime_worker.settings import WorkerSettings

        settings = WorkerSettings(vault_broker_url="")
        broker = build_broker(settings)
        assert isinstance(broker, InMemoryAuthBroker)

    def test_url_without_token_raises(self) -> None:
        from runtime_worker.broker import build_broker
        from runtime_worker.settings import WorkerSettings

        settings = WorkerSettings(
            vault_broker_url="https://vault",
            vault_broker_token="",
        )
        with pytest.raises(RuntimeError):
            build_broker(settings)

    def test_url_and_token_returns_vault_broker(self) -> None:
        from cf_auth import VaultAuthBroker

        from runtime_worker.broker import build_broker
        from runtime_worker.settings import WorkerSettings

        settings = WorkerSettings(
            vault_broker_url="https://vault",
            vault_broker_token="root",
        )
        # VaultAuthBroker construction requires hvac; skip if missing.
        try:
            broker = build_broker(settings)
        except RuntimeError as exc:
            if "hvac" in str(exc):
                pytest.skip("hvac not installed")
            raise
        assert isinstance(broker, VaultAuthBroker)

    @pytest.mark.asyncio
    async def test_build_resolver_wires_metric_hooks(self) -> None:
        # Just check the resolver returns cleanly and mints via the
        # supplied broker. The metric increments themselves are covered
        # by cf-telemetry tests.
        from cf_auth import InMemoryAuthBroker
        from cf_core import SecretRef

        from runtime_worker.broker import build_resolver

        broker = InMemoryAuthBroker()
        resolver = build_resolver(
            broker=broker, tenant="acme", connector="sf", run_id="r1"
        )
        value = await resolver.resolve(
            SecretRef(uri="vault://kv/data/x#token", auth_profile="api_key")
        )
        assert value  # non-empty