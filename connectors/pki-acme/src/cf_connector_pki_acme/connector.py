"""PkiAcmeConnector — 9-method canonical contract impl (PKI lane).

Design notes
------------

* A **PKI / Certificate Authority** connector for certificate lifecycle over a
  CA management REST API (EJBCA / step-ca / Venafi / an ACME proxy) — the
  landscape's PKI row (R / Action). Reads enumerate/inspect issued certificates;
  actions request a new certificate (from a CSR) and renew an existing one.
* **Scope guardrail**: this connector never touches the CA's own root/issuing
  private keys (the landscape's "no root/CA key ops" rule). There is no
  revoke/key-management capability — only leaf request + renew.
* All HTTP I/O flows through the injectable :class:`HTTPClient` Protocol so unit
  tests inject a fake and never touch a CA. The ``_HttpxClient`` fallback is
  only used when the runtime hasn't wired an alternative.
* **Auth is an API key / token** presented via a configurable header (default
  ``Authorization: Bearer <key>``), Vault-backed.
* ``list_certificates`` is BATCH (paginates a flexible envelope);
  ``get_certificate`` is a single fetch. ``request_certificate`` and
  ``renew_certificate`` are the *action* lane.
* HTTP status codes map onto the SDK error taxonomy (ADR-0003).
* ``POISON_MARKER`` in an emitted record trips ``TerminalError``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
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
    RateLimitedError,
    RunContext,
    TerminalError,
    TransientTargetError,
)

POISON_MARKER = "__cf_poison__"
"""Records that contain this marker key trip TerminalError in ``execute``."""

DEFAULT_CERTS_PATH = "/certificates"
DEFAULT_KEY_HEADER = "Authorization"
DEFAULT_KEY_PREFIX = "Bearer "
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
_LIST_KEYS = ("data", "items", "results", "certificates", "certs")
_PEM_MARKER = "-----BEGIN CERTIFICATE REQUEST-----"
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
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, headers=headers, json=json)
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


class PkiAcmeConnector(ConnectorPlugin):
    """PKI / Certificate Authority connector (API key, read + request/renew)."""

    def __init__(self, *, http: HTTPClient | None = None) -> None:
        self._http = http
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="pki-acme",
            version="0.1.0",
            display_name="PKI / Certificate Authority",
            description=(
                "Certificate lifecycle over a CA management REST API (EJBCA / "
                "step-ca / Venafi / ACME proxy). list_certificates / "
                "get_certificate are the read side; request_certificate (from a "
                "CSR) and renew_certificate are the action lane. Never touches "
                "the CA's own root/issuing keys."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="base_url",
                        type="string",
                        required=True,
                        description="CA management API base URL.",
                    ),
                    ConfigField(
                        name="certificates_path",
                        type="string",
                        required=False,
                        default=DEFAULT_CERTS_PATH,
                        description="Path (relative to base_url) for certificate resources.",
                    ),
                    ConfigField(
                        name="api_key_header",
                        type="string",
                        required=False,
                        default=DEFAULT_KEY_HEADER,
                        description="Header the api_key is sent in.",
                    ),
                    ConfigField(
                        name="api_key_prefix",
                        type="string",
                        required=False,
                        default=DEFAULT_KEY_PREFIX,
                        description="Prefix prepended to the api_key value (e.g. 'Bearer ').",
                    ),
                    ConfigField(
                        name="page_size",
                        type="integer",
                        required=False,
                        default=DEFAULT_PAGE_SIZE,
                        description="Items requested per page (1..1000).",
                    ),
                    ConfigField(
                        name="api_key",
                        type="secret",
                        required=True,
                        description="CA API key / token (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_certificates",
                    display_name="List certificates",
                    description="Enumerate issued certificates, following pagination.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_certificate",
                    display_name="Get certificate",
                    description="Fetch a single certificate by id/serial.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="request_certificate",
                    display_name="Request certificate",
                    description=(
                        "Submit a CSR to issue a new certificate (the action "
                        "lane; a bounded side-effecting write)."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="renew_certificate",
                    display_name="Renew certificate",
                    description=(
                        "Renew an existing certificate by id (the action lane)."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            ingestion=(),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        base_url = config.values.get("base_url")
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ConfigError("base_url must be an https URL")
        page_size = config.values.get("page_size", DEFAULT_PAGE_SIZE)
        try:
            ps = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ConfigError("page_size must be an integer") from exc
        if not (1 <= ps <= MAX_PAGE_SIZE):
            raise ConfigError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if "api_key" not in config.secret_refs:
            raise ConfigError("api_key secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "base_url": str(config.values.get("base_url", "")),
            "objects": [
                {
                    "name": "Certificate",
                    "capabilities": [
                        "list_certificates",
                        "get_certificate",
                        "request_certificate",
                        "renew_certificate",
                    ],
                    "id_field": "id",
                    "cursor_field": None,
                }
            ],
        }

    # ---------------- 4. plan ----------------

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        if capability == "list_certificates":
            page_size = int(
                input.get("page_size", config.values.get("page_size", DEFAULT_PAGE_SIZE))
            )
            return ExecutionPlan(
                plan_id="pki-list-certs",
                capability=capability,
                partitions=(PlanPartition(key="certificates", bounds={}),),
                batch_size=page_size,
                hints={
                    "page_size": page_size,
                    "max_events": input.get("max_events"),
                    "status": input.get("status"),
                    "resumable": False,
                },
            )

        if capability == "get_certificate":
            cert_id = input.get("certificate_id")
            if not isinstance(cert_id, str) or not cert_id:
                raise ConfigError("get_certificate requires a non-empty 'certificate_id'")
            return ExecutionPlan(
                plan_id=f"pki-get-{cert_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"certificates/{cert_id}", bounds={"certificate_id": cert_id}
                    ),
                ),
                hints={"certificate_id": cert_id},
            )

        if capability == "request_certificate":
            csr = input.get("csr")
            if not isinstance(csr, str) or _PEM_MARKER not in csr:
                raise ConfigError(
                    "request_certificate requires a PEM 'csr' "
                    "(a CERTIFICATE REQUEST block)"
                )
            return ExecutionPlan(
                plan_id="pki-request",
                capability=capability,
                partitions=(PlanPartition(key="certificates/request", bounds={}),),
                hints={
                    "csr": csr,
                    "profile": input.get("profile"),
                    "validity_days": input.get("validity_days"),
                    "subject_alt_names": input.get("subject_alt_names", []),
                },
            )

        if capability == "renew_certificate":
            cert_id = input.get("certificate_id")
            if not isinstance(cert_id, str) or not cert_id:
                raise ConfigError("renew_certificate requires a non-empty 'certificate_id'")
            return ExecutionPlan(
                plan_id=f"pki-renew-{cert_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"certificates/{cert_id}/renew",
                        bounds={"certificate_id": cert_id},
                    ),
                ),
                hints={"certificate_id": cert_id, "validity_days": input.get("validity_days")},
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
        base = self._base_url(config)
        certs_path = str(config.values.get("certificates_path", DEFAULT_CERTS_PATH))

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_certificates":
            async for rec in self._paginate(plan, f"{base}{certs_path}", headers):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_certificate":
            cert_id = plan.hints["certificate_id"]
            resp = await self._http_client().get(
                f"{base}{certs_path}/{cert_id}", headers=headers
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            if not body:
                raise NotFoundError(f"certificate {cert_id} not found")
            _guard_poison(body)
            yield body
            return

        if plan.capability == "request_certificate":
            payload: dict[str, Any] = {"csr": plan.hints["csr"]}
            if plan.hints.get("profile"):
                payload["profile"] = plan.hints["profile"]
            if plan.hints.get("validity_days") is not None:
                payload["validity_days"] = plan.hints["validity_days"]
            if plan.hints.get("subject_alt_names"):
                payload["subject_alt_names"] = plan.hints["subject_alt_names"]
            resp = await self._http_client().post(
                f"{base}{certs_path}",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {"ok": True, "operation": "request", "certificate": body}
            return

        if plan.capability == "renew_certificate":
            cert_id = plan.hints["certificate_id"]
            payload = {}
            if plan.hints.get("validity_days") is not None:
                payload["validity_days"] = plan.hints["validity_days"]
            resp = await self._http_client().post(
                f"{base}{certs_path}/{cert_id}/renew",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
            )
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            yield {
                "ok": True,
                "operation": "renew",
                "certificate_id": cert_id,
                "certificate": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"pki-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "certificates"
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

    async def _auth_headers(
        self, context: RunContext, config: ConnectionConfig
    ) -> dict[str, str]:
        ref = config.secret_refs.get("api_key")
        if ref is None:
            raise AuthError("api_key secret ref is required")
        if context.secrets is None:
            raise AuthError("api_key secret_ref supplied but no resolver injected")
        api_key = await context.secrets.resolve(ref)
        if not isinstance(api_key, str) or not api_key:
            raise AuthError("resolved api_key was empty")
        header = str(config.values.get("api_key_header", DEFAULT_KEY_HEADER))
        prefix = str(config.values.get("api_key_prefix", DEFAULT_KEY_PREFIX))
        return {"Accept": "application/json", header: f"{prefix}{api_key}"}

    async def _paginate(
        self,
        plan: ExecutionPlan,
        url: str,
        headers: dict[str, str],
    ) -> AsyncIterator[dict[str, Any]]:
        page_size = int(plan.hints.get("page_size", DEFAULT_PAGE_SIZE) or DEFAULT_PAGE_SIZE)
        cap = _cap(plan.hints.get("max_events"))
        status = plan.hints.get("status")
        cursor: str | None = None
        emitted = 0
        while True:
            params: dict[str, Any] = {"page_size": page_size, "limit": page_size}
            if isinstance(status, str) and status:
                params["status"] = status
            if cursor:
                params["cursor"] = cursor
            resp = await self._http_client().get(url, headers=headers, params=params)
            _classify_http(resp)
            body = resp.body if isinstance(resp.body, dict) else {}
            items = _extract_list(body)
            for item in items:
                if not isinstance(item, dict):
                    continue
                yield dict(item)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            cursor = _next_cursor(body)
            if not cursor:
                return


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_list(body: dict[str, Any]) -> list[Any]:
    for key in _LIST_KEYS:
        value = body.get(key)
        if isinstance(value, list):
            return value
    return []


def _next_cursor(body: dict[str, Any]) -> str | None:
    for key in ("next_cursor", "next", "cursor"):
        value = body.get(key)
        if isinstance(value, str) and value:
            return value
    meta = body.get("meta")
    if isinstance(meta, dict):
        for key in ("next_cursor", "next", "cursor"):
            value = meta.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _classify_http(resp: HTTPResponse) -> None:
    """Map an HTTP response to the SDK error taxonomy (ADR-0003)."""
    if resp.status_code < 400:
        return
    if resp.status_code == 429:
        raise RateLimitedError(
            "pki throttled", retry_after_seconds=_retry_after(resp.headers)
        )
    if resp.status_code in (401, 403):
        raise AuthError(f"pki auth failed: HTTP {resp.status_code}")
    if resp.status_code == 404:
        raise NotFoundError("pki resource not found")
    if _HTTP_SERVER_ERROR_MIN <= resp.status_code < _HTTP_SERVER_ERROR_MAX:
        raise TransientTargetError(f"pki upstream {resp.status_code}")
    raise TerminalError(f"pki rejected the request: HTTP {resp.status_code}")


def _retry_after(headers: dict[str, str]) -> float | None:
    retry = headers.get("Retry-After") or headers.get("retry-after")
    if retry is not None:
        try:
            return float(retry)
        except ValueError:
            return None
    return None


def _cap(max_events: Any) -> int | None:
    return int(max_events) if isinstance(max_events, int) and max_events > 0 else None


def _guard_poison(record: dict[str, Any]) -> None:
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('id', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "HTTPClient",
    "HTTPResponse",
    "PkiAcmeConnector",
]
