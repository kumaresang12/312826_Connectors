"""Unit tests for EmailSmtpConnector.

Every test injects a fake ``SMTPTransport`` so the connector never opens a
socket. The 9-method contract is exercised by ``TestContract``; password
resolution, envelope construction, the send result shape, the SMTP error
taxonomy mapping, and the poison path get their own classes.
"""

from __future__ import annotations

import smtplib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_email_smtp import (
    POISON_MARKER,
    EmailEnvelope,
    EmailSmtpConnector,
    SendResult,
    SMTPConnection,
    classify_smtp_error,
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
    RunContext,
    TerminalError,
    TransientTargetError,
)

_SECRET_REF = "vault://kv/data/tenants/acme/email#password"


class FakeSMTPTransport:
    """Deterministic SMTP fake: records the last send, returns/raises on demand."""

    def __init__(
        self,
        *,
        result: SendResult | None = None,
        raises: Exception | None = None,
    ) -> None:
        self._result = result
        self._raises = raises
        self.connection: SMTPConnection | None = None
        self.envelope: EmailEnvelope | None = None

    async def send(
        self, connection: SMTPConnection, envelope: EmailEnvelope
    ) -> SendResult:
        self.connection = connection
        self.envelope = envelope
        if self._raises is not None:
            raise self._raises
        return self._result or SendResult(
            message_id="<mid@acme.io>", accepted=envelope.all_recipients
        )


def _refs() -> dict[str, SecretRef]:
    return {"password": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "host": "smtp.acme.io",
        "username": "svc@acme.io",
        "from_address": "noreply@acme.io",
    }
    for key in (
        "host", "port", "use_tls", "use_ssl", "username",
        "from_address", "timeout_seconds",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="email-smtp",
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
        resolver.register(_SECRET_REF, "hunter2")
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
    conn: EmailSmtpConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _basic_input(**over: Any) -> dict[str, Any]:
    payload = {"to": ["ops@acme.io"], "subject": "hi", "body": "hello"}
    payload.update(over)
    return payload


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(EmailSmtpConnector(), ConnectorPlugin)

    async def test_spec_declares_send_email_only(self) -> None:
        pkg = await EmailSmtpConnector().spec()
        assert pkg.name == "email-smtp"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {"send_email"}
        cap: Capability = pkg.capabilities[0]
        assert cap.mode is CapabilityMode.REQUEST_RESPONSE

    async def test_spec_has_no_ingestion(self) -> None:
        pkg = await EmailSmtpConnector().spec()
        assert pkg.ingestion == ()

    async def test_spec_password_is_required_secret(self) -> None:
        pkg = await EmailSmtpConnector().spec()
        by_name = {f.name: f for f in pkg.config_schema.fields}
        assert by_name["password"].type == "secret"
        assert by_name["password"].required is True

    async def test_validate_requires_password_ref(self) -> None:
        with pytest.raises(ConfigError, match="password"):
            await EmailSmtpConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_host_and_username(self) -> None:
        with pytest.raises(ConfigError, match="host"):
            await EmailSmtpConnector().validate(make_config(host=""))
        with pytest.raises(ConfigError, match="username"):
            await EmailSmtpConnector().validate(make_config(username=""))

    async def test_validate_rejects_bad_from_address(self) -> None:
        with pytest.raises(ConfigError, match="from_address"):
            await EmailSmtpConnector().validate(make_config(from_address="not-an-email"))

    async def test_validate_rejects_bad_port(self) -> None:
        with pytest.raises(ConfigError, match="port"):
            await EmailSmtpConnector().validate(make_config(port=70000))

    async def test_validate_rejects_tls_and_ssl_together(self) -> None:
        with pytest.raises(ConfigError, match="mutually exclusive"):
            await EmailSmtpConnector().validate(
                make_config(use_tls=True, use_ssl=True)
            )

    async def test_validate_accepts_good_config(self) -> None:
        await EmailSmtpConnector().validate(make_config())

    async def test_discover_returns_email_object(self) -> None:
        cat = await EmailSmtpConnector().discover(make_config())
        assert cat["objects"][0]["name"] == "Email"

    async def test_plan_requires_recipient(self) -> None:
        with pytest.raises(ConfigError, match="to"):
            await EmailSmtpConnector().plan(
                make_config(), "send_email", {"subject": "x", "body": "y"}
            )

    async def test_plan_requires_subject(self) -> None:
        with pytest.raises(ConfigError, match="subject"):
            await EmailSmtpConnector().plan(
                make_config(), "send_email", {"to": "a@b.io", "body": "y"}
            )

    async def test_plan_requires_body_or_html(self) -> None:
        with pytest.raises(ConfigError, match="body"):
            await EmailSmtpConnector().plan(
                make_config(), "send_email", {"to": "a@b.io", "subject": "x"}
            )

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await EmailSmtpConnector().plan(make_config(), "read_inbox", {})

    async def test_health_healthy_and_unhealthy(self) -> None:
        ok = await EmailSmtpConnector().health(make_config())
        assert ok.status is HealthStatus.HEALTHY
        bad = await EmailSmtpConnector().health(make_config(host=""))
        assert bad.status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# send_email happy path + envelope construction
# ---------------------------------------------------------------------------


class TestSend:
    async def test_send_resolves_password_and_builds_connection(self) -> None:
        transport = FakeSMTPTransport()
        conn = EmailSmtpConnector(transport=transport)
        cfg = make_config(port=465, use_tls=False, use_ssl=True)
        plan = await conn.plan(cfg, "send_email", _basic_input())
        await _drain(conn, make_context(), cfg, plan)
        assert transport.connection is not None
        assert transport.connection.password == "hunter2"
        assert transport.connection.port == 465
        assert transport.connection.use_ssl is True

    async def test_send_builds_envelope_with_cc_bcc_and_from_default(self) -> None:
        transport = FakeSMTPTransport()
        conn = EmailSmtpConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "send_email",
            _basic_input(to=["a@acme.io", "b@acme.io"], cc="c@acme.io", bcc=["d@acme.io"]),
        )
        await _drain(conn, make_context(), cfg, plan)
        env = transport.envelope
        assert env is not None
        assert env.sender == "noreply@acme.io"
        assert env.recipients == ("a@acme.io", "b@acme.io")
        assert env.cc == ("c@acme.io",)
        assert env.bcc == ("d@acme.io",)
        assert set(env.all_recipients) == {"a@acme.io", "b@acme.io", "c@acme.io", "d@acme.io"}

    async def test_send_honors_explicit_from(self) -> None:
        transport = FakeSMTPTransport()
        conn = EmailSmtpConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "send_email", _basic_input(**{"from": "alerts@acme.io"}))
        await _drain(conn, make_context(), cfg, plan)
        assert transport.envelope is not None
        assert transport.envelope.sender == "alerts@acme.io"

    async def test_send_returns_result_shape(self) -> None:
        transport = FakeSMTPTransport(
            result=SendResult(message_id="<x@acme.io>", accepted=("ops@acme.io",))
        )
        conn = EmailSmtpConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "send_email", _basic_input())
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows == [
            {
                "ok": True,
                "message_id": "<x@acme.io>",
                "accepted": ["ops@acme.io"],
                "rejected": [],
            }
        ]

    async def test_send_reports_rejected_as_not_ok(self) -> None:
        transport = FakeSMTPTransport(
            result=SendResult(
                message_id="<x@acme.io>",
                accepted=("ops@acme.io",),
                rejected=("bad@acme.io",),
            )
        )
        conn = EmailSmtpConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "send_email", _basic_input(to=["ops@acme.io", "bad@acme.io"]))
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is False
        assert rows[0]["rejected"] == ["bad@acme.io"]

    async def test_missing_resolver_raises_auth_error(self) -> None:
        transport = FakeSMTPTransport()
        conn = EmailSmtpConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "send_email", _basic_input())
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)

    async def test_poison_recipient_trips_terminal(self) -> None:
        transport = FakeSMTPTransport()
        conn = EmailSmtpConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "send_email", _basic_input(to=[POISON_MARKER]))
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Transport errors propagate; classify_smtp_error mapping
# ---------------------------------------------------------------------------


