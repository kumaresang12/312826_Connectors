"""ConfluenceConnector — 9-method canonical contract impl (batch/knowledge lane).

Design notes
------------

* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol, so
  unit tests inject a fake and never touch Atlassian. The ``_HttpxClient``
  fallback is only used when the runtime hasn't wired an alternative.
* **Auth is Confluence Cloud Basic auth** (email + API token). The Vault-held
  ``api_token`` is resolved at run time and combined with the configured
  ``email`` into an ``Authorization: Basic base64(email:token)`` header on every
  request. (Atlassian's recommended machine-auth for Cloud; Data Center PATs
  fit the same header shape via a bearer, left as a later enrichment.)
* ``sync_pages`` is the primary batch lane and the Enterprise Memory ingestion
  driver: it walks the Confluence **v2 pages API** with cursor pagination
  (``_links.next``) and emits one *normalized* record per page (flat fields so
  the ingestion adapter can key the delta on ``updated_at`` and upsert by
  ``id``). Body is requested in ``storage`` format (XHTML) for text extraction.
* ``list_spaces`` and ``get_page`` are on-demand read tools.
* HTTP status codes map onto the SDK error taxonomy (ADR-0003) so the runtime
  retries throttling/5xx and DLQs auth/not-found.
* ``POISON_MARKER`` in an emitted record trips ``TerminalError`` — the same DLQ
  e2e affordance the other reference connectors use.
"""

from __future__ import annotations

import base64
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

DEFAULT_PAGE_SIZE = 50
#: Confluence v2 caps ``limit`` at 250 on the pages/spaces collections.
MAX_PAGE_SIZE = 250
DEFAULT_BODY_FORMAT = "storage"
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


