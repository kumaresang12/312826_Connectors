"""EmailSmtpConnector — 9-method canonical contract impl (notification lane).

Design notes
------------

* Email is a **send-only** integration in the landscape (direction *W*), so
  this connector exposes exactly one *action* capability: ``send_email``
  (``REQUEST_RESPONSE``). There is no read side and no ingestion corpus.
* All SMTP I/O flows through the injectable :class:`SMTPTransport` Protocol so
  unit tests inject a fake and never open a socket. The ``_SmtplibTransport``
  fallback (stdlib ``smtplib`` on a worker thread) is used only when the
  runtime hasn't wired an alternative.
* **Auth is SMTP username + password**; the password is a Vault-backed secret
  resolved at run time. STARTTLS is the default; implicit TLS (SMTPS) is opt-in
  via ``use_ssl``.
* SMTP failures map onto the SDK error taxonomy (ADR-0003) in
  :func:`classify_smtp_error`: auth failures → ``AuthError``, 4xx / disconnects
  → ``TransientTargetError`` (runtime retries), 5xx refusals → ``TerminalError``
  (DLQ).
* ``POISON_MARKER`` in the recipient list trips ``TerminalError`` — the same DLQ
  e2e affordance the other reference connectors use.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from cf_core import (
    Capability,
    CapabilityMode,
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
    RunContext,
    TerminalError,
    TransientTargetError,
)

POISON_MARKER = "__cf_poison__"
"""A recipient equal to this marker trips TerminalError in ``execute``."""

DEFAULT_PORT = 587
DEFAULT_TIMEOUT_SECONDS = 30.0
_MIN_PORT = 1
_MAX_PORT = 65535
#: SMTP reply codes >= this are permanent failures (5xx); below are transient.
_SMTP_PERMANENT_MIN = 500


# ---------------------------------------------------------------------------
# Value objects + injectable SMTP transport
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EmailEnvelope:
    """A fully-resolved message ready to hand to the transport."""

    sender: str
    recipients: tuple[str, ...]
    subject: str
    body_text: str
    body_html: str | None = None
    cc: tuple[str, ...] = ()
    bcc: tuple[str, ...] = ()

    @property
    def all_recipients(self) -> tuple[str, ...]:
        """Every RCPT TO address (to + cc + bcc), de-duplicated, order-stable."""
        seen: dict[str, None] = {}
        for addr in (*self.recipients, *self.cc, *self.bcc):
            seen.setdefault(addr, None)
        return tuple(seen)


@dataclass(frozen=True, slots=True)
class SMTPConnection:
    """Connection parameters the transport needs to reach the server."""

    host: str
    port: int
    use_tls: bool
    use_ssl: bool
    username: str
    password: str
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class SendResult:
    """Outcome of a send: which RCPTs the server accepted / refused."""

    message_id: str
    accepted: tuple[str, ...]
    rejected: tuple[str, ...] = ()


@runtime_checkable
class SMTPTransport(Protocol):
    """Async SMTP transport Protocol so tests can inject a fake."""

    async def send(
        self, connection: SMTPConnection, envelope: EmailEnvelope
    ) -> SendResult: ...


class _SmtplibTransport:
    """Fallback ``SMTPTransport`` on stdlib ``smtplib`` (run on a thread)."""

    async def send(
        self, connection: SMTPConnection, envelope: EmailEnvelope
    ) -> SendResult:
        import asyncio  # noqa: PLC0415

        return await asyncio.to_thread(self._send_blocking, connection, envelope)

    @staticmethod
    def _send_blocking(
        connection: SMTPConnection, envelope: EmailEnvelope
    ) -> SendResult:
        import smtplib  # noqa: PLC0415
        import ssl  # noqa: PLC0415
        from email.message import EmailMessage  # noqa: PLC0415
        from email.utils import make_msgid  # noqa: PLC0415

        msg = EmailMessage()
        msg["From"] = envelope.sender
        msg["To"] = ", ".join(envelope.recipients)
        if envelope.cc:
            msg["Cc"] = ", ".join(envelope.cc)
        msg["Subject"] = envelope.subject
        message_id = make_msgid()
        msg["Message-ID"] = message_id
        msg.set_content(envelope.body_text)
        if envelope.body_html:
            msg.add_alternative(envelope.body_html, subtype="html")

        try:
            if connection.use_ssl:
                server: smtplib.SMTP = smtplib.SMTP_SSL(
                    connection.host,
                    connection.port,
                    timeout=connection.timeout_seconds,
                    context=ssl.create_default_context(),
                )
            else:
                server = smtplib.SMTP(
                    connection.host,
                    connection.port,
                    timeout=connection.timeout_seconds,
                )
                if connection.use_tls:
                    server.starttls(context=ssl.create_default_context())
            with server:
                if connection.username:
                    server.login(connection.username, connection.password)
                refused = server.send_message(
                    msg, to_addrs=list(envelope.all_recipients)
                )
        except Exception as exc:
            # Any smtplib/socket failure is re-raised as an SDK taxonomy error.
            raise classify_smtp_error(exc) from exc

        rejected = tuple(refused.keys()) if isinstance(refused, dict) else ()
        accepted = tuple(a for a in envelope.all_recipients if a not in rejected)
        return SendResult(message_id=message_id, accepted=accepted, rejected=rejected)


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class EmailSmtpConnector(ConnectorPlugin):
    """SMTP email connector — a single send_email action, no reads."""

    def __init__(self, *, transport: SMTPTransport | None = None) -> None:
        self._transport = transport
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="email-smtp",
            version="0.1.0",
            display_name="Email (SMTP)",
            description=(
                "Send-only SMTP email connector (notifications / alerts). One "
                "action capability, send_email, over STARTTLS (or implicit TLS) "
                "with username+password auth; the password is a Vault-backed "
                "secret. No read side, no ingestion corpus."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="host",
                        type="string",
                        required=True,
                        description="SMTP server hostname, e.g. smtp.acme.io.",
                    ),
                    ConfigField(
                        name="port",
                        type="integer",
                        required=False,
                        default=DEFAULT_PORT,
                        description="SMTP port (587 STARTTLS, 465 implicit TLS).",
                    ),
                    ConfigField(
                        name="use_tls",
                        type="boolean",
                        required=False,
                        default=True,
                        description="Upgrade the connection with STARTTLS.",
                    ),
                    ConfigField(
                        name="use_ssl",
                        type="boolean",
                        required=False,
                        default=False,
                        description="Use implicit TLS (SMTPS) instead of STARTTLS.",
                    ),
                    ConfigField(
                        name="username",
                        type="string",
                        required=True,
                        description="SMTP auth username (often the from address).",
                    ),
                    ConfigField(
                        name="from_address",
                        type="string",
                        required=True,
                        description="Default envelope/from address for send_email.",
                    ),
                    ConfigField(
                        name="timeout_seconds",
                        type="number",
                        required=False,
                        default=DEFAULT_TIMEOUT_SECONDS,
                        description="Socket timeout for the SMTP conversation.",
                    ),
                    ConfigField(
                        name="password",
                        type="secret",
                        required=True,
                        description="SMTP auth password (Vault KV).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="send_email",
                    display_name="Send email",
                    description=(
                        "Send a message to one or more recipients (the action "
                        "lane; a bounded side-effecting write)."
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
        host = config.values.get("host")
        if not isinstance(host, str) or not host:
            raise ConfigError("host is required")
        port = config.values.get("port", DEFAULT_PORT)
        try:
            p = int(port)
        except (TypeError, ValueError) as exc:
            raise ConfigError("port must be an integer") from exc
        if not (_MIN_PORT <= p <= _MAX_PORT):
            raise ConfigError(f"port must be between {_MIN_PORT} and {_MAX_PORT}")
        username = config.values.get("username")
        if not isinstance(username, str) or not username:
            raise ConfigError("username is required")
        from_address = config.values.get("from_address")
        if not isinstance(from_address, str) or "@" not in from_address:
            raise ConfigError("from_address must be a valid email address")
        if config.values.get("use_ssl") and config.values.get("use_tls"):
            raise ConfigError(
                "use_ssl (implicit TLS) and use_tls (STARTTLS) are mutually exclusive"
            )
        if "password" not in config.secret_refs:
            raise ConfigError("password secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "from_address": str(config.values.get("from_address", "")),
            "objects": [
                {
                    "name": "Email",
                    "capabilities": ["send_email"],
                    "id_field": "message_id",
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
        if capability != "send_email":
            raise ConfigError(f"unknown capability {capability!r}")

        recipients = _as_addr_tuple(input.get("to"))
        if not recipients:
            raise ConfigError("send_email requires at least one 'to' recipient")
        subject = input.get("subject")
        if not isinstance(subject, str):
            raise ConfigError("send_email requires a 'subject' string")
        body_text = input.get("body") or input.get("body_text")
        body_html = input.get("body_html")
        if not isinstance(body_text, str) and not isinstance(body_html, str):
            raise ConfigError("send_email requires a 'body' (text) or 'body_html'")

        sender = str(input.get("from") or config.values.get("from_address", ""))
        if "@" not in sender:
            raise ConfigError("no valid sender ('from' / from_address)")

        return ExecutionPlan(
            plan_id=f"email-send-{abs(hash((sender, recipients, subject))) & 0xFFFFFF:06x}",
            capability=capability,
            partitions=(PlanPartition(key="send", bounds={}),),
            hints={
                "sender": sender,
                "recipients": list(recipients),
                "cc": list(_as_addr_tuple(input.get("cc"))),
                "bcc": list(_as_addr_tuple(input.get("bcc"))),
                "subject": subject,
                "body_text": body_text if isinstance(body_text, str) else "",
                "body_html": body_html if isinstance(body_html, str) else None,
            },
        )

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        if plan.capability != "send_email":
            raise ConfigError(f"unknown capability {plan.capability!r}")

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        recipients = tuple(plan.hints["recipients"])
        if POISON_MARKER in recipients:
            raise TerminalError("poison recipient encountered")

        password = await self._resolve_password(context, config)
        connection = SMTPConnection(
            host=str(config.values["host"]),
            port=int(config.values.get("port", DEFAULT_PORT)),
            use_tls=bool(config.values.get("use_tls", True)),
            use_ssl=bool(config.values.get("use_ssl", False)),
            username=str(config.values["username"]),
            password=password,
            timeout_seconds=float(
                config.values.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
            ),
        )
        envelope = EmailEnvelope(
            sender=str(plan.hints["sender"]),
            recipients=recipients,
            subject=str(plan.hints["subject"]),
            body_text=str(plan.hints.get("body_text") or ""),
            body_html=plan.hints.get("body_html"),
            cc=tuple(plan.hints.get("cc", ())),
            bcc=tuple(plan.hints.get("bcc", ())),
        )

        result = await self._transport_impl().send(connection, envelope)
        yield {
            "ok": not result.rejected,
            "message_id": result.message_id,
            "accepted": list(result.accepted),
            "rejected": list(result.rejected),
        }

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"email-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "send"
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

    def _transport_impl(self) -> SMTPTransport:
        if self._transport is not None:
            return self._transport
        self._transport = _SmtplibTransport()
        return self._transport

    async def _resolve_password(
        self, context: RunContext, config: ConnectionConfig
    ) -> str:
        ref = config.secret_refs.get("password")
        if ref is None:
            raise AuthError("password secret ref is required")
        if context.secrets is None:
            raise AuthError("password secret_ref supplied but no resolver injected")
        value = await context.secrets.resolve(ref)
        if not isinstance(value, str) or not value:
            raise AuthError("resolved password was empty")
        return value


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _as_addr_tuple(value: Any) -> tuple[str, ...]:
    """Normalize a ``to``/``cc``/``bcc`` input to a tuple of address strings."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,) if value else ()
    if isinstance(value, Sequence):
        return tuple(str(v) for v in value if isinstance(v, str) and v)
    return ()


