"""MftConnector — 9-method canonical contract impl (managed file transfer lane).

Design notes
------------

* A **Managed File Transfer** connector over SFTP — the landscape's
  "file-based job handling" row (R / Action, keys). Reads list/stat files;
  actions upload and move/rename them.
* All SFTP I/O flows through the injectable :class:`SFTPTransport` Protocol so
  unit tests inject a fake and never open a socket. The ``_ParamikoTransport``
  fallback (lazy ``paramiko`` import, run on a worker thread) is used only when
  the runtime hasn't wired an alternative — ``paramiko`` is an optional extra.
* **Auth is SFTP** with either a Vault-held ``password`` or a Vault-held
  ``private_key`` (PEM). ``auth_method`` selects which.
* Read capabilities: ``list_files`` (a directory listing, ``max_events``-capped),
  ``stat_file`` (one path). Action capabilities: ``put_file`` (upload bytes,
  base64 or text), ``move_file`` (rename/move).
* SFTP failures map onto the SDK error taxonomy (ADR-0003) in
  :func:`classify_sftp_error`: auth → ``AuthError``, missing path →
  ``NotFoundError``, connect/disconnect → ``TransientTargetError``, permission
  → ``TerminalError``.
* ``POISON_MARKER`` as a target filename trips ``TerminalError``.
"""

from __future__ import annotations

import base64
import posixpath
from collections.abc import AsyncIterator
from dataclasses import dataclass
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
    RunContext,
    TerminalError,
    TransientTargetError,
)

POISON_MARKER = "__cf_poison__"
"""A target filename equal to this marker trips TerminalError in ``execute``."""

DEFAULT_PORT = 22
DEFAULT_ROOT = "/"
DEFAULT_TIMEOUT_SECONDS = 30.0
_MIN_PORT = 1
_MAX_PORT = 65535
_AUTH_METHODS = frozenset({"password", "key"})


# ---------------------------------------------------------------------------
# Value objects + injectable SFTP transport
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SFTPConnection:
    """Connection parameters the transport needs to reach the server."""

    host: str
    port: int
    username: str
    password: str | None
    private_key: str | None
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class FileEntry:
    """A single directory entry / stat result."""

    name: str
    path: str
    size: int
    is_dir: bool
    modified_epoch: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "size": self.size,
            "is_dir": self.is_dir,
            "modified_epoch": self.modified_epoch,
        }


@dataclass(frozen=True, slots=True)
class PutResult:
    """Outcome of an upload."""

    path: str
    size: int


@runtime_checkable
class SFTPTransport(Protocol):
    """Async SFTP transport Protocol so tests can inject a fake."""

    async def list_dir(
        self, connection: SFTPConnection, path: str
    ) -> list[FileEntry]: ...

    async def stat(self, connection: SFTPConnection, path: str) -> FileEntry: ...

    async def put(
        self, connection: SFTPConnection, path: str, content: bytes
    ) -> PutResult: ...

    async def move(
        self, connection: SFTPConnection, src: str, dst: str
    ) -> None: ...


