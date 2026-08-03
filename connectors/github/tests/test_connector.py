"""Unit tests for GitHubConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches
the network. The 9-method contract is exercised by ``TestContract``; the
Link-header pagination, unauthenticated path, error taxonomy, and poison
paths get their own classes.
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

from cf_connector_github import (
    HTTPClient,
    HTTPResponse,
    POISON_MARKER,
    GitHubConnector,
)


# ---------------------------------------------------------------------------
# Test fakes
# ---------------------------------------------------------------------------


class FakeHTTP:
    """Deterministic HTTP fake.

    ``script`` maps (url, params) -> HTTPResponse. Every call is captured
    on ``calls`` so tests can assert on the exact sequence of URLs.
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


def _ok(body: Any, headers: dict[str, str] | None = None) -> HTTPResponse:
    return HTTPResponse(status_code=200, body=body, headers=headers or {})


def _err(status: int, headers: dict[str, str] | None = None) -> HTTPResponse:
    return HTTPResponse(status_code=status, body={}, headers=headers or {})


def make_config(*, with_token: bool = True, **overrides: Any) -> ConnectionConfig:
    secret_refs = (
        {"token": SecretRef(uri="vault://kv/data/tenants/acme/github#token")}
        if with_token
        else {}
    )
    return ConnectionConfig(
        connector="github",
        connector_version="0.1.0",
        tenant="acme",
        values={
            "base_url": overrides.pop("base_url", "https://api.github.com"),
            "owner": overrides.pop("owner", "octocat"),
            "repo": overrides.pop("repo", "hello-world"),
        },
        secret_refs=secret_refs,
        **overrides,
    )


