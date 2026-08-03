"""GitHubConnector — 9-method canonical contract impl (API-tool lane).

Design notes
------------

* All I/O flows through the injectable ``HTTPClient`` Protocol, so unit
  tests inject a fake and never touch the network. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* ``list_issues`` implements the ``PAGINATION`` trait via
  ``SupportsPagination.paginate``. GitHub paginates with the **Link
  response header** (``rel="next"``), not a body field — so the fetch
  callback returns the next page's absolute URL as its cursor and stops
  when GitHub omits ``rel="next"``.
* Authentication is **optional**. With a fine-grained PAT the connector
  sends ``Authorization: Bearer <token>`` (higher rate limits, private
  repos); without one it runs unauthenticated against public repos. This
  is what lets the demo smoke-test the read path before a real secret is
  provisioned in Vault.
* GitHub's ``/issues`` listing includes pull requests (a PR is an issue
  in GitHub's data model). We filter those out — objects carrying a
  ``pull_request`` key — so the capability returns *issues*, not PRs.
* ``POISON_MARKER`` in a record trips ``TerminalError`` from ``execute``;
  the runtime routes those to the DLQ. Mirrors the salesforce reference
  connector so the DLQ e2e path is exercisable here too.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from cf_core import (
    Capability,
    CapabilityMode,
    CapabilityTrait,
    Checkpoint,
    ConfigField,
    ConfigSchema,
    ConnectionConfig,
    ConnectorPackage,
    ExecutionPlan,
    HealthReport,
    HealthStatus,
    PlanPartition,
)
from cf_sdk import (
    AuthError,
    ConfigError,
    ConnectorPlugin,
    NotFoundError,
    Page,
    RateLimitedError,
    RunContext,
    SupportsPagination,
    TerminalError,
    TransientTargetError,
)

POISON_MARKER = "__cf_poison__"
"""Records that contain this marker key trip TerminalError in ``execute``."""

DEFAULT_BASE_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
#: GitHub *requires* a User-Agent header on every request.
USER_AGENT = "connector-framework-github/0.1.0"

#: Parses one ``<url>; rel="next"`` segment out of a Link header. GitHub
#: returns a comma-separated list of these; we only care about ``next``.
_LINK_NEXT = re.compile(r'<(?P<url>[^>]+)>\s*;\s*rel="next"')


# ---------------------------------------------------------------------------
# Injectable HTTP transport
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HTTPResponse:
    """Minimal HTTP response shape the connector consumes.

    ``body`` is typed ``Any`` because GitHub list endpoints return a
    top-level JSON **array** while single-resource endpoints return an
    **object**. Tests build these directly; production wraps an
    ``httpx.Response``.
    """

    status_code: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class HTTPClient(Protocol):
    """Async HTTP client Protocol so tests can inject a fake."""

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse: ...


class _HttpxClient:
    """Fallback ``HTTPClient`` on top of ``httpx``.

    Kept behind a lazy import so importing this module in an
    ``httpx``-free environment never fails.
    """

    def __init__(self, timeout_seconds: float = 30.0) -> None:
        self._timeout = timeout_seconds

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(url, headers=headers, params=params)
            try:
                body: Any = resp.json() if resp.content else {}
            except Exception:
                body = {}
            return HTTPResponse(
                status_code=resp.status_code,
                body=body,
                headers=dict(resp.headers),
            )


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class GitHubConnector(ConnectorPlugin, SupportsPagination):
    """Declarative GitHub REST connector (issues)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        # http is None by default; the runtime instantiates the plugin
        # via the zero-arg constructor. Tests inject a fake.
        self._http = http

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="github",
            version="0.2.0",
            display_name="GitHub",
            description=(
                "Declarative REST connector for GitHub. Supports "
                "list_issues, list_pull_requests, list_commits (all "
                "paginated via the Link header), and the single-fetch "
                "get_issue / get_repo. Auth is an optional fine-grained PAT."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=False,
                        default=DEFAULT_BASE_URL,
                        description=(
                            "GitHub API base URL. Defaults to "
                            "https://api.github.com; set to a GitHub "
                            "Enterprise Server URL (…/api/v3) for GHE."
                        ),
                    ),
                    ConfigField(
                        name="owner",
                        type="string",
                        required=True,
                        description="Repository owner (user or organisation).",
                    ),
                    ConfigField(
                        name="repo",
                        type="string",
                        required=True,
                        description="Repository name.",
                    ),
                    ConfigField(
                        name="token",
                        type="secret",
                        required=False,
                        description=(
                            "Fine-grained personal access token with "
                            "read-only Issues + Contents scope. Optional: "
                            "omit to read public repos unauthenticated "
                            "(subject to GitHub's low anonymous rate limit)."
                        ),
                        # A PAT is a bearer API key from the broker's POV.
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_issues",
                    display_name="List issues",
                    description=(
                        "Fetch repository issues updated on or after the "
                        "caller-supplied cursor, walking the Link header. "
                        "Pull requests are filtered out."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_pull_requests",
                    display_name="List pull requests",
                    description=(
                        "Fetch repository pull requests, walking the Link "
                        "header. Honours state (open/closed/all)."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_commits",
                    display_name="List commits",
                    description=(
                        "Fetch commits on the repository's default (or "
                        "given) branch, walking the Link header. Honours "
                        "since and sha (branch/ref)."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_issue",
                    display_name="Get one issue",
                    description="Fetch a single issue by its number.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="get_repo",
                    display_name="Get repository",
                    description="Fetch the repository's metadata object.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        base_url = config.values.get("base_url", DEFAULT_BASE_URL)
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ConfigError("base_url must be an https URL")
        owner = config.values.get("owner")
        if not isinstance(owner, str) or not owner:
            raise ConfigError("owner is required")
        repo = config.values.get("repo")
        if not isinstance(repo, str) or not repo:
            raise ConfigError("repo is required")
        # token is optional (unauthenticated public reads); if a secret
        # ref *is* declared it must be non-empty. Nothing else to check —
        # the value itself is resolved at execution time.

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        # Static catalog rather than probing the API — real integrations
        # extend this to walk /repos/{owner}/{repo} and enumerate objects.
        owner = config.values.get("owner", "")
        repo = config.values.get("repo", "")
        return {
            "objects": [
                {
                    "name": "Issue",
                    "repository": f"{owner}/{repo}",
                    "capabilities": ["list_issues", "get_issue"],
                    "id_field": "number",
                    "cursor_field": "updated_at",
                },
                {
                    "name": "PullRequest",
                    "repository": f"{owner}/{repo}",
                    "capabilities": ["list_pull_requests"],
                    "id_field": "number",
                    "cursor_field": "updated_at",
                },
                {
                    "name": "Commit",
                    "repository": f"{owner}/{repo}",
                    "capabilities": ["list_commits"],
                    "id_field": "sha",
                    "cursor_field": "commit.author.date",
                },
                {
                    "name": "Repository",
                    "repository": f"{owner}/{repo}",
                    "capabilities": ["get_repo"],
                    "id_field": "id",
                    "cursor_field": None,
                },
            ]
        }

    # ---------------- 4. plan ----------------

    #: Maps a list-family capability to its repo sub-resource path segment.
    _LIST_ENDPOINTS = {
        "list_issues": "issues",
        "list_pull_requests": "pulls",
        "list_commits": "commits",
    }

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        endpoint = self._LIST_ENDPOINTS.get(capability)
        if endpoint is not None:
            since = input.get("since")
            state = input.get("state", "all")
            per_page = int(input.get("per_page", 100))
            max_events = input.get("max_events")
            # ``sha`` selects a branch/ref for list_commits; ignored elsewhere.
            sha = input.get("sha")
            return ExecutionPlan(
                plan_id=f"gh-{endpoint}-{since or 'full'}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"{endpoint}/all",
                        bounds={"since": since, "state": state},
                    ),
                ),
                batch_size=per_page,
                hints={
                    "endpoint": endpoint,
                    "since": since,
                    "state": state,
                    "per_page": per_page,
                    "max_events": max_events,
                    "sha": sha,
                },
            )
        if capability == "get_issue":
            number = input.get("number")
            if not isinstance(number, int):
                # Accept a numeric string too — the console sends strings.
                try:
                    number = int(str(number))
                except (TypeError, ValueError):
                    raise ConfigError("get_issue requires integer 'number'")
            return ExecutionPlan(
                plan_id=f"gh-get-issue-{number}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"issues/{number}",
                        bounds={"number": number},
                    ),
                ),
            )
        if capability == "get_repo":
            return ExecutionPlan(
                plan_id="gh-get-repo",
                capability=capability,
                partitions=(PlanPartition(key="repo", bounds={}),),
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        headers = await self._headers(context, config)
        base = self._base(config)
        owner = config.values["owner"]
        repo = config.values["repo"]

        if plan.capability in self._LIST_ENDPOINTS:
            async for rec in self._execute_list(plan, base, owner, repo, headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_issue":
            number = plan.partitions[0].bounds["number"]
            url = f"{base}/repos/{owner}/{repo}/issues/{number}"
            async for rec in self._execute_get(url, headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_repo":
            url = f"{base}/repos/{owner}/{repo}"
            async for rec in self._execute_get(url, headers):
                _guard_poison(rec)
                yield rec
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        from datetime import UTC, datetime  # noqa: PLC0415

        plan_id = context.attributes.get("plan_id", f"gh-{context.run_id}")
        partition_key = context.attributes.get("partition_key", "issues/all")
        if context.checkpoint is not None:
            latest = await context.checkpoint.load(
                plan_id=plan_id, partition_key=partition_key
            )
            if latest is not None:
                return latest
        return Checkpoint(
            plan_id=plan_id,
            partition_key=partition_key,
            token="",
            records_emitted=0,
            created_at=datetime.now(UTC),
            sequence=0,
        )

    # ---------------- 7. health ----------------

    async def health(self, config: ConnectionConfig) -> HealthReport:
        try:
            await self.validate(config)
        except Exception as exc:
            return HealthReport(status=HealthStatus.UNHEALTHY, message=str(exc))
        # Validate-only so health is fast and doesn't spend the caller's
        # GitHub rate-limit quota.
        return HealthReport(status=HealthStatus.HEALTHY, message="config valid")

    # ---------------- 8. upgrade / 9. teardown ----------------
    # Both use the ConnectorPlugin defaults (no upgrade actions, no
    # teardown side-effects).

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _http_client(self) -> HTTPClient:
        if self._http is not None:
            return self._http
        self._http = _HttpxClient()
        return self._http

    async def _headers(
        self, context: RunContext, config: ConnectionConfig
    ) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": USER_AGENT,
        }
        token = await self._resolve_token(context, config)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _resolve_token(
        self, context: RunContext, config: ConnectionConfig
    ) -> str | None:
        # Token is optional. No secret ref ⇒ unauthenticated request.
        ref = config.secret_refs.get("token")
        if ref is None:
            return None
        if context.secrets is None:
            raise AuthError("token secret_ref supplied but no resolver injected")
        value = await context.secrets.resolve(ref)
        if not isinstance(value, str) or not value:
            raise AuthError("resolved GitHub token was empty")
        return value

    def _base(self, config: ConnectionConfig) -> str:
        base = config.values.get("base_url", DEFAULT_BASE_URL)
        assert isinstance(base, str)
        return base.rstrip("/")

    async def _execute_list(
        self,
        plan: ExecutionPlan,
        base: str,
        owner: str,
        repo: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        endpoint = plan.hints.get("endpoint", "issues")
        since = plan.hints.get("since")
        state = plan.hints.get("state", "all")
        per_page = int(plan.hints.get("per_page", 100) or 100)
        max_events = plan.hints.get("max_events")
        sha = plan.hints.get("sha")
        start_url = f"{base}/repos/{owner}/{repo}/{endpoint}"

        # Each endpoint accepts a different query surface; only send what
        # it understands so GitHub doesn't 422 on an unknown param.
        params: dict[str, Any] = {"per_page": per_page}
        if endpoint in ("issues", "pulls"):
            params.update({"state": state, "sort": "updated", "direction": "asc"})
        if endpoint == "issues" and isinstance(since, str) and since:
            params["since"] = since
        if endpoint == "commits":
            if isinstance(since, str) and since:
                params["since"] = since
            if isinstance(sha, str) and sha:
                params["sha"] = sha

        # Only the issues listing needs PR filtering — a PR is an "issue"
        # in GitHub's model, so /issues returns both.
        drop_prs = endpoint == "issues"

        async def fetch(cursor: str | None) -> Page[str]:
            # First page: hit the base URL with params. Subsequent pages:
            # follow the absolute ``rel="next"`` URL verbatim (it already
            # encodes page/params), so we pass no params.
            if cursor is None:
                resp = await self._http_client().get(
                    start_url, headers=headers, params=params
                )
            else:
                resp = await self._http_client().get(cursor, headers=headers)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, list) else []
            records = tuple(
                r
                for r in body
                if isinstance(r, dict) and not (drop_prs and "pull_request" in r)
            )
            next_cursor = _next_link(resp.headers.get("Link"))
            return Page(records=records, next_cursor=next_cursor)

        emitted = 0
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None
        async for rec in SupportsPagination.paginate(fetch):
            yield rec
            emitted += 1
            if cap is not None and emitted >= cap:
                return

    async def _execute_get(
        self,
        url: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        resp = await self._http_client().get(url, headers=headers)
        _classify_http(resp)
        body = resp.body if isinstance(resp.body, dict) else {}
        yield body


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _next_link(link_header: str | None) -> str | None:
    """Extract the ``rel="next"`` URL from a GitHub Link header."""
    if not link_header:
        return None
    match = _LINK_NEXT.search(link_header)
    return match.group("url") if match else None


def _classify_http(resp: HTTPResponse) -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "github rate limit hit",
            retry_after_seconds=_retry_after(resp.headers),
        )
    if resp.status_code in (401, 403):
        # A 403 with the rate-limit budget exhausted is a *retryable*
        # rate limit, not an auth failure — GitHub signals both with 403.
        remaining = resp.headers.get("X-RateLimit-Remaining")
        if resp.status_code == 403 and remaining == "0":
            raise RateLimitedError(
                "github rate limit hit (secondary/primary)",
                retry_after_seconds=_retry_after(resp.headers),
            )
        raise AuthError(f"github auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("github resource not found")
    if 500 <= resp.status_code < 600:
        raise TransientTargetError(f"github upstream {resp.status_code}")
    raise TerminalError(f"github rejected the request: HTTP {resp.status_code}")


def _retry_after(headers: dict[str, str]) -> float | None:
    """Derive a retry delay from ``Retry-After`` or ``X-RateLimit-Reset``."""
    retry = headers.get("Retry-After")
    if retry is not None:
        try:
            return float(retry)
        except ValueError:
            pass
    reset = headers.get("X-RateLimit-Reset")
    if reset is not None:
        # X-RateLimit-Reset is an absolute UTC epoch second; convert to a
        # relative delay. Clamp negatives to 0 (already elapsed).
        import time  # noqa: PLC0415

        try:
            return max(0.0, float(reset) - time.time())
        except ValueError:
            return None
    return None


def _guard_poison(record: dict[str, Any]) -> None:
    """Trip TerminalError on records marked as poison (DLQ e2e affordance)."""
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('number', '<unknown>')!r}"
        )


__all__ = [
    "GitHubConnector",
    "HTTPClient",
    "HTTPResponse",
    "POISON_MARKER",
]