class ConfluenceConnector(ConnectorPlugin):
    """Atlassian Confluence Cloud connector (Basic auth, knowledge lane)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        # http is None by default; the runtime instantiates the plugin via
        # the zero-arg constructor. Tests inject a fake.
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="confluence",
            version="0.1.0",
            display_name="Confluence",
            description=(
                "Atlassian Confluence Cloud knowledge connector. sync_pages "
                "walks the v2 pages API with cursor pagination and normalizes "
                "each page into a flat record (the Enterprise Memory ingestion "
                "lane, keyed on updated_at / id); list_spaces and get_page are "
                "on-demand read tools. Auth is Confluence Cloud Basic "
                "(email + API token)."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description=(
                            "Confluence Cloud site base URL WITHOUT the /wiki "
                            "suffix, e.g. https://your-domain.atlassian.net."
                        ),
                    ),
                    ConfigField(
                        name="email",
                        type="string",
                        required=True,
                        description=(
                            "Atlassian account email paired with the API token "
                            "for Basic auth."
                        ),
                    ),
                    ConfigField(
                        name="space_id",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "Optional space id to scope sync_pages/list to a "
                            "single space. Empty ⇒ all readable spaces."
                        ),
                    ),
                    ConfigField(
                        name="body_format",
                        type="string",
                        required=False,
                        default=DEFAULT_BODY_FORMAT,
                        description=(
                            "Page body format requested from the v2 API: "
                            "'storage' (XHTML, default) or 'atlas_doc_format'."
                        ),
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per page (limit, 1..250).",
                    ),
                    ConfigField(
                        name="api_token",
                        type="secret",
                        required=True,
                        description="Confluence Cloud API token (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="sync_pages",
                    display_name="Sync pages",
                    description=(
                        "Cursor-paginated walk of Confluence pages, emitting one "
                        "normalized record per page. The batch ingestion lane; "
                        "the adapter keys the delta on updated_at and upserts by "
                        "id."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_spaces",
                    display_name="List spaces",
                    description=(
                        "Enumerate Confluence spaces, following the v2 API's "
                        "_links.next cursor pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_page",
                    display_name="Get one page",
                    description=(
                        "Fetch a single page's metadata + body by id from the "
                        "v2 pages API."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            # Workstream C: expose a Confluence space (or the whole site) as an
            # Enterprise Memory corpus. sync_pages pages the v2 API; the
            # ingestion adapter keys the delta on each page's monotonic
            # ``updated_at`` and upserts by ``id``. Body is the storage-format
            # XHTML, parsed downstream into chunks.
            ingestion=(
                IngestionSpec(
                    corpus="pages",
                    capability="sync_pages",
                    cursor_field="updated_at",
                    doc_id_field="id",
                    body_field="body",
                    body_mime="text/html",
                    acl_field=None,
                    sensitivity_default=DataClass.INTERNAL,
                    citation=CitationSpec(
                        url="url",
                        title="title",
                        updated_at="updated_at",
                    ),
                ),
            ),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        base_url = config.values.get("base_url")
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ConfigError("base_url must be an https URL")
        email = config.values.get("email")
        if not isinstance(email, str) or "@" not in email:
            raise ConfigError("email is required (Atlassian account email)")
        body_format = config.values.get("body_format", DEFAULT_BODY_FORMAT)
        if body_format not in ("storage", "atlas_doc_format", "view"):
            raise ConfigError(
                "body_format must be one of storage|atlas_doc_format|view"
            )
        page_size = config.values.get("page_size", DEFAULT_PAGE_SIZE)
        try:
            ps = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ConfigError("page_size must be an integer") from exc
        if not (1 <= ps <= MAX_PAGE_SIZE):
            raise ConfigError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if "api_token" not in config.secret_refs:
            raise ConfigError("api_token secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        space_id = str(config.values.get("space_id", ""))
        return {
            "base_url": str(config.values.get("base_url", "")),
            "space_id": space_id,
            "objects": [
                {
                    "name": "Space",
                    "capabilities": ["list_spaces"],
                    "id_field": "id",
                    "cursor_field": None,
                },
                {
                    "name": "Page",
                    "space_id": space_id,
                    "capabilities": ["sync_pages", "get_page"],
                    "id_field": "id",
                    "cursor_field": "updated_at",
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
        if capability == "sync_pages":
            space_id = str(input.get("space_id", config.values.get("space_id", "")) or "")
            scope = space_id or "all"
            max_events = input.get("max_events")
            return ExecutionPlan(
                plan_id=f"conf-pages-{scope}",
                capability=capability,
                partitions=(PlanPartition(key=f"pages/{scope}", bounds={}),),
                batch_size=page_size,
                hints={
                    "space_id": space_id,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": True,
                },
            )
        if capability == "list_spaces":
            max_events = input.get("max_events")
            return ExecutionPlan(
                plan_id="conf-spaces-all",
                capability=capability,
                partitions=(PlanPartition(key="spaces/all", bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )
        if capability == "get_page":
            page_id = input.get("page_id")
            if not isinstance(page_id, str) or not page_id:
                raise ConfigError("get_page requires a non-empty 'page_id'")
            return ExecutionPlan(
                plan_id=f"conf-get-{page_id}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"page/{page_id}", bounds={"page_id": page_id}),
                ),
                hints={"page_id": page_id},
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        headers = await self._auth_headers(context, config)
        base_url = self._base_url(config)
        api = f"{base_url}/wiki/api/v2"
        body_format = str(config.values.get("body_format", DEFAULT_BODY_FORMAT))

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "sync_pages":
            async for rec in self._execute_sync_pages(
                plan, api, base_url, headers, body_format
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "list_spaces":
            async for rec in self._execute_list_spaces(plan, api, base_url, headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_page":
            page_id = plan.hints["page_id"]
            url = f"{api}/pages/{page_id}"
            resp = await self._http_client().get(
                url, headers=headers, params={"body-format": body_format}
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body or not body.get("id"):
                raise NotFoundError(f"confluence page {page_id} not found")
            rec = _normalize_page(body, base_url)
            _guard_poison(rec)
            yield rec
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"conf-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "pages/all"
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

    def _base_url(self, config: ConnectionConfig) -> str:
        return str(config.values["base_url"]).rstrip("/")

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

    async def _auth_headers(
        self, context: RunContext, config: ConnectionConfig
    ) -> dict[str, str]:
        api_token = await self._resolve_secret(context, config, "api_token")
        if not api_token:
            raise AuthError("api_token is required")
        email = str(config.values["email"])
        raw = f"{email}:{api_token}".encode()
        creds = base64.b64encode(raw).decode("ascii")
        return {
            "Accept": "application/json",
            "Authorization": f"Basic {creds}",
        }

    async def _execute_sync_pages(
        self,
        plan: ExecutionPlan,
        api: str,
        base_url: str,
        headers: dict[str, str],
        body_format: str,
    ) -> AsyncIterator[dict[str, Any]]:
        space_id = str(plan.hints.get("space_id", "") or "")
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None

        params: dict[str, Any] = {"limit": page_size, "body-format": body_format}
        if space_id:
            params["space-id"] = space_id

        next_url: str | None = None
        first = True
        emitted = 0
        while True:
            if first:
                resp = await self._http_client().get(
                    f"{api}/pages", headers=headers, params=params
                )
                first = False
            else:
                assert next_url is not None
                resp = await self._http_client().get(next_url, headers=headers)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            results = body.get("results")
            items = results if isinstance(results, list) else []
            for item in items:
                if not isinstance(item, dict):
                    continue
                yield _normalize_page(item, base_url)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            next_url = _next_link(body, base_url)
            if not next_url:
                return

    async def _execute_list_spaces(
        self,
        plan: ExecutionPlan,
        api: str,
        base_url: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None

        next_url: str | None = None
        first = True
        emitted = 0
        while True:
            if first:
                resp = await self._http_client().get(
                    f"{api}/spaces", headers=headers, params={"limit": page_size}
                )
                first = False
            else:
                assert next_url is not None
                resp = await self._http_client().get(next_url, headers=headers)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            results = body.get("results")
            items = results if isinstance(results, list) else []
            for item in items:
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            next_url = _next_link(body, base_url)
            if not next_url:
                return


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _normalize_page(page: dict[str, Any], base_url: str) -> dict[str, Any]:
    """Flatten a v2 page object into the record shape the ingestion adapter reads.

    The v2 API nests the modified timestamp under ``version.createdAt`` and the
    HTML body under ``body.<format>.value``; the ingestion cursor/body/citation
    fields are flat, so we surface ``updated_at``, ``body`` and ``url`` at the
    top level while preserving the original nested fields for tool callers.
    """
    version = page.get("version") if isinstance(page.get("version"), dict) else {}
    updated_at = version.get("createdAt") or page.get("createdAt") or ""
    body_container = page.get("body") if isinstance(page.get("body"), dict) else {}
    body_html = ""
    for fmt in ("storage", "atlas_doc_format", "view"):
        section = body_container.get(fmt)
        if isinstance(section, dict) and section.get("value"):
            body_html = str(section["value"])
            break
    links = page.get("_links") if isinstance(page.get("_links"), dict) else {}
    webui = str(links.get("webui", "") or "")
    url = f"{base_url}/wiki{webui}" if webui else ""
    rec = dict(page)
    rec["updated_at"] = updated_at
    rec["body"] = body_html
    rec["url"] = url
    if POISON_MARKER in page:
        rec[POISON_MARKER] = page[POISON_MARKER]
    return rec


def _next_link(body: dict[str, Any], base_url: str) -> str | None:
    """Resolve the v2 ``_links.next`` relative path to an absolute URL.

    Confluence returns ``_links.next`` as a site-relative path
    (``/wiki/api/v2/pages?cursor=...``); join it onto the site origin.
    """
    links = body.get("_links") if isinstance(body.get("_links"), dict) else {}
    nxt = links.get("next")
    if not isinstance(nxt, str) or not nxt:
        return None
    if nxt.startswith("http://") or nxt.startswith("https://"):
        return nxt
    return f"{base_url}{nxt}"


def _classify_http(resp: HTTPResponse, *, context: str = "confluence") -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "confluence throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"confluence auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("confluence resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"confluence upstream {resp.status_code}")
    raise TerminalError(f"confluence rejected the request: HTTP {resp.status_code}")


def _retry_after(headers: dict[str, str]) -> float | None:
    retry = headers.get("Retry-After")
    if retry is not None:
        try:
            return float(retry)
        except ValueError:
            return None
    return None


def _guard_poison(record: dict[str, Any]) -> None:
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('id', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "ConfluenceConnector",
]