def make_context(*, token_value: str = "ghp-xyz", with_resolver: bool = True) -> RunContext:
    resolver = None
    if with_resolver:
        resolver = InMemorySecretResolver()
        resolver.register(
            "vault://kv/data/tenants/acme/github#token", token_value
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
        assert isinstance(GitHubConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await GitHubConnector().spec()
        assert pkg.name == "github"
        assert pkg.version == "0.2.0"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {
            "list_issues",
            "list_pull_requests",
            "list_commits",
            "get_issue",
            "get_repo",
        }

    async def test_spec_list_issues_advertises_pagination(self) -> None:
        pkg = await GitHubConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_issues")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_token_is_optional(self) -> None:
        pkg = await GitHubConnector().spec()
        token_field = next(f for f in pkg.config_schema.fields if f.name == "token")
        assert token_field.required is False

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError):
            await GitHubConnector().validate(make_config(base_url="http://insecure"))

    async def test_validate_requires_owner_and_repo(self) -> None:
        cfg = ConnectionConfig(
            connector="github",
            connector_version="0.1.0",
            tenant="acme",
            values={"base_url": "https://api.github.com", "owner": "octocat"},
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="repo"):
            await GitHubConnector().validate(cfg)

    async def test_validate_accepts_config_without_token(self) -> None:
        # Unauthenticated public reads are a first-class path.
        await GitHubConnector().validate(make_config(with_token=False))

    async def test_discover_returns_static_catalog(self) -> None:
        cat = await GitHubConnector().discover(make_config())
        assert cat["objects"][0]["name"] == "Issue"
        assert cat["objects"][0]["repository"] == "octocat/hello-world"

    async def test_plan_list_issues(self) -> None:
        plan = await GitHubConnector().plan(
            make_config(), "list_issues", {"since": "2025-01-01T00:00:00Z"}
        )
        assert isinstance(plan, ExecutionPlan)
        assert plan.capability == "list_issues"
        assert plan.hints["since"] == "2025-01-01T00:00:00Z"

    async def test_plan_get_issue_coerces_numeric_string(self) -> None:
        plan = await GitHubConnector().plan(make_config(), "get_issue", {"number": "42"})
        assert plan.partitions[0].bounds["number"] == 42

    async def test_plan_get_issue_rejects_non_numeric(self) -> None:
        with pytest.raises(ConfigError, match="number"):
            await GitHubConnector().plan(make_config(), "get_issue", {"number": "abc"})

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await GitHubConnector().plan(make_config(), "delete_repo", {})

    async def test_health_healthy_for_good_config(self) -> None:
        report = await GitHubConnector().health(make_config())
        assert report.status is HealthStatus.HEALTHY

    async def test_health_unhealthy_for_bad_config(self) -> None:
        report = await GitHubConnector().health(
            ConnectionConfig(
                connector="github",
                connector_version="0.1.0",
                tenant="acme",
                values={"base_url": "http://insecure"},
                secret_refs={},
            )
        )
        assert report.status is HealthStatus.UNHEALTHY

    async def test_checkpoint_zero_on_fresh_run(self) -> None:
        cp = await GitHubConnector().checkpoint(make_context())
        assert cp.sequence == 0
        assert cp.records_emitted == 0

    async def test_upgrade_defaults_to_noop(self) -> None:
        plan = await GitHubConnector().upgrade("0.1.0", "0.2.0")
        assert plan.from_version == "0.1.0"
        assert plan.to_version == "0.2.0"

    async def test_teardown_is_noop(self) -> None:
        assert await GitHubConnector().teardown(make_config()) is None


# ---------------------------------------------------------------------------
# execute() — list_issues
# ---------------------------------------------------------------------------


class TestExecuteListIssues:
    async def test_single_page_returns_records(self) -> None:
        page = _ok([{"number": 1, "title": "a"}, {"number": 2, "title": "b"}])
        http = FakeHTTP(lambda url, params: page)
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "list_issues", {})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["number"] for r in records] == [1, 2]

    async def test_walks_link_header_next(self) -> None:
        page1 = _ok(
            [{"number": 1}, {"number": 2}],
            headers={
                "Link": (
                    '<https://api.github.com/repositories/1/issues?page=2>; '
                    'rel="next", <https://api.github.com/repositories/1/issues?page=2>; '
                    'rel="last"'
                )
            },
        )
        page2 = _ok([{"number": 3}])  # no Link header ⇒ end
        responses = iter([page1, page2])
        http = FakeHTTP(lambda url, params: next(responses))
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "list_issues", {})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["number"] for r in records] == [1, 2, 3]
        # First call hits the issues endpoint; second follows the next URL.
        assert http.calls[0][0].endswith("/repos/octocat/hello-world/issues")
        assert http.calls[1][0].endswith("/repositories/1/issues?page=2")
        # The follow-up carries no params (they're baked into the next URL).
        assert http.calls[1][1] is None

    async def test_filters_out_pull_requests(self) -> None:
        page = _ok(
            [
                {"number": 1, "title": "issue"},
                {"number": 2, "title": "a PR", "pull_request": {"url": "..."}},
                {"number": 3, "title": "issue"},
            ]
        )
        http = FakeHTTP(lambda url, params: page)
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "list_issues", {})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["number"] for r in records] == [1, 3]

    async def test_max_events_caps_emission(self) -> None:
        page = _ok([{"number": n} for n in range(10)])
        http = FakeHTTP(lambda url, params: page)
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "list_issues", {"max_events": 3})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["number"] for r in records] == [0, 1, 2]

    async def test_bearer_header_is_sent_when_token_present(self) -> None:
        page = _ok([{"number": 1}])
        http = FakeHTTP(lambda url, params: page)
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "list_issues", {})
        async for _ in c.execute(make_context(token_value="secret-tok"), make_config(), plan):
            pass
        assert http.calls[0][2]["Authorization"] == "Bearer secret-tok"
        assert http.calls[0][2]["User-Agent"]  # GitHub requires UA

    async def test_no_auth_header_when_unauthenticated(self) -> None:
        page = _ok([{"number": 1}])
        http = FakeHTTP(lambda url, params: page)
        c = GitHubConnector(http=http)
        cfg = make_config(with_token=False)
        plan = await c.plan(cfg, "list_issues", {})
        async for _ in c.execute(make_context(with_resolver=False), cfg, plan):
            pass
        assert "Authorization" not in http.calls[0][2]


# ---------------------------------------------------------------------------
# execute() — get_issue
# ---------------------------------------------------------------------------


class TestExecuteGetIssue:
    async def test_returns_the_record_body(self) -> None:
        http = FakeHTTP(lambda url, params: _ok({"number": 7, "title": "hi"}))
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "get_issue", {"number": 7})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert records == [{"number": 7, "title": "hi"}]
        assert http.calls[0][0].endswith("/repos/octocat/hello-world/issues/7")


class TestExecuteGetRepo:
    async def test_returns_repo_metadata(self) -> None:
        http = FakeHTTP(
            lambda url, params: _ok({"id": 1, "full_name": "octocat/hello-world", "private": False})
        )
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "get_repo", {})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert records[0]["full_name"] == "octocat/hello-world"
        # Hits the repo root, not a sub-resource.
        assert http.calls[0][0].endswith("/repos/octocat/hello-world")


