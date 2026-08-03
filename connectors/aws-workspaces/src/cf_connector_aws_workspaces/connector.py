"""AwsWorkspacesConnector — 9-method canonical contract impl (VDI lane).

Design notes
------------

* Wave 2 **VDI** connector for the AWS WorkSpaces estate (the landscape's
  "VDI (AWS Workspaces)" row, R / Action). Reads enumerate/inspect WorkSpaces;
  the action lane runs the *safe* power operations (reboot / start / stop).
  Deliberately no ``rebuild`` / ``terminate`` — those are destructive and out
  of the "session safety" guardrail.
* All AWS I/O flows through the injectable :class:`AwsWorkspacesBackend`
  Protocol, so unit tests inject a ``FakeAwsWorkspacesBackend`` and never touch
  AWS. The ``_Boto3Backend`` fallback (boto3 in a worker thread) is only used
  when the runtime hasn't wired an alternative.
* **Auth is STS-assumed, no static keys on the wire** — identical to ``aws-s3``
  / ``aws-compute`` / ``aws-cost``: base creds resolved from Vault,
  ``sts:AssumeRole`` when ``role_arn`` is set (with ``external_id`` if the trust
  policy requires it), else base creds used directly.
* ``list_workspaces`` is BATCH (paginates DescribeWorkspaces NextToken);
  ``get_workspace`` is a single fetch. ``reboot_workspace`` / ``start_workspace``
  / ``stop_workspace`` are the action lane — bounded, single-target power ops.
* AWS/botocore error codes map onto the SDK error taxonomy (ADR-0003).
* ``POISON_MARKER`` in an emitted record trips ``TerminalError``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, NoReturn, Protocol, runtime_checkable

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

DEFAULT_MAX_RESULTS = 25
#: DescribeWorkspaces caps Limit at 25.
MAX_RESULTS_LIMIT = 25
DEFAULT_ROLE_SESSION_NAME = "cf-aws-workspaces-connector"
_HTTP_SERVER_ERROR_MIN = 500
_HTTP_SERVER_ERROR_MAX = 600


# ---------------------------------------------------------------------------
# Injectable AWS backend
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AwsCredentials:
    """A set of AWS credentials (base or STS-assumed)."""

    access_key_id: str
    secret_access_key: str
    session_token: str | None = None


@dataclass(frozen=True, slots=True)
class WorkspacePage:
    """One page of DescribeWorkspaces (flattened workspaces)."""

    workspaces: tuple[dict[str, Any], ...] = ()
    next_token: str | None = None


@dataclass(frozen=True, slots=True)
class PowerActionResult:
    """Outcome of a reboot/start/stop call (failed requests, if any)."""

    action: str = ""
    workspace_id: str = ""
    failed_requests: tuple[dict[str, Any], ...] = ()


class AwsError(Exception):
    """Backend-agnostic AWS failure carrying the AWS error ``code``."""

    def __init__(
        self, code: str, message: str = "", *, http_status: int | None = None
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.http_status = http_status


@runtime_checkable
class AwsWorkspacesBackend(Protocol):
    """AWS I/O seam for WorkSpaces. Credentials are passed per call."""

    async def assume_role(
        self,
        *,
        base: AwsCredentials,
        region: str,
        role_arn: str,
        role_session_name: str,
        external_id: str | None,
        endpoint_url: str | None,
    ) -> AwsCredentials: ...

    async def describe_workspaces(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        workspace_ids: tuple[str, ...],
        directory_id: str | None,
        next_token: str | None,
        limit: int,
    ) -> WorkspacePage: ...

    async def power_action(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        action: str,
        workspace_id: str,
    ) -> PowerActionResult: ...


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class AwsWorkspacesConnector(ConnectorPlugin):
    """AWS WorkSpaces (VDI) connector (STS-assumed, reads + safe power ops)."""

    def __init__(self, *, backend: AwsWorkspacesBackend | None = None) -> None:
        self._backend = backend
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="aws-workspaces",
            version="0.1.0",
            display_name="AWS WorkSpaces (VDI)",
            description=(
                "AWS WorkSpaces VDI connector: list_workspaces / get_workspace "
                "read the estate; reboot_workspace / start_workspace / "
                "stop_workspace are the safe power-op action lane (no "
                "rebuild/terminate). Access is via an STS-assumed IAM role (no "
                "static keys); point endpoint_url at a mock for a local loop."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="region",
                        type="string",
                        required=True,
                        description="AWS region, e.g. eu-west-2.",
                    ),
                    ConfigField(
                        name="directory_id",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "Optional WorkSpaces directory id to scope "
                            "list_workspaces (e.g. d-9067f7e2ba)."
                        ),
                    ),
                    ConfigField(
                        name="role_arn",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "IAM role to assume, e.g. "
                            "arn:aws:iam::<acct>:role/platform-workspaces-ops. "
                            "Omit to use the base credentials directly."
                        ),
                    ),
                    ConfigField(
                        name="role_session_name",
                        type="string",
                        required=False,
                        default=DEFAULT_ROLE_SESSION_NAME,
                        description="RoleSessionName used on sts:AssumeRole.",
                    ),
                    ConfigField(
                        name="endpoint_url",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "Override the WorkSpaces/STS endpoint (a mock for "
                            "local testing). Empty ⇒ real AWS."
                        ),
                    ),
                    ConfigField(
                        name="max_results",
                        type="integer",
                        required=False,
                        default=DEFAULT_MAX_RESULTS,
                        description="Items requested per DescribeWorkspaces page (1..25).",
                    ),
                    ConfigField(
                        name="access_key_id",
                        type="secret",
                        required=True,
                        description=(
                            "Base AWS access key id (Vault KV). Used to call "
                            "sts:AssumeRole, or directly when role_arn is unset."
                        ),
                        auth_profile="api_key",
                    ),
                    ConfigField(
                        name="secret_access_key",
                        type="secret",
                        required=True,
                        description="Base AWS secret access key (Vault KV).",
                        auth_profile="api_key",
                    ),
                    ConfigField(
                        name="external_id",
                        type="secret",
                        required=False,
                        description=(
                            "External ID presented on sts:AssumeRole when the "
                            "role's trust policy requires it (Vault KV)."
                        ),
                        auth_profile="api_key",
                    ),
                    ConfigField(
                        name="session_token",
                        type="secret",
                        required=False,
                        description=(
                            "Optional base session token, for pre-vended "
                            "temporary credentials (Vault KV)."
                        ),
                        auth_profile="api_key",
                    ),
                )
            ),
            capabilities=(
                Capability(
                    name="list_workspaces",
                    display_name="List WorkSpaces",
                    description=(
                        "Enumerate WorkSpaces (optionally scoped to a directory), "
                        "following DescribeWorkspaces NextToken pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_workspace",
                    display_name="Get one WorkSpace",
                    description="Fetch a single WorkSpace by workspace id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="reboot_workspace",
                    display_name="Reboot a WorkSpace",
                    description="Reboot a single WorkSpace (safe power op; action lane).",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="start_workspace",
                    display_name="Start a WorkSpace",
                    description="Start a stopped WorkSpace (action lane).",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="stop_workspace",
                    display_name="Stop a WorkSpace",
                    description="Stop a running WorkSpace (action lane).",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            # VDI power/inventory is not a knowledge corpus: no IngestionSpec.
            ingestion=(),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        region = config.values.get("region")
        if not isinstance(region, str) or not region:
            raise ConfigError("region is required")
        role_arn = config.values.get("role_arn", "")
        if role_arn and not str(role_arn).startswith("arn:aws:iam::"):
            raise ConfigError("role_arn must be an arn:aws:iam::…:role/… ARN")
        max_results = config.values.get("max_results", DEFAULT_MAX_RESULTS)
        try:
            mr = int(max_results)
        except (TypeError, ValueError) as exc:
            raise ConfigError("max_results must be an integer") from exc
        if not (1 <= mr <= MAX_RESULTS_LIMIT):
            raise ConfigError(f"max_results must be between 1 and {MAX_RESULTS_LIMIT}")
        if "access_key_id" not in config.secret_refs:
            raise ConfigError("access_key_id secret ref is required")
        if "secret_access_key" not in config.secret_refs:
            raise ConfigError("secret_access_key secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "region": str(config.values.get("region", "")),
            "directory_id": str(config.values.get("directory_id", "")),
            "objects": [
                {
                    "name": "WorkSpace",
                    "service": "workspaces",
                    "capabilities": [
                        "list_workspaces",
                        "get_workspace",
                        "reboot_workspace",
                        "start_workspace",
                        "stop_workspace",
                    ],
                    "id_field": "workspace_id",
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
        if capability == "list_workspaces":
            max_results = int(
                input.get(
                    "max_results", config.values.get("max_results", DEFAULT_MAX_RESULTS)
                )
            )
            directory_id = input.get(
                "directory_id", config.values.get("directory_id", "")
            )
            return ExecutionPlan(
                plan_id="aws-workspaces-list",
                capability=capability,
                partitions=(PlanPartition(key="workspaces", bounds={}),),
                batch_size=max_results,
                hints={
                    "max_results": max_results,
                    "max_events": input.get("max_events"),
                    "directory_id": str(directory_id) if directory_id else "",
                    "resumable": False,
                },
            )
        if capability == "get_workspace":
            workspace_id = input.get("workspace_id")
            if not isinstance(workspace_id, str) or not workspace_id:
                raise ConfigError("get_workspace requires a non-empty 'workspace_id'")
            return ExecutionPlan(
                plan_id=f"aws-workspaces-get-{workspace_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"workspaces/{workspace_id}",
                        bounds={"workspace_id": workspace_id},
                    ),
                ),
                hints={"workspace_id": workspace_id},
            )
        if capability in ("reboot_workspace", "start_workspace", "stop_workspace"):
            workspace_id = input.get("workspace_id")
            if not isinstance(workspace_id, str) or not workspace_id:
                raise ConfigError(f"{capability} requires a non-empty 'workspace_id'")
            action = capability.split("_", 1)[0]  # reboot|start|stop
            return ExecutionPlan(
                plan_id=f"aws-workspaces-{action}-{workspace_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"workspaces/{workspace_id}/{action}",
                        bounds={"workspace_id": workspace_id},
                    ),
                ),
                hints={"workspace_id": workspace_id, "action": action},
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        region = str(config.values["region"])
        endpoint_url = _clean(config.values.get("endpoint_url"))
        creds = await self._effective_credentials(context, config)
        backend = self._backend_or_default()

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_workspaces":
            async for rec in self._execute_list(
                plan, backend, creds, region, endpoint_url, workspace_ids=()
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_workspace":
            workspace_id = str(plan.hints["workspace_id"])
            found = False
            async for rec in self._execute_list(
                plan, backend, creds, region, endpoint_url,
                workspace_ids=(workspace_id,),
            ):
                found = True
                _guard_poison(rec)
                yield rec
            if not found:
                raise NotFoundError(f"workspace {workspace_id} not found")
            return

        if plan.capability in (
            "reboot_workspace", "start_workspace", "stop_workspace"
        ):
            workspace_id = str(plan.hints["workspace_id"])
            action = str(plan.hints["action"])
            try:
                result = await backend.power_action(
                    creds=creds,
                    region=region,
                    endpoint_url=endpoint_url,
                    action=action,
                    workspace_id=workspace_id,
                )
            except AwsError as exc:
                _raise_for_aws(exc)
            failed = list(result.failed_requests)
            yield {
                "ok": not failed,
                "action": action,
                "workspace_id": workspace_id,
                "failed_requests": failed,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"aws-workspaces-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "workspaces"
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

    def _backend_or_default(self) -> AwsWorkspacesBackend:
        if self._backend is not None:
            return self._backend
        self._backend = _Boto3Backend()
        return self._backend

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

    async def _effective_credentials(
        self, context: RunContext, config: ConnectionConfig
    ) -> AwsCredentials:
        access_key = await self._resolve_secret(context, config, "access_key_id")
        secret_key = await self._resolve_secret(context, config, "secret_access_key")
        if not access_key or not secret_key:
            raise AuthError("base AWS credentials are required")
        session_token = await self._resolve_secret(context, config, "session_token")
        base = AwsCredentials(
            access_key_id=access_key,
            secret_access_key=secret_key,
            session_token=session_token,
        )

        role_arn = _clean(config.values.get("role_arn"))
        if not role_arn:
            return base

        external_id = await self._resolve_secret(context, config, "external_id")
        region = str(config.values["region"])
        endpoint_url = _clean(config.values.get("endpoint_url"))
        session_name = str(
            config.values.get("role_session_name", DEFAULT_ROLE_SESSION_NAME)
        )
        try:
            return await self._backend_or_default().assume_role(
                base=base,
                region=region,
                role_arn=role_arn,
                role_session_name=session_name,
                external_id=external_id,
                endpoint_url=endpoint_url,
            )
        except AwsError as exc:
            _raise_for_aws(exc)

    async def _execute_list(
        self,
        plan: ExecutionPlan,
        backend: AwsWorkspacesBackend,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        *,
        workspace_ids: tuple[str, ...],
    ) -> AsyncIterator[dict[str, Any]]:
        max_results = int(
            plan.hints.get("max_results", DEFAULT_MAX_RESULTS) or DEFAULT_MAX_RESULTS
        )
        cap = _cap(plan.hints.get("max_events"))
        directory_id = plan.hints.get("directory_id") or None
        next_token: str | None = None
        emitted = 0
        while True:
            try:
                page = await backend.describe_workspaces(
                    creds=creds,
                    region=region,
                    endpoint_url=endpoint_url,
                    workspace_ids=workspace_ids,
                    directory_id=directory_id,
                    next_token=next_token,
                    limit=max_results,
                )
            except AwsError as exc:
                _raise_for_aws(exc)
            for ws in page.workspaces:
                if not isinstance(ws, dict):
                    continue
                yield dict(ws)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            next_token = page.next_token
            if not next_token:
                return


# ---------------------------------------------------------------------------
# boto3 backend (real AWS / mock)
# ---------------------------------------------------------------------------


class _Boto3Backend:
    """Default :class:`AwsWorkspacesBackend` on boto3, run in worker threads."""

    async def assume_role(
        self,
        *,
        base: AwsCredentials,
        region: str,
        role_arn: str,
        role_session_name: str,
        external_id: str | None,
        endpoint_url: str | None,
    ) -> AwsCredentials:
        import asyncio  # noqa: PLC0415

        def _call() -> AwsCredentials:
            session = self._session(base, region)
            sts = session.client("sts", endpoint_url=endpoint_url or None)
            kwargs: dict[str, Any] = {
                "RoleArn": role_arn,
                "RoleSessionName": role_session_name,
            }
            if external_id:
                kwargs["ExternalId"] = external_id
            with _translate_aws():
                resp = sts.assume_role(**kwargs)
            c = resp["Credentials"]
            return AwsCredentials(
                access_key_id=c["AccessKeyId"],
                secret_access_key=c["SecretAccessKey"],
                session_token=c["SessionToken"],
            )

        return await asyncio.to_thread(_call)

    async def describe_workspaces(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        workspace_ids: tuple[str, ...],
        directory_id: str | None,
        next_token: str | None,
        limit: int,
    ) -> WorkspacePage:
        import asyncio  # noqa: PLC0415

        def _call() -> WorkspacePage:
            client = self._client(creds, region, endpoint_url)
            kwargs: dict[str, Any] = {"Limit": limit}
            if workspace_ids:
                kwargs["WorkspaceIds"] = list(workspace_ids)
                kwargs.pop("Limit", None)
            if directory_id:
                kwargs["DirectoryId"] = directory_id
            if next_token:
                kwargs["NextToken"] = next_token
            with _translate_aws():
                resp = client.describe_workspaces(**kwargs)
            workspaces = tuple(
                _flatten_workspace(w) for w in resp.get("Workspaces", [])
            )
            return WorkspacePage(
                workspaces=workspaces, next_token=resp.get("NextToken")
            )

        return await asyncio.to_thread(_call)

    async def power_action(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        action: str,
        workspace_id: str,
    ) -> PowerActionResult:
        import asyncio  # noqa: PLC0415

        def _call() -> PowerActionResult:
            client = self._client(creds, region, endpoint_url)
            with _translate_aws():
                if action == "reboot":
                    resp = client.reboot_workspaces(
                        RebootWorkspaceRequests=[{"WorkspaceId": workspace_id}]
                    )
                    failed = resp.get("FailedRequests", [])
                elif action == "start":
                    resp = client.start_workspaces(
                        StartWorkspaceRequests=[{"WorkspaceId": workspace_id}]
                    )
                    failed = resp.get("FailedRequests", [])
                elif action == "stop":
                    resp = client.stop_workspaces(
                        StopWorkspaceRequests=[{"WorkspaceId": workspace_id}]
                    )
                    failed = resp.get("FailedRequests", [])
                else:  # pragma: no cover - guarded upstream
                    raise AwsError("ValidationException", f"bad action {action}")
            return PowerActionResult(
                action=action,
                workspace_id=workspace_id,
                failed_requests=tuple(
                    {
                        "workspace_id": f.get("WorkspaceId", ""),
                        "error_code": f.get("ErrorCode", ""),
                        "error_message": f.get("ErrorMessage", ""),
                    }
                    for f in failed
                ),
            )

        return await asyncio.to_thread(_call)

    def _session(self, creds: AwsCredentials, region: str) -> Any:
        import boto3  # noqa: PLC0415

        return boto3.session.Session(
            aws_access_key_id=creds.access_key_id,
            aws_secret_access_key=creds.secret_access_key,
            aws_session_token=creds.session_token,
            region_name=region,
        )

    def _client(
        self, creds: AwsCredentials, region: str, endpoint_url: str | None
    ) -> Any:
        return self._session(creds, region).client(
            "workspaces", endpoint_url=endpoint_url or None
        )


class _translate_aws:
    """Convert botocore errors into :class:`AwsError`."""

    def __enter__(self) -> _translate_aws:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Literal[False]:
        if exc is None:
            return False
        try:
            from botocore.exceptions import (  # noqa: PLC0415
                BotoCoreError,
                ClientError,
                EndpointConnectionError,
            )
        except Exception:  # pragma: no cover - botocore always present in prod
            return False
        if isinstance(exc, ClientError):
            err = exc.response.get("Error", {})
            meta = exc.response.get("ResponseMetadata", {})
            raise AwsError(
                str(err.get("Code", "Unknown")),
                str(err.get("Message", "")),
                http_status=meta.get("HTTPStatusCode"),
            ) from exc
        if isinstance(exc, EndpointConnectionError):
            raise AwsError("EndpointConnectionError", str(exc)) from exc
        if isinstance(exc, BotoCoreError):
            raise AwsError("BotoCoreError", str(exc)) from exc
        return False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_RATE_LIMIT_CODES = frozenset(
    {"Throttling", "ThrottlingException", "RequestLimitExceeded",
     "TooManyRequestsException"}
)
_TRANSIENT_CODES = frozenset(
    {"RequestTimeout", "InternalError", "InternalFailure", "ServiceUnavailable",
     "InternalServerException", "EndpointConnectionError", "BotoCoreError"}
)
_AUTH_CODES = frozenset(
    {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation",
     "InvalidAccessKeyId", "InvalidClientTokenId", "UnrecognizedClientException",
     "ExpiredToken", "ExpiredTokenException", "SignatureDoesNotMatch",
     "AuthFailure", "InvalidToken"}
)
_NOT_FOUND_CODES = frozenset(
    {"ResourceNotFoundException", "InvalidParameterValuesException",
     "NotFound", "404"}
)


def _raise_for_aws(exc: AwsError) -> NoReturn:
    """Map an :class:`AwsError` onto the SDK error taxonomy (ADR-0003)."""
    code = exc.code
    if code in _RATE_LIMIT_CODES:
        raise RateLimitedError(f"aws throttled: {code}") from exc
    if code in _AUTH_CODES:
        raise AuthError(f"aws auth failed: {code}: {exc}") from exc
    if code in _NOT_FOUND_CODES:
        raise NotFoundError(f"aws resource not found: {code}") from exc
    if code in _TRANSIENT_CODES:
        raise TransientTargetError(f"aws transient: {code}") from exc
    if exc.http_status is not None and (
        _HTTP_SERVER_ERROR_MIN <= int(exc.http_status) < _HTTP_SERVER_ERROR_MAX
    ):
        raise TransientTargetError(f"aws upstream {exc.http_status}: {code}") from exc
    raise TerminalError(f"aws rejected the request: {code}: {exc}") from exc


def _flatten_workspace(ws: dict[str, Any]) -> dict[str, Any]:
    """Project a WorkSpaces DescribeWorkspaces entry into a flat record."""
    props = ws.get("WorkspaceProperties") if isinstance(
        ws.get("WorkspaceProperties"), dict
    ) else {}
    record: dict[str, Any] = {
        "workspace_id": ws.get("WorkspaceId", ""),
        "directory_id": ws.get("DirectoryId", ""),
        "user_name": ws.get("UserName", ""),
        "state": ws.get("State", ""),
        "bundle_id": ws.get("BundleId", ""),
        "ip_address": ws.get("IpAddress", ""),
        "computer_name": ws.get("ComputerName", ""),
        "running_mode": props.get("RunningMode", ""),
        "compute_type": (
            props.get("ComputeTypeName", "")
            if isinstance(props.get("ComputeTypeName"), str)
            else ""
        ),
        "root_volume_gib": props.get("RootVolumeSizeGib", 0),
        "user_volume_gib": props.get("UserVolumeSizeGib", 0),
    }
    # Preserve the poison marker so the guard in execute() can trip on it.
    if ws.get(POISON_MARKER) is True:
        record[POISON_MARKER] = True
    return record


def _cap(max_events: Any) -> int | None:
    return int(max_events) if isinstance(max_events, int) and max_events > 0 else None


def _clean(value: Any) -> str | None:
    """Normalise an optional string config value to ``str | None``."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _guard_poison(record: dict[str, Any]) -> None:
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('workspace_id', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "AwsCredentials",
    "AwsError",
    "AwsWorkspacesBackend",
    "AwsWorkspacesConnector",
    "PowerActionResult",
    "WorkspacePage",
]