class _ParamikoTransport:
    """Fallback ``SFTPTransport`` on ``paramiko`` (run on a worker thread)."""

    async def list_dir(
        self, connection: SFTPConnection, path: str
    ) -> list[FileEntry]:
        import asyncio  # noqa: PLC0415

        return await asyncio.to_thread(self._list_dir_blocking, connection, path)

    async def stat(self, connection: SFTPConnection, path: str) -> FileEntry:
        import asyncio  # noqa: PLC0415

        return await asyncio.to_thread(self._stat_blocking, connection, path)

    async def put(
        self, connection: SFTPConnection, path: str, content: bytes
    ) -> PutResult:
        import asyncio  # noqa: PLC0415

        return await asyncio.to_thread(self._put_blocking, connection, path, content)

    async def move(self, connection: SFTPConnection, src: str, dst: str) -> None:
        import asyncio  # noqa: PLC0415

        await asyncio.to_thread(self._move_blocking, connection, src, dst)

    # -- blocking helpers (each opens + closes its own client) --------------

    @staticmethod
    def _client(connection: SFTPConnection) -> Any:
        try:
            import paramiko  # noqa: PLC0415
        except ModuleNotFoundError as exc:  # pragma: no cover - env-dependent
            raise TerminalError(
                "the mft connector's default transport needs 'paramiko' "
                "(install the 'sftp' extra) or an injected SFTPTransport"
            ) from exc

        ssh = paramiko.SSHClient()
        ssh.load_system_host_keys()
        ssh.load_host_keys(posixpath.expanduser("~/.ssh/known_hosts"))
        ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            pkey = None
            if connection.private_key:
                import io  # noqa: PLC0415

                pkey = paramiko.RSAKey.from_private_key(io.StringIO(connection.private_key))
            ssh.connect(
                hostname=connection.host,
                port=connection.port,
                username=connection.username,
                password=connection.password,
                pkey=pkey,
                timeout=connection.timeout_seconds,
            )
        except Exception as exc:
            raise classify_sftp_error(exc) from exc
        return ssh

    @classmethod
    def _list_dir_blocking(
        cls, connection: SFTPConnection, path: str
    ) -> list[FileEntry]:
        import stat as stat_mod  # noqa: PLC0415

        ssh = cls._client(connection)
        try:
            with ssh.open_sftp() as sftp:
                entries: list[FileEntry] = []
                for attr in sftp.listdir_attr(path):
                    entries.append(
                        FileEntry(
                            name=attr.filename,
                            path=posixpath.join(path, attr.filename),
                            size=int(getattr(attr, "st_size", 0) or 0),
                            is_dir=stat_mod.S_ISDIR(getattr(attr, "st_mode", 0) or 0),
                            modified_epoch=getattr(attr, "st_mtime", None),
                        )
                    )
                return entries
        except Exception as exc:
            raise classify_sftp_error(exc) from exc
        finally:
            ssh.close()

    @classmethod
    def _stat_blocking(cls, connection: SFTPConnection, path: str) -> FileEntry:
        import stat as stat_mod  # noqa: PLC0415

        ssh = cls._client(connection)
        try:
            with ssh.open_sftp() as sftp:
                attr = sftp.stat(path)
                return FileEntry(
                    name=posixpath.basename(path),
                    path=path,
                    size=int(getattr(attr, "st_size", 0) or 0),
                    is_dir=stat_mod.S_ISDIR(getattr(attr, "st_mode", 0) or 0),
                    modified_epoch=getattr(attr, "st_mtime", None),
                )
        except Exception as exc:
            raise classify_sftp_error(exc) from exc
        finally:
            ssh.close()

    @classmethod
    def _put_blocking(
        cls, connection: SFTPConnection, path: str, content: bytes
    ) -> PutResult:
        import io  # noqa: PLC0415

        ssh = cls._client(connection)
        try:
            with ssh.open_sftp() as sftp:
                sftp.putfo(io.BytesIO(content), path)
                return PutResult(path=path, size=len(content))
        except Exception as exc:
            raise classify_sftp_error(exc) from exc
        finally:
            ssh.close()

    @classmethod
    def _move_blocking(cls, connection: SFTPConnection, src: str, dst: str) -> None:
        ssh = cls._client(connection)
        try:
            with ssh.open_sftp() as sftp:
                sftp.rename(src, dst)
        except Exception as exc:
            raise classify_sftp_error(exc) from exc
        finally:
            ssh.close()


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class MftConnector(ConnectorPlugin):
    """SFTP managed-file-transfer connector (list/stat reads + put/move actions)."""

    def __init__(self, *, transport: SFTPTransport | None = None) -> None:
        self._transport = transport
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="mft",
            version="0.1.0",
            display_name="Managed File Transfer (SFTP)",
            description=(
                "SFTP managed-file-transfer connector. list_files / stat_file "
                "are the read side; put_file (upload) and move_file "
                "(rename/move) are the action lane. Auth is SFTP with a "
                "Vault-held password or private key."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="host",
                        type="string",
                        required=True,
                        description="SFTP server hostname.",
                    ),
                    ConfigField(
                        name="port",
                        type="integer",
                        required=False,
                        default=DEFAULT_PORT,
                        description="SFTP port (default 22).",
                    ),
                    ConfigField(
                        name="username",
                        type="string",
                        required=True,
                        description="SFTP username (service account).",
                    ),
                    ConfigField(
                        name="root_path",
                        type="string",
                        required=False,
                        default=DEFAULT_ROOT,
                        description="Base directory paths are resolved against.",
                    ),
                    ConfigField(
                        name="auth_method",
                        type="string",
                        required=False,
                        default="password",
                        description="'password' or 'key' (selects which secret is used).",
                    ),
                    ConfigField(
                        name="timeout_seconds",
                        type="number",
                        required=False,
                        default=DEFAULT_TIMEOUT_SECONDS,
                        description="Connection timeout.",
                    ),
                    ConfigField(
                        name="password",
                        type="secret",
                        required=False,
                        description="SFTP password (Vault KV; used when auth_method=password).",
                        auth_profile="api_key",
                    ),
                    ConfigField(
                        name="private_key",
                        type="secret",
                        required=False,
                        description="SFTP private key PEM (Vault KV; used when auth_method=key).",
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_files",
                    display_name="List files",
                    description="List a directory's entries (max_events-capped).",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="stat_file",
                    display_name="Stat file",
                    description="Fetch metadata for a single path.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="put_file",
                    display_name="Put file",
                    description=(
                        "Upload bytes to a path (the action lane; a bounded "
                        "side-effecting write)."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="move_file",
                    display_name="Move file",
                    description=(
                        "Rename/move a file from src to dst (the action lane)."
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
        auth_method = str(config.values.get("auth_method", "password"))
        if auth_method not in _AUTH_METHODS:
            raise ConfigError("auth_method must be 'password' or 'key'")
        secret_name = "password" if auth_method == "password" else "private_key"
        if secret_name not in config.secret_refs:
            raise ConfigError(
                f"auth_method={auth_method} requires a '{secret_name}' secret ref"
            )

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "root_path": str(config.values.get("root_path", DEFAULT_ROOT)),
            "objects": [
                {
                    "name": "File",
                    "capabilities": ["list_files", "stat_file", "put_file", "move_file"],
                    "id_field": "path",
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
        root = str(config.values.get("root_path", DEFAULT_ROOT))

        if capability == "list_files":
            path = _resolve(root, input.get("path", ""))
            return ExecutionPlan(
                plan_id=f"mft-ls-{abs(hash(path)) & 0xFFFFFF:06x}",
                capability=capability,
                partitions=(PlanPartition(key=f"ls{path}", bounds={"path": path}),),
                hints={"path": path, "max_events": input.get("max_events")},
            )

        if capability == "stat_file":
            target = input.get("path")
            if not isinstance(target, str) or not target:
                raise ConfigError("stat_file requires a non-empty 'path'")
            path = _resolve(root, target)
            return ExecutionPlan(
                plan_id=f"mft-stat-{abs(hash(path)) & 0xFFFFFF:06x}",
                capability=capability,
                partitions=(PlanPartition(key=f"stat{path}", bounds={"path": path}),),
                hints={"path": path},
            )

        if capability == "put_file":
            target = input.get("path")
            if not isinstance(target, str) or not target:
                raise ConfigError("put_file requires a non-empty 'path'")
            content = _decode_content(input)
            path = _resolve(root, target)
            return ExecutionPlan(
                plan_id=f"mft-put-{abs(hash(path)) & 0xFFFFFF:06x}",
                capability=capability,
                partitions=(PlanPartition(key=f"put{path}", bounds={"path": path}),),
                hints={"path": path, "content_b64": base64.b64encode(content).decode()},
            )

        if capability == "move_file":
            src = input.get("src")
            dst = input.get("dst")
            if not isinstance(src, str) or not src:
                raise ConfigError("move_file requires a non-empty 'src'")
            if not isinstance(dst, str) or not dst:
                raise ConfigError("move_file requires a non-empty 'dst'")
            return ExecutionPlan(
                plan_id=f"mft-mv-{abs(hash((src, dst))) & 0xFFFFFF:06x}",
                capability=capability,
                partitions=(
                    PlanPartition(key="mv", bounds={"src": src, "dst": dst}),
                ),
                hints={"src": _resolve(root, src), "dst": _resolve(root, dst)},
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        connection = await self._connection(context, config)
        transport = self._transport_impl()

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_files":
            cap = _cap(plan.hints.get("max_events"))
            for emitted, entry in enumerate(
                await transport.list_dir(connection, plan.hints["path"])
            ):
                if entry.name == POISON_MARKER:
                    raise TerminalError(f"poison filename encountered: {entry.path!r}")
                yield entry.as_dict()
                if cap is not None and emitted + 1 >= cap:
                    return
            return

        if plan.capability == "stat_file":
            entry = await transport.stat(connection, plan.hints["path"])
            yield entry.as_dict()
            return

        if plan.capability == "put_file":
            path = plan.hints["path"]
            if posixpath.basename(path) == POISON_MARKER:
                raise TerminalError(f"poison filename encountered: {path!r}")
            content = base64.b64decode(plan.hints["content_b64"])
            result = await transport.put(connection, path, content)
            yield {"ok": True, "path": result.path, "size": result.size}
            return

        if plan.capability == "move_file":
            src = plan.hints["src"]
            dst = plan.hints["dst"]
            if posixpath.basename(dst) == POISON_MARKER:
                raise TerminalError(f"poison filename encountered: {dst!r}")
            await transport.move(connection, src, dst)
            yield {"ok": True, "src": src, "dst": dst}
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"mft-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "ls"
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

    def _transport_impl(self) -> SFTPTransport:
        if self._transport is not None:
            return self._transport
        self._transport = _ParamikoTransport()
        return self._transport

    async def _connection(
        self, context: RunContext, config: ConnectionConfig
    ) -> SFTPConnection:
        auth_method = str(config.values.get("auth_method", "password"))
        password: str | None = None
        private_key: str | None = None
        if context.secrets is None:
            raise AuthError("secret_ref supplied but no resolver injected")
        if auth_method == "password":
            ref = config.secret_refs.get("password")
            if ref is None:
                raise AuthError("auth_method=password requires a 'password' secret ref")
            password = await context.secrets.resolve(ref)
            if not isinstance(password, str) or not password:
                raise AuthError("resolved password was empty")
        else:
            ref = config.secret_refs.get("private_key")
            if ref is None:
                raise AuthError("auth_method=key requires a 'private_key' secret ref")
            private_key = await context.secrets.resolve(ref)
            if not isinstance(private_key, str) or not private_key:
                raise AuthError("resolved private_key was empty")
        return SFTPConnection(
            host=str(config.values["host"]),
            port=int(config.values.get("port", DEFAULT_PORT)),
            username=str(config.values["username"]),
            password=password,
            private_key=private_key,
            timeout_seconds=float(
                config.values.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
            ),
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve(root: str, path: str) -> str:
    """Resolve a caller path against ``root`` (absolute paths pass through)."""
    if not path:
        return root
    if path.startswith("/"):
        return posixpath.normpath(path)
    return posixpath.normpath(posixpath.join(root, path))


def _decode_content(input: dict[str, Any]) -> bytes:
    """Read upload bytes from ``content_base64`` or ``content`` (text)."""
    b64 = input.get("content_base64")
    if isinstance(b64, str) and b64:
        try:
            return base64.b64decode(b64, validate=True)
        except Exception as exc:
            raise ConfigError("content_base64 is not valid base64") from exc
    text = input.get("content")
    if isinstance(text, str):
        return text.encode("utf-8")
    raise ConfigError("put_file requires 'content_base64' or 'content' (text)")


def _cap(max_events: Any) -> int | None:
    return int(max_events) if isinstance(max_events, int) and max_events > 0 else None


def classify_sftp_error(exc: Exception) -> Exception:
    """Map an SFTP/paramiko/socket exception to the SDK error taxonomy.

    ``paramiko`` types are matched by class name so this helper (and the tests)
    do not require paramiko to be importable. FileNotFound → ``NotFoundError``,
    permission → ``TerminalError``, auth → ``AuthError``, connect/disconnect and
    other OS/socket errors → ``TransientTargetError`` (runtime retries).
    """
    name = type(exc).__name__
    if isinstance(exc, FileNotFoundError):
        return NotFoundError(f"sftp path not found: {exc}")
    if isinstance(exc, PermissionError):
        return TerminalError(f"sftp permission denied: {exc}")
    if name in {"AuthenticationException", "BadAuthenticationType", "PasswordRequiredException"}:
        return AuthError(f"sftp auth failed: {exc}")
    if name in {"NoValidConnectionsError", "SSHException"} or isinstance(
        exc, (ConnectionError, TimeoutError, OSError)
    ):
        return TransientTargetError(f"sftp connection issue: {exc}")
    return TerminalError(f"sftp error: {exc}")


__all__ = [
    "POISON_MARKER",
    "FileEntry",
    "MftConnector",
    "PutResult",
    "SFTPConnection",
    "SFTPTransport",
    "classify_sftp_error",
]