class TestExecuteListPullRequests:
    async def test_hits_pulls_endpoint_with_state(self) -> None:
        http = FakeHTTP(lambda url, params: _ok([{"number": 1}, {"number": 2}]))
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "list_pull_requests", {"state": "open"})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["number"] for r in records] == [1, 2]
        assert http.calls[0][0].endswith("/repos/octocat/hello-world/pulls")
        assert http.calls[0][1]["state"] == "open"

    async def test_does_not_filter_pull_requests(self) -> None:
        # Unlike list_issues, the pulls endpoint should keep every record.
        http = FakeHTTP(
            lambda url, params: _ok(
                [{"number": 1, "pull_request": {"url": "..."}}, {"number": 2}]
            )
        )
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "list_pull_requests", {})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["number"] for r in records] == [1, 2]


class TestExecuteListCommits:
    async def test_hits_commits_endpoint_without_state_param(self) -> None:
        http = FakeHTTP(lambda url, params: _ok([{"sha": "abc"}, {"sha": "def"}]))
        c = GitHubConnector(http=http)
        plan = await c.plan(
            make_config(), "list_commits", {"since": "2025-01-01T00:00:00Z", "sha": "main"}
        )
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["sha"] for r in records] == ["abc", "def"]
        assert http.calls[0][0].endswith("/repos/octocat/hello-world/commits")
        params = http.calls[0][1]
        # commits endpoint doesn't take a state param, but does take since/sha.
        assert "state" not in params
        assert params["since"] == "2025-01-01T00:00:00Z"
        assert params["sha"] == "main"


# ---------------------------------------------------------------------------
# Error taxonomy
# ---------------------------------------------------------------------------


class TestErrorTaxonomyMapping:
    async def _run_get_with(self, response: HTTPResponse) -> None:
        http = FakeHTTP(lambda url, params: response)
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "get_issue", {"number": 1})
        async for _ in c.execute(make_context(), make_config(), plan):
            pass

    async def test_401_becomes_auth_error(self) -> None:
        with pytest.raises(AuthError):
            await self._run_get_with(_err(401))

    async def test_403_without_budget_is_auth_error(self) -> None:
        with pytest.raises(AuthError):
            await self._run_get_with(_err(403, headers={"X-RateLimit-Remaining": "42"}))

    async def test_403_with_exhausted_budget_is_rate_limited(self) -> None:
        with pytest.raises(RateLimitedError):
            await self._run_get_with(_err(403, headers={"X-RateLimit-Remaining": "0"}))

    async def test_404_becomes_not_found(self) -> None:
        with pytest.raises(NotFoundError):
            await self._run_get_with(_err(404))

    async def test_429_becomes_rate_limited(self) -> None:
        with pytest.raises(RateLimitedError) as exc_info:
            await self._run_get_with(_err(429, headers={"Retry-After": "30"}))
        assert exc_info.value.retry_after_seconds == 30.0

    async def test_503_becomes_transient(self) -> None:
        with pytest.raises(TransientTargetError):
            await self._run_get_with(_err(503))

    async def test_422_becomes_terminal(self) -> None:
        with pytest.raises(TerminalError):
            await self._run_get_with(_err(422))


# ---------------------------------------------------------------------------
# Poison / secret resolution
# ---------------------------------------------------------------------------


class TestPoisonRecord:
    async def test_poison_marker_triggers_terminal_error(self) -> None:
        page = _ok([{"number": 1}, {"number": 2, POISON_MARKER: True}])
        http = FakeHTTP(lambda url, params: page)
        c = GitHubConnector(http=http)
        plan = await c.plan(make_config(), "list_issues", {})
        records: list[dict[str, Any]] = []
        with pytest.raises(TerminalError, match="poison"):
            async for r in c.execute(make_context(), make_config(), plan):
                records.append(r)
        assert [r["number"] for r in records] == [1]


class TestSecretResolution:
    async def test_declared_ref_without_resolver_is_auth_error(self) -> None:
        http = FakeHTTP(lambda url, params: _ok([]))
        c = GitHubConnector(http=http)
        # Config declares a token ref, but the context has no resolver.
        ctx = RunContext(
            run_id="run-x",
            tenant="acme",
            trace_id="trace-x",
            idempotency_key="idem-x",
            deadline=datetime.now(UTC) + timedelta(minutes=1),
            attempt=1,
        )
        plan = await c.plan(make_config(), "list_issues", {})
        with pytest.raises(AuthError):
            async for _ in c.execute(ctx, make_config(), plan):
                pass


class TestEntryPoint:
    def test_class_is_discoverable_by_plugin_loader(self) -> None:
        from runtime_worker import PluginLoader  # noqa: PLC0415

        loader = PluginLoader()
        loader.register("github", GitHubConnector)
        assert "github" in loader.names
        cls = loader.get("github")
        assert issubclass(cls, ConnectorPlugin)
        assert isinstance(loader.instantiate("github"), ConnectorPlugin)
