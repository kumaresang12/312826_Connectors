"""SharePointConnector — 9-method canonical contract impl (batch/delta lane).

Design notes
------------

* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol,
  so unit tests inject a fake and never touch Microsoft Graph. The
  ``_HttpxClient`` fallback is only used when the runtime hasn't wired an
  alternative.
* **Auth is Microsoft Entra client-credentials.** The Vault-held
  ``client_secret`` is resolved at run time; the connector fetches an
  app-only token from ``{login}/{tenant_id}/oauth2/v2.0/token`` with the
  ``https://graph.microsoft.com/.default`` scope and sends
  ``Authorization: Bearer <token>`` on every Graph call. (Self-contained
  like the S3 connector's STS assume — keeps the local dev loop simple.)
* ``sync_documents`` is the primary batch lane: it drives a Graph **delta
  query** (``/drives/{id}/root/delta``) and persists the ``@odata.deltaLink``
  as the durable cursor. On resume it starts from that deltaLink and only
  sees changes since — exactly the pattern ``postgres-cdc`` proves with
  the replication slot, and what `docs/planning/top_priority.md` calls for.
* ``list_sites`` and ``get_item`` are on-demand read tools that follow
  Graph's ``@odata.nextLink`` body pagination.
* HTTP status codes map onto the SDK error taxonomy (ADR-0003) so the
  runtime retries throttling/5xx and DLQs auth/not-found.
* ``POISON_MARKER`` in an emitted record trips ``TerminalError`` — the
  same DLQ e2e affordance the other reference connectors use.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from cf_core import (
    Capability,
    CapabilityMode,
    CapabilityTrait,
    Checkpoint,
    CitationSpec,
    ConfigField,
    ConfigSchema,
    ConnectionConfig,
    ConnectorPackage,
    ExecutionPlan,
    HealthReport,
    HealthStatus,
    IngestionSpec,
    PlanPartition,
)
from cf_core.residency import DataClass
from cf_sdk import (
    AuthError,
    ConfigError,
    ConnectorPlugin,
    NotFoundError,
    RateLimitedError,
    RunContext,
    TerminalError,
    TransientTargetError,
)

POISON_MARKER = "__cf_poison__"
"""Records that contain this marker key trip TerminalError in ``execute``."""

DEFAULT_GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
DEFAULT_LOGIN_BASE_URL = "https://login.microsoftonline.com"
DEFAULT_GRAPH_SCOPE = "https://graph.microsoft.com/.default"
DEFAULT_PAGE_SIZE = 100
#: Graph caps ``$top`` on most collection endpoints well below this; we
#: clamp to a sane ceiling to keep pages bounded.
MAX_PAGE_SIZE = 999
#: HTTP 5xx range treated as transient upstream failures.
_HTTP_SERVER_ERROR_MIN = 500
_HTTP_SERVER_ERROR_MAX = 600


# ---------------------------------------------------------------------------
# Injectable HTTP transport
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HTTPResponse:
    """Minimal HTTP response shape the connector consumes."""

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

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
    ) -> HTTPResponse: ...


class _HttpxClient:
    """Fallback ``HTTPClient`` on top of ``httpx`` (lazy import)."""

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
            return _to_response(resp)

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, headers=headers, data=data)
            return _to_response(resp)


def _to_response(resp: Any) -> HTTPResponse:
    try:
        body: Any = resp.json() if resp.content else {}
    except Exception:
        body = {}
    return HTTPResponse(
        status_code=resp.status_code, body=body, headers=dict(resp.headers)
    )


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class SharePointConnector(ConnectorPlugin):
    """Microsoft SharePoint / Graph connector (Entra app-only, read lane)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        # http is None by default; the runtime instantiates the plugin
        # via the zero-arg constructor. Tests inject a fake.
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="sharepoint",
            version="0.1.0",
            display_name="SharePoint",
            description=(
                "Microsoft 365 document connector for SharePoint / OneDrive. "
                "sync_documents drives a Graph delta query and checkpoints the "
                "@odata.deltaLink as a durable cursor (the batch ingestion "
                "lane); list_sites and get_item are on-demand read tools. Auth "
                "is Entra client-credentials (application permissions)."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="tenant_id",
                        type="string",
                        required=True,
                        description=(
                            "Entra (Azure AD) tenant id — a GUID or a verified "
                            "domain, e.g. contoso.onmicrosoft.com."
                        ),
                    ),
                    ConfigField(
                        name="client_id",
                        type="string",
                        required=True,
                        description="Entra app registration (application) id.",
                    ),
                    ConfigField(
                        name="site_id",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "SharePoint site id to scope reads to. Used to "
                            "resolve the default drive when drive_id is unset."
                        ),
                    ),
                    ConfigField(
                        name="drive_id",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "Specific document library (drive) id for "
                            "sync_documents/get_item. One of drive_id or "
                            "site_id is required for those capabilities."
                        ),
                    ),
                    ConfigField(
                        name="graph_base_url",
                        type="string",
                        required=False,
                        default=DEFAULT_GRAPH_BASE_URL,
                        description="Microsoft Graph base URL.",
                    ),
                    ConfigField(
                        name="login_base_url",
                        type="string",
                        required=False,
                        default=DEFAULT_LOGIN_BASE_URL,
                        description="Entra login (token) base URL.",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per Graph page ($top).",
                    ),
                    ConfigField(
                        name="client_secret",
                        type="secret",
                        required=True,
                        description="Entra app client secret (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="sync_documents",
                    display_name="Sync documents (delta)",
                    description=(
                        "Resumable Graph delta sync over a drive: emits changed "
                        "driveItems and checkpoints the @odata.deltaLink as the "
                        "durable cursor. The batch ingestion lane."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_sites",
                    display_name="List sites",
                    description=(
                        "Search/enumerate SharePoint sites, following Graph's "
                        "@odata.nextLink pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_item",
                    display_name="Get one drive item",
                    description=(
                        "Fetch a single driveItem's metadata by id from the "
                        "configured (or supplied) drive."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            # Workstream C: expose a SharePoint document drive as an
            # Enterprise Memory corpus. sync_documents pages driveItems via a
            # Graph delta query; the ingestion adapter keys the delta on each
            # item's monotonic ``lastModifiedDateTime`` and upserts by ``id``.
            # Body extraction (downloading + parsing item content) and
            # per-item permission ACLs are a later enrichment — the listing is
            # metadata-first, so this registers the corpus and drives the
            # durable pipeline while richer content lands incrementally.
            ingestion=(
                IngestionSpec(
                    corpus="documents",
                    capability="sync_documents",
                    cursor_field="lastModifiedDateTime",
                    doc_id_field="id",
                    body_field="body",
                    body_mime="text/html",
                    acl_field=None,
                    sensitivity_default=DataClass.INTERNAL,
                    citation=CitationSpec(
                        url="webUrl",
                        title="name",
                        updated_at="lastModifiedDateTime",
                    ),
                ),
            ),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        tenant_id = config.values.get("tenant_id")
        if not isinstance(tenant_id, str) or not tenant_id:
            raise ConfigError("tenant_id is required")
        client_id = config.values.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise ConfigError("client_id is required")
        graph = config.values.get("graph_base_url", DEFAULT_GRAPH_BASE_URL)
        if not isinstance(graph, str) or not graph.startswith("https://"):
            raise ConfigError("graph_base_url must be an https URL")
        page_size = config.values.get("page_size", DEFAULT_PAGE_SIZE)
        try:
            ps = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ConfigError("page_size must be an integer") from exc
        if not (1 <= ps <= MAX_PAGE_SIZE):
            raise ConfigError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if "client_secret" not in config.secret_refs:
            raise ConfigError("client_secret secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        site_id = str(config.values.get("site_id", ""))
        drive_id = str(config.values.get("drive_id", ""))
        return {
            "site_id": site_id,
            "drive_id": drive_id,
            "objects": [
                {
                    "name": "Site",
                    "capabilities": ["list_sites"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "DriveItem",
                    "drive_id": drive_id,
                    "capabilities": ["sync_documents", "get_item"],
                    "id_field": "id",
                    "cursor_field": "@odata.deltaLink",
                },
            ],
        }

    # ---------------- 4. plan ----------------

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        page_size = int(
            input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
        )
        if capability == "sync_documents":
            drive_path = _drive_path(config, input)
            max_events = input.get("max_events")
            return ExecutionPlan(
                plan_id=f"sp-sync-{drive_path}",
                capability=capability,
                partitions=(PlanPartition(key=drive_path, bounds={}),),
                batch_size=page_size,
                hints={
                    "drive_path": drive_path,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": True,
                },
            )
        if capability == "list_sites":
            search = str(input.get("search", "*"))
            max_events = input.get("max_events")
            return ExecutionPlan(
                plan_id=f"sp-sites-{search}",
                capability=capability,
                partitions=(PlanPartition(key="sites/all", bounds={"search": search}),),
                batch_size=page_size,
                hints={
                    "search": search,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )
        if capability == "get_item":
            item_id = input.get("item_id")
            if not isinstance(item_id, str) or not item_id:
                raise ConfigError("get_item requires a non-empty 'item_id'")
            drive_path = _drive_path(config, input)
            return ExecutionPlan(
                plan_id=f"sp-get-{drive_path}-{item_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"{drive_path}/{item_id}",
                        bounds={"item_id": item_id},
                    ),
                ),
                hints={"drive_path": drive_path, "item_id": item_id},
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        token = await self._access_token(context, config)
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        base = self._graph_base(config)

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "sync_documents":
            async for rec in self._execute_delta(context, plan, base, headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_sites":
            async for rec in self._execute_list_sites(plan, base, headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_item":
            drive_path = plan.hints["drive_path"]
            item_id = plan.hints["item_id"]
            url = f"{base}/{drive_path}/items/{item_id}"
            resp = await self._http_client().get(url, headers=headers)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"sharepoint item {item_id} not found")
            _guard_poison(body)
            yield body
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"sp-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "drive"
        )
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
        return HealthReport(status=HealthStatus.HEALTHY, message="config valid")

    # ---------------- 8. upgrade / 9. teardown ----------------
    # Both use the ConnectorPlugin defaults.

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _http_client(self) -> HTTPClient:
        if self._http is not None:
            return self._http
        self._http = _HttpxClient()
        return self._http

    def _graph_base(self, config: ConnectionConfig) -> str:
        return str(config.values.get("graph_base_url", DEFAULT_GRAPH_BASE_URL)).rstrip(
            "/"
        )

    async def _resolve_secret(
        self, context: RunContext, config: ConnectionConfig, name: str
    ) -> str | None:
        ref = config.secret_refs.get(name)
        if ref is None:
            return None
        if context.secrets is None:
            raise AuthError(f"{name} secret_ref supplied but no resolver injected")
        value = await context.secrets.resolve(ref)
        if not isinstance(value, str) or not value:
            raise AuthError(f"resolved {name} was empty")
        return value

    async def _access_token(self, context: RunContext, config: ConnectionConfig) -> str:
        client_secret = await self._resolve_secret(context, config, "client_secret")
        if not client_secret:
            raise AuthError("client_secret is required")
        tenant_id = str(config.values["tenant_id"])
        client_id = str(config.values["client_id"])
        login = str(
            config.values.get("login_base_url", DEFAULT_LOGIN_BASE_URL)
        ).rstrip("/")
        token_url = f"{login}/{tenant_id}/oauth2/v2.0/token"
        resp = await self._http_client().post(
            token_url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": DEFAULT_GRAPH_SCOPE,
            },
        )
        _classify_http(resp, context="token")
        token = resp.body.get("access_token") if isinstance(resp.body, dict) else None
        if not isinstance(token, str) or not token:
            raise AuthError("entra token endpoint returned no access_token")
        return token

    async def _execute_delta(
        self,
        context: RunContext,
        plan: ExecutionPlan,
        base: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        drive_path = str(plan.hints["drive_path"])
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None
        partition_key = plan.partitions[0].key

        # Resume from the persisted deltaLink when present; otherwise begin
        # a fresh delta enumeration.
        delta_link: str | None = None
        base_sequence = 0
        if context.checkpoint is not None:
            latest = await context.checkpoint.load(
                plan_id=plan.plan_id, partition_key=partition_key
            )
            if latest is not None:
                base_sequence = latest.sequence
                delta_link = _decode_token(latest.token).get("delta_link")

        next_url: str | None = delta_link
        first = next_url is None
        emitted = 0
        page_index = 0
        while True:
            if first:
                url = f"{base}/{drive_path}/root/delta"
                resp = await self._http_client().get(
                    url, headers=headers, params={"$top": page_size}
                )
                first = False
            else:
                assert next_url is not None
                resp = await self._http_client().get(next_url, headers=headers)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            values = body.get("value")
            items = values if isinstance(values, list) else []

            for item in items:
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    break

            next_url = body.get("@odata.nextLink")
            new_delta = body.get("@odata.deltaLink")

            # Persist the deltaLink the moment Graph hands one back — that's
            # the durable cursor for the next incremental run.
            if new_delta and context.checkpoint is not None:
                page_index += 1
                await context.checkpoint.persist(
                    Checkpoint(
                        plan_id=plan.plan_id,
                        partition_key=partition_key,
                        token=_encode_token(delta_link=str(new_delta)),
                        records_emitted=emitted,
                        created_at=datetime.now(UTC),
                        sequence=base_sequence + page_index,
                    )
                )

            if cap is not None and emitted >= cap:
                return
            if not next_url:
                return

    async def _execute_list_sites(
        self,
        plan: ExecutionPlan,
        base: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        search = str(plan.hints.get("search", "*"))
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None

        next_url: str | None = None
        first = True
        emitted = 0
        while True:
            if first:
                resp = await self._http_client().get(
                    f"{base}/sites",
                    headers=headers,
                    params={"search": search, "$top": page_size},
                )
                first = False
            else:
                assert next_url is not None
                resp = await self._http_client().get(next_url, headers=headers)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            values = body.get("value")
            items = values if isinstance(values, list) else []
            for item in items:
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            next_url = body.get("@odata.nextLink")
            if not next_url:
                return


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _drive_path(config: ConnectionConfig, input: dict[str, Any]) -> str:
    """Resolve the Graph resource prefix that addresses the target drive.

    Prefers an explicit ``drive_id`` (``drives/{id}``); falls back to the
    site's default drive (``sites/{id}/drive``). Raises when neither is
    available since the drive-scoped capabilities can't proceed blind.
    """
    drive_id = str(input.get("drive_id", config.values.get("drive_id", "")) or "")
    if drive_id:
        return f"drives/{drive_id}"
    site_id = str(input.get("site_id", config.values.get("site_id", "")) or "")
    if site_id:
        return f"sites/{site_id}/drive"
    raise ConfigError("one of drive_id or site_id is required for this capability")


def _classify_http(resp: HTTPResponse, *, context: str = "graph") -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "graph throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"sharepoint auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("sharepoint resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"graph upstream {resp.status_code}")
    raise TerminalError(f"graph rejected the request: HTTP {resp.status_code}")


def _retry_after(headers: dict[str, str]) -> float | None:
    retry = headers.get("Retry-After")
    if retry is not None:
        try:
            return float(retry)
        except ValueError:
            return None
    return None


def _encode_token(*, delta_link: str | None) -> str:
    return json.dumps({"delta_link": delta_link})


def _decode_token(token: str) -> dict[str, Any]:
    if not token:
        return {}
    try:
        data = json.loads(token)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _guard_poison(record: dict[str, Any]) -> None:
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('id', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "SharePointConnector",
]