def classify_smtp_error(exc: Exception) -> Exception:
    """Map an ``smtplib`` / socket exception to the SDK error taxonomy.

    Auth failures are terminal-for-credentials (``AuthError``); permanent 5xx
    refusals are ``TerminalError`` (DLQ); transient 4xx replies, disconnects,
    and connect/timeout errors are ``TransientTargetError`` (runtime retries).
    """
    import smtplib  # noqa: PLC0415

    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return AuthError(f"smtp auth failed: {exc}")
    if isinstance(exc, smtplib.SMTPResponseException):
        code = getattr(exc, "smtp_code", 0) or 0
        cls = TerminalError if code >= _SMTP_PERMANENT_MIN else TransientTargetError
        return cls(f"smtp response {code}: {exc}")
    # Checked before the broad SMTPException branch below (both are subclasses).
    if isinstance(exc, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused)):
        return TerminalError(f"smtp refused recipient/sender: {exc}")
    if isinstance(
        exc,
        (
            smtplib.SMTPServerDisconnected,
            smtplib.SMTPConnectError,
            smtplib.SMTPException,
            OSError,
        ),
    ):
        return TransientTargetError(f"smtp transport error: {exc}")
    return TerminalError(f"unexpected smtp error: {exc}")


__all__ = [
    "POISON_MARKER",
    "EmailEnvelope",
    "EmailSmtpConnector",
    "SMTPConnection",
    "SMTPTransport",
    "SendResult",
    "classify_smtp_error",
]
