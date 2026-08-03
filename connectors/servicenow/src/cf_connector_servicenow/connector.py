"""ServiceNowConnector — 9-method canonical contract impl (API-tool lane).

Design notes
------------

* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol,
  so unit tests inject a fake and never touch the network. The
  ``_HttpxClient`` fallback is only used when the runtime hasn't wired an
  alternative.
* **Auth is OAuth2 client-credentials** against ``{instance}/oauth_token.do``.
  The Vault-held ``client_secret`` (and, for the password grant, an
  optional ``password``) is resolved at run time; the connector performs
  the token exchange itself and sends ``Authorization: Bearer <token>``
  on every Table-API call. (This mirrors how the S3 connector performs
  its own STS assume rather than relying on a broker-minted credential —
  keeps the local dev loop self-contained.)
* Read tools use the **Table API** (``/api/now/table/{table}``) with
  offset pagination (``sysparm_offset`` + ``sysparm_limit``); a page
  shorter than the limit terminates the walk.
* The **write lane** (``create_incident``, ``update_incident``,
  ``create_change``) posts/patches the same Table API with a JSON body.
  It is the lane a pipeline's ``connection.write`` sink drives, so the
  capability ``input`` is deliberately **flat** — the sink's ``map``
  binds one ``{{source.field}}`` placeholder per target column, and a
  nested input would have nothing to bind to. Every write declares
  ``classification=WRITE`` and ``gate=HUMAN``; see the note on the
  capabilities themselves for why HUMAN rather than POLICY.
* ``sync_kb`` is the resumable batch lane: it filters on
  ``sys_updated_on`` greater than the persisted high-water mark, orders
  ascending, and checkpoints the max ``sys_updated_on`` per page — the
  postgres-cdc pattern applied to ServiceNow's Knowledge Base.
* ``ingest_events`` is the **inbound** lane (landscape row L2). It is the
  one capability the platform does not initiate against ServiceNow: the
  instance pushes incident changes and Event Management alerts through
  the client's in-region AWS ingress, and the runtime hands the received
  payloads to ``plan`` as ``input["events"]``. Because nothing is fetched,
  the lane needs **no outbound credentials** — ``execute`` deliberately
  skips the token exchange for it. See docs/connectors/servicenow-event-intake-design.md.
* HTTP status codes map onto the SDK error taxonomy (ADR-0003) so the
  runtime retries throttling/5xx and DLQs auth/not-found.
* ``POISON_MARKER`` in an emitted record trips ``TerminalError`` — the
  same DLQ e2e affordance the other reference connectors use.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from cf_core import (
    BlastRadius,
    Capability,
    CapabilityMode,
    CapabilityTrait,
    Checkpoint,
    CitationSpec,
    Classification,
    ConfigField,
    ConfigSchema,
    ConnectionConfig,
    ConnectorPackage,
    ExecutionPlan,
    Gate,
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

DEFAULT_PAGE_SIZE = 100
#: ServiceNow's practical ceiling for a single Table-API page.
MAX_PAGE_SIZE = 10000
DEFAULT_TABLE = "incident"
DEFAULT_GRANT_TYPE = "client_credentials"
#: Auth strategy the connector uses to authenticate Table-API calls.
#: ``oauth`` (default) performs an OAuth2 token exchange and sends a Bearer
#: token; ``basic`` sends HTTP Basic auth (username + Vault password) directly
#: — the path personal developer instances accept out of the box.
DEFAULT_AUTH_MODE = "oauth"
_AUTH_MODES = ("oauth", "basic")
#: HTTP 5xx range treated as transient upstream failures.
_HTTP_SERVER_ERROR_MIN = 500
_HTTP_SERVER_ERROR_MAX = 600

#: Capability -> ServiceNow table for the list-family tools.
_LIST_TABLES = {
    "list_incidents": "incident",
    "list_changes": "change_request",
}
#: The KB table the resumable sync lane reads.
_KB_TABLE = "kb_knowledge"

#: Capability -> ServiceNow table for the write lane. ``create_*`` POST a
#: new row, ``update_*`` PATCH an existing one by ``sys_id``.
_CREATE_TABLES = {
    "create_incident": "incident",
    "create_change": "change_request",
}
_UPDATE_TABLES = {
    "update_incident": "incident",
}
#: A create with no summary produces a blank row somebody has to triage,
#: so the lane refuses rather than writes one. Per create capability.
_REQUIRED_CREATE_FIELDS = {
    "create_incident": ("short_description",),
    "create_change": ("short_description",),
}
#: Input keys the write lane consumes itself rather than sending as
#: columns. ``sys_id`` addresses the row being patched; ServiceNow will
#: not accept it as a settable column on a create either. The poison
#: marker is a platform affordance, so it is stripped whatever its value —
#: ``True`` aborts the write, anything else must not become a column.
_WRITE_RESERVED_KEYS = ("sys_id", POISON_MARKER)
#: Column values the Table API accepts. A pipeline ``map`` binding a
#: nested object would otherwise be stringified into the field silently.
_SCALAR_TYPES = (str, int, float, bool)

#: Source tables accepted on the inbound event lane, and the normalised
#: ``event_kind`` each maps to. The landscape row (L2) scopes intake to
#: "incident/alert created", which is two different ServiceNow subsystems:
#: a Business Rule on the ``incident`` table, and Event Management alerts.
_EVENT_KIND_BY_TABLE = {
    "incident": "incident",
    "em_alert": "alert",
}
DEFAULT_EVENT_TABLES = tuple(_EVENT_KIND_BY_TABLE)
#: ServiceNow serialises datetimes as UTC ``YYYY-MM-DD HH:MM:SS``.
_SNOW_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"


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
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse: ...

    async def patch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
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
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, headers=headers, data=data, json=json)
            return _to_response(resp)

    async def patch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.patch(url, headers=headers, json=json)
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


class ServiceNowConnector(ConnectorPlugin):
    """ServiceNow Table + Knowledge API connector (OAuth2, read lane)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        # http is None by default; the runtime instantiates the plugin
        # via the zero-arg constructor. Tests inject a fake.
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="servicenow",
            version="0.4.0",
            display_name="ServiceNow",
            description=(
                "ITSM/CMDB/Knowledge connector for ServiceNow. Reads via the "
                "Table API (list_incidents, list_changes, get_record) and syncs "
                "the Knowledge Base incrementally (sync_kb, resumable on "
                "sys_updated_on). Writes back through the same Table API "
                "(create_incident, update_incident, create_change), each "
                "classified WRITE behind a human gate. Accepts inbound "
                "incident and Event Management alert events pushed from the "
                "instance (ingest_events). Auth is either OAuth2 "
                "(client-credentials / password) or HTTP Basic (username + "
                "password) for developer instances — select with auth_mode."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="instance_url",
                        type="string",
                        required=True,
                        description=(
                            "ServiceNow instance base URL, e.g. "
                            "https://dev12345.service-now.com."
                        ),
                    ),
                    ConfigField(
                        name="auth_mode",
                        type="string",
                        required=False,
                        default=DEFAULT_AUTH_MODE,
                        description=(
                            "Authentication strategy: 'oauth' (default, OAuth2 "
                            "token exchange) or 'basic' (HTTP Basic with "
                            "username + password secret — for developer "
                            "instances)."
                        ),
                    ),
                    ConfigField(
                        name="token_url",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "OAuth token endpoint. Empty ⇒ "
                            "{instance_url}/oauth_token.do."
                        ),
                    ),
                    ConfigField(
                        name="grant_type",
                        type="string",
                        required=False,
                        default=DEFAULT_GRANT_TYPE,
                        description=(
                            "OAuth grant: 'client_credentials' (default) or "
                            "'password' (requires username + password secret). "
                            "Ignored when auth_mode=basic."
                        ),
                    ),
                    ConfigField(
                        name="client_id",
                        type="string",
                        required=False,
                        default="",
                        description="OAuth application client id (oauth mode).",
                    ),
                    ConfigField(
                        name="username",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "User for the password grant or for basic auth."
                        ),
                    ),
                    ConfigField(
                        name="default_table",
                        type="string",
                        required=False,
                        default=DEFAULT_TABLE,
                        description="Default table for get_record when unset.",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Records requested per Table-API page.",
                    ),
                    ConfigField(
                        name="event_tables",
                        type="array",
                        required=False,
                        default=list(DEFAULT_EVENT_TABLES),
                        description=(
                            "Source tables accepted on the inbound ingest_events "
                            "lane. Defaults to incident + em_alert; events from "
                            "any other table are dropped rather than trusted."
                        ),
                    ),
                    ConfigField(
                        name="client_secret",
                        type="secret",
                        required=False,
                        description=(
                            "OAuth client secret (Vault KV). Required for "
                            "auth_mode=oauth."
                        ),
                        auth_profile="api_key",
                    ),
                    ConfigField(
                        name="password",
                        type="secret",
                        required=False,
                        description=(
                            "User password (Vault KV). Required for "
                            "auth_mode=basic and for grant_type=password."
                        ),
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_incidents",
                    display_name="List incidents",
                    description=(
                        "Page the incident table (offset pagination). Honours "
                        "an optional ServiceNow encoded query + max_events."
                    ),
                    mode=CapabilityMode.BATCH,
                    classification=Classification.READ,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="list_changes",
                    display_name="List change requests",
                    description=(
                        "Page the change_request table (offset pagination). "
                        "Honours an optional encoded query + max_events."
                    ),
                    mode=CapabilityMode.BATCH,
                    classification=Classification.READ,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_record",
                    display_name="Get one record",
                    description=(
                        "Fetch a single record by sys_id from a given table "
                        "(defaults to the configured default_table)."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    classification=Classification.READ,
                    traits=frozenset(),
                ),
                Capability(
                    name="sync_kb",
                    display_name="Sync knowledge base (incremental)",
                    description=(
                        "Resumable KB sync: emits kb_knowledge articles with "
                        "sys_updated_on after the persisted watermark and "
                        "checkpoints per page. The batch ingestion lane."
                    ),
                    mode=CapabilityMode.BATCH,
                    classification=Classification.READ,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                # The write lane. ``gate=HUMAN`` on all three rather than
                # POLICY: HUMAN and JIT are the only values any built
                # enforcement point reads today (the pipeline write sink's
                # approval gate), so POLICY would mean "ungated" until the
                # OPA path and the runtime GateResolver are wired.
                Capability(
                    name="create_incident",
                    display_name="Create an incident",
                    description=(
                        "Open a new incident. Input is a flat map of "
                        "incident columns (short_description is required; "
                        "urgency, impact, caller_id, assignment_group, "
                        "correlation_id are the usual others) and is sent as "
                        "the Table-API POST body. Emits the created record."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    classification=Classification.WRITE,
                    gate=Gate.HUMAN,
                    blast_radius=BlastRadius.LOW,
                    traits=frozenset(),
                ),
                Capability(
                    name="update_incident",
                    display_name="Update an incident",
                    description=(
                        "Patch columns on an existing incident. Input is a "
                        "flat map carrying the target 'sys_id' plus at least "
                        "one column to change; every other key is sent as a "
                        "column. Emits the updated record."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    classification=Classification.WRITE,
                    gate=Gate.HUMAN,
                    # Overwrites fields a human may own, unlike a create.
                    blast_radius=BlastRadius.MEDIUM,
                    traits=frozenset(),
                ),
                Capability(
                    name="create_change",
                    display_name="Create a change request",
                    description=(
                        "Raise a new change request. Input is a flat map of "
                        "change_request columns (short_description is "
                        "required; type, risk, category, assignment_group, "
                        "correlation_id are the usual others) and is sent as "
                        "the Table-API POST body. Emits the created record."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    classification=Classification.WRITE,
                    gate=Gate.HUMAN,
                    # A change enters an approval workflow others act on.
                    blast_radius=BlastRadius.MEDIUM,
                    traits=frozenset(),
                ),
                Capability(
                    name="ingest_events",
                    display_name="Ingest instance events",
                    description=(
                        "Inbound lane: normalises incident changes and Event "
                        "Management alerts pushed from the instance into a "
                        "common event shape. Payloads arrive via the client's "
                        "in-region AWS ingress, so this lane calls nothing and "
                        "needs no outbound credentials."
                    ),
                    mode=CapabilityMode.WEBHOOK,
                    classification=Classification.EVENT,
                    traits=frozenset(),
                ),
            ),
            # Phase 13 / Workstream C: expose the Knowledge Base as an
            # Enterprise Memory corpus. The ingestion service drives `sync_kb`
            # page-by-page (workflow id ingest.{tenant}.servicenow.kb_knowledge),
            # parsing the HTML `text` body, keying delta on `sys_updated_on`,
            # and scoping visibility by the article's knowledge base.
            ingestion=(
                IngestionSpec(
                    corpus="kb_knowledge",
                    capability="sync_kb",
                    cursor_field="sys_updated_on",
                    doc_id_field="sys_id",
                    body_field="text",
                    body_mime="text/html",
                    acl_field="kb_knowledge_base",
                    sensitivity_default=DataClass.INTERNAL,
                    citation=CitationSpec(
                        url="url",
                        title="short_description",
                        updated_at="sys_updated_on",
                    ),
                ),
            ),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        instance = config.values.get("instance_url")
        if not isinstance(instance, str) or not instance.startswith("https://"):
            raise ConfigError("instance_url must be an https URL")
        auth_mode = str(config.values.get("auth_mode", DEFAULT_AUTH_MODE))
        if auth_mode not in _AUTH_MODES:
            raise ConfigError("auth_mode must be 'oauth' or 'basic'")
        page_size = config.values.get("page_size", DEFAULT_PAGE_SIZE)
        try:
            ps = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ConfigError("page_size must be an integer") from exc
        if not (1 <= ps <= MAX_PAGE_SIZE):
            raise ConfigError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")

        _validate_event_tables(config.values.get("event_tables"))

        if auth_mode == "basic":
            username = config.values.get("username")
            if not isinstance(username, str) or not username:
                raise ConfigError("username is required for auth_mode=basic")
            if "password" not in config.secret_refs:
                raise ConfigError("password secret ref is required for auth_mode=basic")
            return

        # auth_mode == "oauth"
        client_id = config.values.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise ConfigError("client_id is required for auth_mode=oauth")
        grant = str(config.values.get("grant_type", DEFAULT_GRANT_TYPE))
        if grant not in ("client_credentials", "password"):
            raise ConfigError("grant_type must be client_credentials or password")
        if "client_secret" not in config.secret_refs:
            raise ConfigError("client_secret secret ref is required")
        if grant == "password" and "password" not in config.secret_refs:
            raise ConfigError("password secret ref is required for the password grant")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        instance = str(config.values.get("instance_url", ""))
        return {
            "instance": instance,
            "objects": [
                {
                    "name": "Incident",
                    "table": "incident",
                    "capabilities": [
                        "list_incidents",
                        "get_record",
                        "create_incident",
                        "update_incident",
                    ],
                    "id_field": "sys_id",
                    "cursor_field": "sys_updated_on",
                },
                {
                    "name": "ChangeRequest",
                    "table": "change_request",
                    "capabilities": ["list_changes", "get_record", "create_change"],
                    "id_field": "sys_id",
                    "cursor_field": "sys_updated_on",
                },
                {
                    "name": "KnowledgeArticle",
                    "table": "kb_knowledge",
                    "capabilities": ["sync_kb", "get_record"],
                    "id_field": "sys_id",
                    "cursor_field": "sys_updated_on",
                },
                {
                    "name": "InboundEvent",
                    "table": ",".join(_allowed_event_tables(config)),
                    "capabilities": ["ingest_events"],
                    "id_field": "event_id",
                    "cursor_field": "occurred_at",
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
        if capability in _LIST_TABLES:
            table = _LIST_TABLES[capability]
            query = str(input.get("query", ""))
            max_events = input.get("max_events")
            return ExecutionPlan(
                plan_id=f"snow-{table}-{query or 'all'}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"{table}/all", bounds={"query": query}),
                ),
                batch_size=page_size,
                hints={
                    "table": table,
                    "query": query,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": False,
                },
            )
        if capability == "sync_kb":
            max_events = input.get("max_events")
            return ExecutionPlan(
                plan_id=f"snow-sync-{_KB_TABLE}",
                capability=capability,
                partitions=(
                    PlanPartition(key=f"{_KB_TABLE}/all", bounds={}),
                ),
                batch_size=page_size,
                hints={
                    "table": _KB_TABLE,
                    "page_size": page_size,
                    "max_events": max_events,
                    "resumable": True,
                },
            )
        if capability == "ingest_events":
            return _plan_ingest_events(config, capability, input)
        if capability in _CREATE_TABLES or capability in _UPDATE_TABLES:
            return _plan_write(capability, input)
        if capability == "get_record":
            sys_id = input.get("sys_id")
            if not isinstance(sys_id, str) or not sys_id:
                raise ConfigError("get_record requires a non-empty 'sys_id'")
            table = str(
                input.get("table", config.values.get("default_table", DEFAULT_TABLE))
            )
            return ExecutionPlan(
                plan_id=f"snow-get-{table}-{sys_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"{table}/{sys_id}",
                        bounds={"table": table, "sys_id": sys_id},
                    ),
                ),
                hints={"table": table, "sys_id": sys_id},
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        # The inbound lane is served entirely from the plan: the payload
        # already arrived from the instance. Resolving OAuth credentials
        # here would make event intake fail for a reason that has nothing
        # to do with the event, so the branch sits above the auth call.
        if plan.capability == "ingest_events":
            for raw in plan.partitions[0].bounds.get("events", ()):
                if not isinstance(raw, dict):
                    continue
                _guard_poison(raw)
                yield _normalise_event(raw)
            return

        headers = await self._auth_headers(context, config)
        headers["Accept"] = "application/json"
        base = self._base(config)

        if plan.capability in _LIST_TABLES or plan.capability == "sync_kb":
            async for rec in self._execute_list(context, plan, base, headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_record":
            table = plan.hints["table"]
            sys_id = plan.hints["sys_id"]
            url = f"{base}/api/now/table/{table}/{sys_id}"
            resp = await self._http_client().get(url, headers=headers)
            _classify_http(resp)
            result = resp.body.get("result") if isinstance(resp.body, dict) else None
            if not isinstance(result, dict) or not result:
                raise NotFoundError(f"servicenow record {table}/{sys_id} not found")
            _guard_poison(result)
            yield result
            return

        if plan.capability in _CREATE_TABLES or plan.capability in _UPDATE_TABLES:
            yield await self._execute_write(plan, base, headers)
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"snow-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", f"{_KB_TABLE}/all"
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

    def _base(self, config: ConnectionConfig) -> str:
        base = str(config.values.get("instance_url", ""))
        return base.rstrip("/")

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
        """Return the ``Authorization`` header for the configured auth mode.

        ``basic`` mode base64-encodes ``username:password`` (the developer-
        instance path); ``oauth`` mode performs the token exchange and sends a
        Bearer token.
        """
        auth_mode = str(config.values.get("auth_mode", DEFAULT_AUTH_MODE))
        if auth_mode == "basic":
            username = str(config.values.get("username", ""))
            password = await self._resolve_secret(context, config, "password")
            if not username or not password:
                raise AuthError("username + password required for auth_mode=basic")
            raw = f"{username}:{password}".encode()
            return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}
        token = await self._access_token(context, config)
        return {"Authorization": f"Bearer {token}"}

    async def _access_token(
        self, context: RunContext, config: ConnectionConfig
    ) -> str:
        client_secret = await self._resolve_secret(context, config, "client_secret")
        if not client_secret:
            raise AuthError("client_secret is required")
        grant = str(config.values.get("grant_type", DEFAULT_GRANT_TYPE))
        client_id = str(config.values["client_id"])
        token_url = _clean(config.values.get("token_url")) or (
            f"{self._base(config)}/oauth_token.do"
        )
        data: dict[str, Any] = {
            "grant_type": grant,
            "client_id": client_id,
            "client_secret": client_secret,
        }
        if grant == "password":
            username = str(config.values.get("username", ""))
            password = await self._resolve_secret(context, config, "password")
            if not username or not password:
                raise AuthError("username + password required for the password grant")
            data["username"] = username
            data["password"] = password

        resp = await self._http_client().post(
            token_url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=data,
        )
        _classify_http(resp, context="token")
        token = resp.body.get("access_token") if isinstance(resp.body, dict) else None
        if not isinstance(token, str) or not token:
            raise AuthError("servicenow token endpoint returned no access_token")
        return token

    async def _execute_write(
        self,
        plan: ExecutionPlan,
        base: str,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        """POST or PATCH one Table-API row and return what came back.

        Returns the record rather than yielding it so the single side
        effect is impossible to drive twice by re-iterating the
        generator.
        """
        table = str(plan.hints["table"])
        body = dict(plan.hints["body"])
        sys_id = plan.hints.get("sys_id")
        write_headers = {**headers, "Content-Type": "application/json"}
        client = self._http_client()

        if sys_id is None:
            url = f"{base}/api/now/table/{table}"
            resp = await client.post(url, headers=write_headers, json=body)
        else:
            url = f"{base}/api/now/table/{table}/{sys_id}"
            resp = await client.patch(url, headers=write_headers, json=body)

        _classify_http(resp, context="write")
        result = resp.body.get("result") if isinstance(resp.body, dict) else None
        if not isinstance(result, dict) or not result:
            # The status said the write landed but nothing describes what
            # landed, so the caller has no sys_id to reconcile against.
            # Reporting success here would strand an orphan row.
            raise TerminalError(
                f"servicenow {plan.capability} returned no record for {table}"
            )
        _guard_poison(result)
        return result

    async def _execute_list(
        self,
        context: RunContext,
        plan: ExecutionPlan,
        base: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        table = str(plan.hints["table"])
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None
        resumable = bool(plan.hints.get("resumable"))
        query = str(plan.hints.get("query", ""))
        partition_key = plan.partitions[0].key
        url = f"{base}/api/now/table/{table}"

        watermark: str | None = None
        base_sequence = 0
        if resumable and context.checkpoint is not None:
            latest = await context.checkpoint.load(
                plan_id=plan.plan_id, partition_key=partition_key
            )
            if latest is not None:
                base_sequence = latest.sequence
                watermark = _decode_token(latest.token).get("sys_updated_on")

        # Build the ServiceNow encoded query. The KB sync lane orders by
        # sys_updated_on ascending and filters strictly greater than the
        # watermark so a resumed run never re-emits the boundary record.
        encoded = _build_query(resumable=resumable, watermark=watermark, extra=query)

        emitted = 0
        max_updated = watermark
        offset = 0
        page_index = 0
        while True:
            params: dict[str, Any] = {
                "sysparm_limit": page_size,
                "sysparm_offset": offset,
                "sysparm_display_value": "false",
                "sysparm_exclude_reference_link": "true",
            }
            if encoded:
                params["sysparm_query"] = encoded
            resp = await self._http_client().get(url, headers=headers, params=params)
            _classify_http(resp)
            result = resp.body.get("result") if isinstance(resp.body, dict) else None
            rows = result if isinstance(result, list) else []

            for row in rows:
                if not isinstance(row, dict):
                    continue
                updated = row.get("sys_updated_on")
                if isinstance(updated, str) and updated:
                    if max_updated is None or updated > max_updated:
                        max_updated = updated
                yield dict(row)
                emitted += 1
                if cap is not None and emitted >= cap:
                    break

            if resumable and context.checkpoint is not None:
                page_index += 1
                await context.checkpoint.persist(
                    Checkpoint(
                        plan_id=plan.plan_id,
                        partition_key=partition_key,
                        token=_encode_token(sys_updated_on=max_updated),
                        records_emitted=emitted,
                        created_at=datetime.now(UTC),
                        sequence=base_sequence + page_index,
                    )
                )

            if cap is not None and emitted >= cap:
                return
            # A short page means we've reached the end of the table.
            if len(rows) < page_size:
                return
            offset += page_size


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _validate_event_tables(raw: Any) -> None:
    """Reject an ``event_tables`` override that names a table we can't map."""
    if raw is None:
        return
    if not isinstance(raw, (list, tuple)) or not all(
        isinstance(t, str) and t for t in raw
    ):
        raise ConfigError("event_tables must be a list of non-empty strings")
    unknown = [t for t in raw if t not in _EVENT_KIND_BY_TABLE]
    if unknown:
        raise ConfigError(
            f"event_tables may only contain {sorted(_EVENT_KIND_BY_TABLE)}; "
            f"got {unknown}"
        )


def _allowed_event_tables(config: ConnectionConfig) -> tuple[str, ...]:
    """Source tables this connection accepts inbound events from."""
    raw = config.values.get("event_tables")
    if isinstance(raw, (list, tuple)) and raw:
        allowed = tuple(str(t) for t in raw if str(t) in _EVENT_KIND_BY_TABLE)
        if allowed:
            return allowed
    return DEFAULT_EVENT_TABLES


def _coerce_events(input: dict[str, Any]) -> list[dict[str, Any]]:
    """Accept either a batch (``events``) or a single delivery (``body``).

    The runtime drains a queue and hands over a batch; a manual replay or
    a single-delivery edge sends one object. Supporting both keeps the
    capability callable from the console without a wrapper.
    """
    batch = input.get("events")
    if isinstance(batch, (list, tuple)):
        return [dict(e) for e in batch if isinstance(e, dict)]
    body = input.get("body")
    if isinstance(body, dict) and body:
        return [dict(body)]
    return []


def _event_table(raw: dict[str, Any]) -> str:
    """The source table, however the sender labelled it.

    A Business Rule sets ``table`` explicitly; a payload lifted straight
    off a record carries ``sys_class_name`` instead.
    """
    for key in ("table", "sys_class_name"):
        value = raw.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _event_id(raw: dict[str, Any]) -> str:
    """Deterministic id for one *version* of one record.

    ``sys_id`` alone would collapse every subsequent update of an
    incident into the first one; a random id would defeat the dedup it
    exists to serve, because a re-driven Business Rule mints a fresh one.
    Pairing the record with its update stamp is stable under retry and
    distinct under genuine change.
    """
    return ":".join(
        (
            _event_table(raw) or "unknown",
            str(raw.get("sys_id", "")),
            str(raw.get("sys_updated_on", "")),
        )
    )


def _iso_from_snow(value: Any) -> str:
    """Convert ServiceNow's ``YYYY-MM-DD HH:MM:SS`` (UTC) to ISO-8601."""
    if not isinstance(value, str) or not value.strip():
        return datetime.now(UTC).isoformat()
    text = value.strip()
    try:
        return (
            datetime.strptime(text, _SNOW_DATETIME_FORMAT)
            .replace(tzinfo=UTC)
            .isoformat()
        )
    except ValueError:
        # Already ISO, or a format this instance renders differently.
        # Pass it through rather than guess — the raw value is preserved
        # either way and a wrong coercion is worse than an odd string.
        return text


def _normalise_event(raw: dict[str, Any]) -> dict[str, Any]:
    """Fold an incident change or an alert into one event shape.

    The two sources describe severity differently — incidents carry
    ``priority``, Event Management alerts carry ``severity`` — so the
    normalised record exposes one ``severity`` field and keeps the whole
    original under ``raw`` for consumers that need the difference.
    """
    table = _event_table(raw)
    kind = _EVENT_KIND_BY_TABLE.get(table, "unknown")
    severity = raw.get("severity")
    if severity in (None, "") and kind == "incident":
        severity = raw.get("priority")
    return {
        "event_kind": kind,
        "event_id": _event_id(raw),
        "table": table,
        "sys_id": str(raw.get("sys_id", "")),
        "operation": str(raw.get("operation", "")) or "unknown",
        "occurred_at": _iso_from_snow(raw.get("sys_updated_on")),
        "number": raw.get("number"),
        "state": raw.get("state"),
        "severity": severity,
        "short_description": raw.get("short_description") or raw.get("description"),
        "raw": raw,
    }


def _plan_ingest_events(
    config: ConnectionConfig, capability: str, input: dict[str, Any]
) -> ExecutionPlan:
    """Build the inbound-event plan, dropping events from unlisted tables.

    Filtering rather than raising is deliberate. One unexpected table in a
    batch of a hundred should not fail the batch — that turns a single
    misconfigured Business Rule into a poison pill that dead-letters good
    events behind it. The drop count rides along in ``hints`` so the run
    result shows it instead of it vanishing.
    """
    events = _coerce_events(input)
    if not events:
        raise ConfigError(
            "ingest_events requires a non-empty 'events' list or 'body' object"
        )
    allowed = _allowed_event_tables(config)
    kept = [e for e in events if _event_table(e) in allowed]
    if not kept:
        raise ConfigError(
            f"no inbound event matched the accepted tables {list(allowed)}"
        )

    # Stable across retries of the same batch, and bounded well inside
    # the 128-char plan_id limit.
    digest = hashlib.sha256(
        "|".join(_event_id(e) for e in kept).encode()
    ).hexdigest()[:16]
    return ExecutionPlan(
        plan_id=f"snow-events-{digest}",
        capability=capability,
        partitions=(
            PlanPartition(
                key="events/inbound",
                bounds={"events": kept},
                estimated_records=len(kept),
            ),
        ),
        hints={
            "count": len(kept),
            "dropped": len(events) - len(kept),
            "resumable": False,
        },
    )


def _write_body(capability: str, input: dict[str, Any]) -> dict[str, Any]:
    """Split a flat write input into the Table-API column body.

    Reserved keys are removed (they address the row, they are not
    columns) and every remaining value must be a scalar. The scalar check
    is the guard against a pipeline ``map`` binding a whole nested object
    into a column: the Table API would accept the request and store the
    repr, so a silent success is the failure mode being prevented.
    """
    body: dict[str, Any] = {}
    for key, value in input.items():
        if key in _WRITE_RESERVED_KEYS:
            continue
        if value is None:
            # A mapped-but-absent field. Sending null would clear a column
            # the caller never meant to name.
            continue
        if not isinstance(value, _SCALAR_TYPES):
            raise ConfigError(
                f"{capability} field {key!r} must be a scalar, got "
                f"{type(value).__name__}"
            )
        body[key] = value
    return body


def _plan_write(capability: str, input: dict[str, Any]) -> ExecutionPlan:
    """Plan one Table-API write.

    Everything that can be refused is refused here rather than in
    ``execute``, because ``plan`` is the last point before the side
    effect: a bad payload caught at plan time costs nothing, and the same
    payload caught after the POST has already changed the instance.
    """
    # The poison affordance has to bite before the write, not after —
    # unlike the read lanes, where the marker only aborts an emission.
    _guard_poison(input)
    body = _write_body(capability, input)

    if capability in _CREATE_TABLES:
        table = _CREATE_TABLES[capability]
        missing = [
            f for f in _REQUIRED_CREATE_FIELDS[capability] if not body.get(f)
        ]
        if missing:
            raise ConfigError(
                f"{capability} requires a non-empty {', '.join(missing)}"
            )
        return ExecutionPlan(
            plan_id=f"snow-{capability}-{_body_digest(body)}",
            capability=capability,
            partitions=(
                PlanPartition(key=f"{table}/new", bounds={"table": table}),
            ),
            hints={"table": table, "body": body, "resumable": False},
        )

    table = _UPDATE_TABLES[capability]
    sys_id = input.get("sys_id")
    if not isinstance(sys_id, str) or not sys_id:
        raise ConfigError(f"{capability} requires a non-empty 'sys_id'")
    if not body:
        # A PATCH naming no column is a write that cannot change anything;
        # dispatching it would burn an approval on a no-op.
        raise ConfigError(f"{capability} requires at least one field to change")
    return ExecutionPlan(
        plan_id=f"snow-{capability}-{sys_id}",
        capability=capability,
        partitions=(
            PlanPartition(
                key=f"{table}/{sys_id}",
                bounds={"table": table, "sys_id": sys_id},
            ),
        ),
        hints={"table": table, "sys_id": sys_id, "body": body, "resumable": False},
    )


def _body_digest(body: dict[str, Any]) -> str:
    """Stable short digest of a write body, for the plan id.

    A create has no target id to name, so the payload identifies the plan.
    Sorted keys keep it stable across two renderings of the same mapping.
    """
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def _build_query(*, resumable: bool, watermark: str | None, extra: str) -> str:
    parts: list[str] = []
    if extra:
        parts.append(extra)
    if resumable:
        if watermark:
            parts.append(f"sys_updated_on>{watermark}")
        parts.append("ORDERBYsys_updated_on")
    return "^".join(parts)


def _classify_http(resp: HTTPResponse, *, context: str = "table") -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError("servicenow rate limit hit")
    if resp.status_code in (401, 403):
        raise AuthError(f"servicenow auth failed ({context}): HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("servicenow resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"servicenow upstream {resp.status_code}")
    raise TerminalError(f"servicenow rejected the request: HTTP {resp.status_code}")


def _encode_token(*, sys_updated_on: str | None) -> str:
    return json.dumps({"sys_updated_on": sys_updated_on})


def _decode_token(token: str) -> dict[str, Any]:
    if not token:
        return {}
    try:
        data = json.loads(token)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _clean(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _guard_poison(record: dict[str, Any]) -> None:
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('sys_id', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "ServiceNowConnector",
]
