"""Unit tests for MftConnector.

Every test injects a fake ``SFTPTransport`` so the connector never opens a
socket (paramiko is not required). The 9-method contract is exercised by
``TestContract``; credential resolution, path resolution, list/stat reads,
put/move actions, the classify_sftp_error mapping, and the poison path get
their own classes.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_mft import (
    POISON_MARKER,
    FileEntry,
    MftConnector,
    PutResult,
    SFTPConnection,
    classify_sftp_error,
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
    NotFoundError,
    RunContext,
    TerminalError,
    TransientTargetError,
)

_PW_REF = "vault://kv/data/tenants/acme/mft#password"
_KEY_REF = "vault://kv/data/tenants/acme/mft#private_key"


class FakeSFTPTransport:
    """Deterministic SFTP fake: records calls, returns/raises on demand."""

    def __init__(
        self,
        *,
        entries: list[FileEntry] | None = None,
        stat_result: FileEntry | None = None,
        raises: Exception | None = None,
    ) -> None:
        self._entries = entries or []
        self._stat = stat_result
        self._raises = raises
        self.connection: SFTPConnection | None = None
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def list_dir(self, connection: SFTPConnection, path: str) -> list[FileEntry]:
        self.connection = connection
        self.calls.append(("list_dir", (path,)))
        if self._raises:
            raise self._raises
        return list(self._entries)

    async def stat(self, connection: SFTPConnection, path: str) -> FileEntry:
        self.connection = connection
        self.calls.append(("stat", (path,)))
        if self._raises:
            raise self._raises
        return self._stat or FileEntry(name="f", path=path, size=1, is_dir=False)

    async def put(
        self, connection: SFTPConnection, path: str, content: bytes
    ) -> PutResult:
        self.connection = connection
        self.calls.append(("put", (path, content)))
        if self._raises:
            raise self._raises
        return PutResult(path=path, size=len(content))

    async def move(self, connection: SFTPConnection, src: str, dst: str) -> None:
        self.connection = connection
        self.calls.append(("move", (src, dst)))
        if self._raises:
            raise self._raises


def _refs(*, key: bool = False) -> dict[str, SecretRef]:
    return {"private_key": SecretRef(uri=_KEY_REF)} if key else {
        "password": SecretRef(uri=_PW_REF)
    }


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"host": "sftp.acme.io", "username": "svc"}
    for key in ("host", "port", "username", "root_path", "auth_method", "timeout_seconds"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="mft",
        connector_version="0.1.0",
        tenant="acme",
        values=values,
        secret_refs=secret_refs,
        **overrides,
    )


def make_context(*, with_resolver: bool = True, key: bool = False) -> RunContext:
    resolver = None
    if with_resolver:
        resolver = InMemorySecretResolver()
        resolver.register(_PW_REF, "hunter2")
        resolver.register(_KEY_REF, "-----BEGIN KEY-----\nabc\n-----END KEY-----")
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
    conn: MftConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _entry(name: str, **over: Any) -> FileEntry:
    return FileEntry(
        name=name,
        path=over.get("path", f"/data/{name}"),
        size=over.get("size", 10),
        is_dir=over.get("is_dir", False),
        modified_epoch=over.get("modified_epoch", 1_700_000_000.0),
    )


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(MftConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await MftConnector().spec()
        assert pkg.name == "mft"
        assert {c.name for c in pkg.capabilities} == {
            "list_files", "stat_file", "put_file", "move_file"
        }

    async def test_spec_list_files_is_batch(self) -> None:
        pkg = await MftConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_files")
        assert cap.mode is CapabilityMode.BATCH

    async def test_validate_password_requires_password_ref(self) -> None:
        with pytest.raises(ConfigError, match="password"):
            await MftConnector().validate(make_config(secret_refs={}))

    async def test_validate_key_requires_key_ref(self) -> None:
        with pytest.raises(ConfigError, match="private_key"):
            await MftConnector().validate(
                make_config(auth_method="key", secret_refs=_refs())
            )

    async def test_validate_rejects_bad_auth_method(self) -> None:
        with pytest.raises(ConfigError, match="auth_method"):
            await MftConnector().validate(make_config(auth_method="kerberos"))

    async def test_validate_rejects_bad_port(self) -> None:
        with pytest.raises(ConfigError, match="port"):
            await MftConnector().validate(make_config(port=0))

    async def test_validate_accepts_password_and_key(self) -> None:
        await MftConnector().validate(make_config())
        await MftConnector().validate(
            make_config(auth_method="key", secret_refs=_refs(key=True))
        )

    async def test_discover_file_object(self) -> None:
        cat = await MftConnector().discover(make_config())
        assert cat["objects"][0]["name"] == "File"

    async def test_plan_stat_requires_path(self) -> None:
        with pytest.raises(ConfigError, match="path"):
            await MftConnector().plan(make_config(), "stat_file", {})

    async def test_plan_put_requires_content(self) -> None:
        with pytest.raises(ConfigError, match="content"):
            await MftConnector().plan(make_config(), "put_file", {"path": "/a"})

    async def test_plan_move_requires_src_dst(self) -> None:
        with pytest.raises(ConfigError, match="src"):
            await MftConnector().plan(make_config(), "move_file", {"dst": "/b"})
        with pytest.raises(ConfigError, match="dst"):
            await MftConnector().plan(make_config(), "move_file", {"src": "/a"})

    async def test_plan_resolves_relative_path_against_root(self) -> None:
        plan = await MftConnector().plan(
            make_config(root_path="/base"), "stat_file", {"path": "sub/f.txt"}
        )
        assert plan.hints["path"] == "/base/sub/f.txt"

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await MftConnector().plan(make_config(), "delete_file", {})

    async def test_health(self) -> None:
        assert (await MftConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await MftConnector().health(make_config(auth_method="bad"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth / connection
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_password_connection_built(self) -> None:
        transport = FakeSFTPTransport(entries=[_entry("a.txt")])
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_files", {})
        await _drain(conn, make_context(), cfg, plan)
        assert transport.connection is not None
        assert transport.connection.password == "hunter2"
        assert transport.connection.private_key is None

    async def test_key_connection_built(self) -> None:
        transport = FakeSFTPTransport(entries=[])
        conn = MftConnector(transport=transport)
        cfg = make_config(auth_method="key", secret_refs=_refs(key=True))
        plan = await conn.plan(cfg, "list_files", {})
        await _drain(conn, make_context(key=True), cfg, plan)
        assert transport.connection is not None
        assert transport.connection.private_key is not None
        assert transport.connection.password is None

    async def test_missing_resolver_raises_auth(self) -> None:
        transport = FakeSFTPTransport(entries=[])
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_files", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_files_yields_entries(self) -> None:
        transport = FakeSFTPTransport(entries=[_entry("a.txt"), _entry("b.csv")])
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_files", {"path": "/data"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["name"] for r in rows] == ["a.txt", "b.csv"]
        assert transport.calls[0] == ("list_dir", ("/data",))

    async def test_list_files_max_events_caps(self) -> None:
        transport = FakeSFTPTransport(entries=[_entry(f"f{i}.txt") for i in range(10)])
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_files", {"path": "/data", "max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_stat_file_returns_metadata(self) -> None:
        transport = FakeSFTPTransport(
            stat_result=_entry("r.csv", path="/data/r.csv", size=42)
        )
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "stat_file", {"path": "/data/r.csv"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["size"] == 42


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


class TestActions:
    async def test_put_file_text_content(self) -> None:
        transport = FakeSFTPTransport()
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "put_file", {"path": "/inbound/o.json", "content": "{\"id\":1}"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        op, args = transport.calls[0]
        assert op == "put"
        assert args[0] == "/inbound/o.json"
        assert args[1] == b'{"id":1}'

    async def test_put_file_base64_content(self) -> None:
        transport = FakeSFTPTransport()
        conn = MftConnector(transport=transport)
        cfg = make_config()
        payload = base64.b64encode(b"binary\x00data").decode()
        plan = await conn.plan(
            cfg, "put_file", {"path": "/inbound/b.bin", "content_base64": payload}
        )
        await _drain(conn, make_context(), cfg, plan)
        assert transport.calls[0][1][1] == b"binary\x00data"

    async def test_put_file_rejects_bad_base64(self) -> None:
        with pytest.raises(ConfigError, match="base64"):
            await MftConnector().plan(
                make_config(),
                "put_file",
                {"path": "/x", "content_base64": "!!!not-base64!!!"},
            )

    async def test_move_file_calls_rename(self) -> None:
        transport = FakeSFTPTransport()
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "move_file", {"src": "/in/o.json", "dst": "/done/o.json"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert transport.calls[0] == ("move", ("/in/o.json", "/done/o.json"))

    async def test_transport_error_propagates(self) -> None:
        transport = FakeSFTPTransport(raises=TransientTargetError("dropped"))
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_files", {"path": "/data"})
        with pytest.raises(TransientTargetError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Poison + classify_sftp_error
# ---------------------------------------------------------------------------


class _FakeAuthException(Exception):
    pass


class _FakeSSHException(Exception):
    pass


# Rename the classes so type(exc).__name__ matches what classify checks.
_FakeAuthException.__name__ = "AuthenticationException"
_FakeSSHException.__name__ = "SSHException"


class TestErrorTaxonomy:
    async def test_poison_filename_in_listing_trips_terminal(self) -> None:
        transport = FakeSFTPTransport(entries=[_entry(POISON_MARKER)])
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_files", {"path": "/data"})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_put_target_trips_terminal(self) -> None:
        transport = FakeSFTPTransport()
        conn = MftConnector(transport=transport)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "put_file", {"path": f"/inbound/{POISON_MARKER}", "content": "x"}
        )
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

    def test_classify_file_not_found(self) -> None:
        assert isinstance(classify_sftp_error(FileNotFoundError("nope")), NotFoundError)

    def test_classify_permission_error_terminal(self) -> None:
        assert isinstance(classify_sftp_error(PermissionError("denied")), TerminalError)

    def test_classify_auth_by_name(self) -> None:
        assert isinstance(classify_sftp_error(_FakeAuthException("bad")), AuthError)

    def test_classify_ssh_by_name_transient(self) -> None:
        assert isinstance(
            classify_sftp_error(_FakeSSHException("proto")), TransientTargetError
        )

    def test_classify_oserror_transient(self) -> None:
        assert isinstance(
            classify_sftp_error(ConnectionError("reset")), TransientTargetError
        )

    def test_classify_unknown_terminal(self) -> None:
        assert isinstance(classify_sftp_error(ValueError("weird")), TerminalError)
