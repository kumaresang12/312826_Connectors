"""SalesforceOrdersConnector — 9-method canonical contract impl.

Design notes
------------

* All I/O flows through the injectable ``HTTPClient`` Protocol. The
  connector never instantiates ``httpx.AsyncClient`` itself except in
  the ``_HttpxClient`` fallback used when the runtime hasn't wired an
  alternative — that means unit tests inject a fake and never touch
  the network.
* The pagination trait is implemented via ``SupportsPagination.paginate``,
  which walks Salesforce's ``nextRecordsUrl`` chain and stops when the
  API sets ``done=true``.
* ``POISON_MARKER`` in a record payload triggers ``TerminalError`` from
  ``execute()`` — the runtime routes those to the DLQ. The e2e test
  exercises that path.
"""

from __future__ import annotations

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
"""Records that contain this marker key trip TerminalError in ``execute``.

Used by the Phase 5.5 e2e test to drive a controlled poison record all the
way through the runtime -> DLQ -> ``dlq-replay`` loop without needing a
real Salesforce instance.
"""


# ---------------------------------------------------------------------------
# Injectable HTTP transport
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HTTPResponse:
    """Minimal HTTP response shape the connector consumes.

    Only the fields we actually use are here — status, headers, and a
    parsed JSON body. Tests build these directly; production wraps an
    ``httpx.Response``.
    """

    status_code: int
    body: dict[str, Any]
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
    """Fallback ``HTTPClient`` implementation on top of ``httpx``.

    Only used when the runtime doesn't inject a client, which in
    production is almost never — the runtime wires a pooled client at
    boot. Kept behind a lazy import so importing this module in an
    ``httpx``-free environment doesn't blow up.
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
                body = resp.json() if resp.content else {}
            except Exception:
                body = {}
            return HTTPResponse(
                status_code=resp.status_code,
                body=body if isinstance(body, dict) else {},
                headers=dict(resp.headers),
            )


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class SalesforceOrdersConnector(ConnectorPlugin, SupportsPagination):
    """Declarative Salesforce Orders REST connector."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        # http is None by default; the runtime instantiates the plugin
        # via the zero-arg constructor and doesn't inject anything. To
        # keep tests deterministic we accept an override; production
        # code paths that need a shared pool set this via a subclass.
        self._http = http

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="salesforce-orders",
            version="0.1.0",
            display_name="Salesforce Orders",
            description=(
                "Declarative REST connector for Salesforce Orders. "
                "Supports list_orders (paginated) and get_order (single fetch)."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="Salesforce base URL, e.g. https://acme.my.salesforce.com",
                    ),
                    ConfigField(
                        name="api_version",
                        type="string",
                        required=False,
                        default="v60.0",
                        description="Salesforce REST API version, defaults to v60.0.",
                    ),
                    ConfigField(
                        name="token",
                        type="secret",
                        required=True,
                        description=(
                            "OAuth bearer access token, minted per-run by the "
                            "Phase 10 auth broker via the client-credentials grant."
                        ),
                        auth_profile="oauth2_client_credentials",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_orders",
                    display_name="List orders",
                    description=(
                        "Fetch Salesforce Order records updated on or after "
                        "the caller-supplied cursor, walking nextRecordsUrl."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_order",
                    display_name="Get one order",
                    description="Fetch a single Order by id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        base_url = config.values.get("base_url")
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ConfigError("base_url must be an https URL")
        api_version = config.values.get("api_version", "v60.0")
        if not isinstance(api_version, str) or not api_version.startswith("v"):
            raise ConfigError("api_version must look like 'vNN.N'")
        if "token" not in config.secret_refs:
            raise ConfigError("missing secret ref 'token'")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        # We advertise a static discovered catalog rather than probing
        # sObjects/describe — real integrations extend this to walk the
        # /services/data/vXX.X/sobjects/Order/describe endpoint.
        return {
            "objects": [
                {
                    "name": "Order",
                    "capabilities": ["list_orders", "get_order"],
                    "id_field": "Id",
                    "cursor_field": "LastModifiedDate",
                }
            ]
        }

    # ---------------- 4. plan ----------------

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        if capability == "list_orders":
            since = input.get("since")
            limit = input.get("limit", 200)
            return ExecutionPlan(
                plan_id=f"sfo-list-{since or 'full'}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key="orders/all",
                        bounds={"since": since, "limit": limit},
                    ),
                ),
                batch_size=int(limit) if isinstance(limit, int) else None,
                hints={"since": since},
            )
        if capability == "get_order":
            order_id = input.get("order_id")
            if not isinstance(order_id, str) or not order_id:
                raise ConfigError("get_order requires string 'order_id'")
            return ExecutionPlan(
                plan_id=f"sfo-get-{order_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"orders/{order_id}",
                        bounds={"order_id": order_id},
                    ),
                ),
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        token = await self._resolve_token(context, config)
        base = self._base(config)
        api = config.values.get("api_version", "v60.0")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

        if plan.capability == "list_orders":
            async for rec in self._execute_list(plan, base, api, headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_order":
            async for rec in self._execute_get(plan, base, api, headers):
                _guard_poison(rec)
                yield rec
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        # Cheap: prefer whatever the runtime-injected handle already has
        # for this partition; otherwise return an empty starting cursor.
        from datetime import UTC, datetime  # noqa: PLC0415

        plan_id = context.attributes.get("plan_id", f"sfo-{context.run_id}")
        partition_key = context.attributes.get("partition_key", "orders/all")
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
        # We could probe /services/data/ here; keeping it validate-only
        # so health is fast and doesn't consume Salesforce's API quota.
        return HealthReport(status=HealthStatus.HEALTHY, message="config valid")

    # ---------------- 8. upgrade ----------------
    # 9. teardown
    # (both use the ConnectorPlugin defaults — no upgrade actions, no
    # teardown side-effects.)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _http_client(self) -> HTTPClient:
        # Lazy-instantiate the fallback so importing this module in an
        # ``httpx``-free environment never fails.
        if self._http is not None:
            return self._http
        self._http = _HttpxClient()
        return self._http

    async def _resolve_token(
        self, context: RunContext, config: ConnectionConfig
    ) -> str:
        ref = config.secret_refs.get("token")
        if ref is None:
            raise AuthError("no token secret_ref supplied")
        if context.secrets is None:
            raise AuthError("runtime did not inject a secret resolver")
        # SecretResolver.resolve takes the SecretRef; the SDK returns
        # str-typed plaintext on success.
        value = await context.secrets.resolve(ref)
        if not isinstance(value, str) or not value:
            raise AuthError("resolved token was empty")
        return value

    def _base(self, config: ConnectionConfig) -> str:
        base = config.values["base_url"]
        assert isinstance(base, str)
        return base.rstrip("/")

    async def _execute_list(
        self,
        plan: ExecutionPlan,
        base: str,
        api: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        since = plan.hints.get("since")
        soql = "SELECT Id, OrderNumber, LastModifiedDate FROM Order"
        if isinstance(since, str) and since:
            soql += f" WHERE LastModifiedDate >= {since}"
        soql += " ORDER BY LastModifiedDate ASC"
        start_url = f"{base}/services/data/{api}/query"
        params = {"q": soql}

        async def fetch(cursor: str | None) -> Page[str]:
            # ``cursor`` is the ``nextRecordsUrl`` after the first page;
            # Salesforce returns it as an absolute path, so we prepend
            # ``base`` for the next request.
            if cursor is None:
                resp = await self._http_client().get(
                    start_url, headers=headers, params=params
                )
            else:
                resp = await self._http_client().get(
                    f"{base}{cursor}", headers=headers
                )
            _classify_http(resp)
            records = tuple(
                r for r in resp.body.get("records", []) if isinstance(r, dict)
            )
            done = bool(resp.body.get("done", True))
            next_url = resp.body.get("nextRecordsUrl")
            next_cursor = (
                next_url if not done and isinstance(next_url, str) else None
            )
            return Page(records=records, next_cursor=next_cursor)

        async for rec in SupportsPagination.paginate(fetch):
            yield rec

    async def _execute_get(
        self,
        plan: ExecutionPlan,
        base: str,
        api: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        order_id = plan.partitions[0].bounds["order_id"]
        url = f"{base}/services/data/{api}/sobjects/Order/{order_id}"
        resp = await self._http_client().get(url, headers=headers)
        _classify_http(resp)
        yield resp.body


# ---------------------------------------------------------------------------
# HTTP status -> SDK error taxonomy
# ---------------------------------------------------------------------------


def _classify_http(resp: HTTPResponse) -> None:
    """Map an HTTP response to the SDK error taxonomy.

    Everything under 400 returns cleanly; the taxonomy split matters
    for retryable-vs-terminal, which the runtime uses to decide DLQ
    routing (ADR-0003).
    """
    if resp.status_code < 400:
        return
    if resp.status_code == 401 or resp.status_code == 403:
        raise AuthError(f"salesforce auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("salesforce record not found")
    if resp.status_code == 429:
        # Salesforce sometimes returns Retry-After; honour it when present.
        retry = resp.headers.get("Retry-After")
        try:
            after = float(retry) if retry is not None else None
        except ValueError:
            after = None
        raise RateLimitedError(
            "salesforce rate limit hit",
            retry_after_seconds=after,
        )
    if 500 <= resp.status_code < 600:
        raise TransientTargetError(
            f"salesforce upstream {resp.status_code}"
        )
    # 4xx that isn't auth/notfound/ratelimit is a caller bug — Terminal.
    raise TerminalError(
        f"salesforce rejected the request: HTTP {resp.status_code}"
    )


def _guard_poison(record: dict[str, Any]) -> None:
    """Trip TerminalError on records marked as poison.

    The runtime's executor catches ``TerminalError`` and routes the
    request to the DLQ. This is the affordance the e2e test uses to
    drive a controlled poison-record scenario.
    """
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('Id', '<unknown>')!r}"
        )


__all__ = [
    "HTTPClient",
    "HTTPResponse",
    "POISON_MARKER",
    "SalesforceOrdersConnector",
]