class TestErrorTaxonomy:
    async def test_transport_error_propagates(self) -> None:
        transport = FakeSMTPTransport(raises=TransientTargetError("boom"))
        conn = EmailSmtpConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "send_email", _basic_input())
        with pytest.raises(TransientTargetError):
            await _drain(conn, make_context(), cfg, plan)

    def test_classify_auth_error(self) -> None:
        exc = smtplib.SMTPAuthenticationError(535, b"auth failed")
        assert isinstance(classify_smtp_error(exc), AuthError)

    def test_classify_permanent_response(self) -> None:
        exc = smtplib.SMTPResponseException(550, b"mailbox unavailable")
        assert isinstance(classify_smtp_error(exc), TerminalError)

    def test_classify_transient_response(self) -> None:
        exc = smtplib.SMTPResponseException(451, b"try again later")
        assert isinstance(classify_smtp_error(exc), TransientTargetError)

    def test_classify_disconnect_is_transient(self) -> None:
        exc = smtplib.SMTPServerDisconnected("connection dropped")
        assert isinstance(classify_smtp_error(exc), TransientTargetError)

    def test_classify_recipients_refused_is_terminal(self) -> None:
        exc = smtplib.SMTPRecipientsRefused({"bad@acme.io": (550, b"no such user")})
        assert isinstance(classify_smtp_error(exc), TerminalError)

    def test_classify_oserror_is_transient(self) -> None:
        assert isinstance(classify_smtp_error(OSError("network down")), TransientTargetError)
