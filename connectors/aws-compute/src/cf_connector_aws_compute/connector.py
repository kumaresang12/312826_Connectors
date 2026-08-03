"""AwsComputeConnector — 9-method canonical contract impl (AWS breadth lane).

Design notes
------------

* Companion to ``aws-s3``: this connector broadens AWS coverage to **EC2**
  (compute inventory) and **EventBridge** (event rules + emit), the other two
  services called out in the integration landscape's AWS row.
* All AWS I/O flows through the injectable :class:`AwsComputeBackend` Protocol,
  so unit tests inject a ``FakeAwsComputeBackend`` and never touch AWS. The
  ``_Boto3Backend`` fallback (boto3 in a worker thread) is only used when the
  runtime hasn't wired an alternative. Point ``endpoint_url`` at LocalStack for
  a live local loop.
* **Auth is STS-assumed, no static keys on the wire** — identical to ``aws-s3``:
  base creds resolved from Vault, ``sts:AssumeRole`` when ``role_arn`` is set
  (with ``external_id`` if the trust policy requires it), else base creds used
  directly.
* Read capabilities (``list_instances``, ``get_instance``, ``list_rules``)
  paginate via each service's ``NextToken``. ``put_events`` is the single
  *action* capability (EventBridge PutEvents) — a bounded, side-effecting write.
* AWS/botocore error codes map onto the SDK error taxonomy (ADR-0003).
* ``POISON_MARKER`` in an emitted record trips ``TerminalError``.
"""

from __future__ import annotations

import json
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

DEFAULT_MAX_RESULTS = 100
#: EC2 DescribeInstances caps MaxResults at 1000; EventBridge ListRules at 100.
MAX_RESULTS_LIMIT = 1000
DEFAULT_EVENT_BUS = "default"
DEFAULT_ROLE_SESSION_NAME = "cf-aws-compute-connector"
_HTTP_SERVER_ERROR_MIN = 500
_HTTP_SERVER_ERROR_MAX = 600
#: Cap on entries accepted in a single put_events call (EventBridge hard limit).
MAX_PUT_ENTRIES = 10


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
class InstancePage:
    """One page of EC2 DescribeInstances (flattened instances)."""

    instances: tuple[dict[str, Any], ...] = ()
    next_token: str | None = None


@dataclass(frozen=True, slots=True)
class RulePage:
    """One page of EventBridge ListRules."""

    rules: tuple[dict[str, Any], ...] = ()
    next_token: str | None = None


@dataclass(frozen=True, slots=True)
class PutEventsResult:
    """Outcome of an EventBridge PutEvents call."""

    failed_entry_count: int = 0
    entries: tuple[dict[str, Any], ...] = ()


class AwsError(Exception):
    """Backend-agnostic AWS failure carrying the AWS error ``code``."""

    def __init__(
        self, code: str, message: str = "", *, http_status: int | None = None
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.http_status = http_status


@runtime_checkable
class AwsComputeBackend(Protocol):
    """AWS I/O seam for EC2 + EventBridge. Credentials are passed per call."""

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

    async def describe_instances(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        instance_ids: tuple[str, ...],
        next_token: str | None,
        max_results: int,
    ) -> InstancePage: ...

    async def list_rules(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        event_bus_name: str,
        name_prefix: str | None,
        next_token: str | None,
        limit: int,
    ) -> RulePage: ...

    async def put_events(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        entries: tuple[dict[str, Any], ...],
    ) -> PutEventsResult: ...


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class AwsComputeConnector(ConnectorPlugin):
    """AWS EC2 + EventBridge connector (STS-assumed)."""

    def __init__(self, *, backend: AwsComputeBackend | None = None) -> None:
        self._backend = backend
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="aws-compute",
            version="0.1.0",
            display_name="AWS Compute (EC2 + EventBridge)",
            description=(
                "AWS breadth connector companion to aws-s3: EC2 instance "
                "inventory (list_instances / get_instance) and EventBridge "
                "rules (list_rules) plus event emission (put_events, the action "
                "lane). Access is via an STS-assumed IAM role (no static keys); "
                "point endpoint_url at LocalStack for a local loop."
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
                        name="role_arn",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "IAM role to assume for access, e.g. "
                            "arn:aws:iam::<acct>:role/platform-ec2-readonly. "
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
                            "Override the EC2/EventBridge/STS endpoint "
                            "(LocalStack for local testing). Empty ⇒ real AWS."
                        ),
                    ),
                    ConfigField(
                        name="event_bus_name",
                        type="string",
                        required=False,
                        default=DEFAULT_EVENT_BUS,
                        description="EventBridge event bus for list_rules/put_events.",
                    ),
                    ConfigField(
                        name="max_results",
                        type="integer",
                        required=False,
                        default=DEFAULT_MAX_RESULTS,
                        description="Items requested per describe/list page.",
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
                    name="list_instances",
                    display_name="List EC2 instances",
                    description=(
                        "Enumerate EC2 instances (flattened from reservations), "
                        "following DescribeInstances NextToken pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_instance",
                    display_name="Get one EC2 instance",
                    description="Fetch a single EC2 instance by instance id.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
                Capability(
                    name="list_rules",
                    display_name="List EventBridge rules",
                    description=(
                        "Enumerate EventBridge rules on the configured bus, "
                        "following ListRules NextToken pagination."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="put_events",
                    display_name="Put EventBridge events",
                    description=(
                        "Emit up to 10 events onto the configured EventBridge "
                        "bus (the action lane; a bounded side-effecting write)."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            # Compute inventory / event control is not a knowledge corpus:
            # deliberately no IngestionSpec.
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
            "event_bus_name": str(
                config.values.get("event_bus_name", DEFAULT_EVENT_BUS)
            ),
            "objects": [
                {
                    "name": "Instance",
                    "service": "ec2",
                    "capabilities": ["list_instances", "get_instance"],
                    "id_field": "instance_id",
                    "cursor_field": None,
                },
                {
                    "name": "Rule",
                    "service": "events",
                    "capabilities": ["list_rules", "put_events"],
                    "id_field": "name",
                    "cursor_field": None,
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
        max_results = int(
            input.get("max_results", config.values.get("max_results", DEFAULT_MAX_RESULTS))
        )
        max_events = input.get("max_events")
        if capability == "list_instances":
            return ExecutionPlan(
                plan_id="aws-ec2-instances",
                capability=capability,
                partitions=(PlanPartition(key="ec2/instances", bounds={}),),
                batch_size=max_results,
                hints={
                    "max_results": max_results,
                    "max_events": max_events,
                    "resumable": False,
                },
            )
        if capability == "get_instance":
            instance_id = input.get("instance_id")
            if not isinstance(instance_id, str) or not instance_id:
                raise ConfigError("get_instance requires a non-empty 'instance_id'")
            return ExecutionPlan(
                plan_id=f"aws-ec2-get-{instance_id}",
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=f"ec2/{instance_id}", bounds={"instance_id": instance_id}
                    ),
                ),
                hints={"instance_id": instance_id},
            )
        if capability == "list_rules":
            name_prefix = input.get("name_prefix")
            return ExecutionPlan(
                plan_id="aws-events-rules",
                capability=capability,
                partitions=(PlanPartition(key="events/rules", bounds={}),),
                batch_size=max_results,
                hints={
                    "max_results": max_results,
                    "max_events": max_events,
                    "name_prefix": name_prefix,
                    "resumable": False,
                },
            )
        if capability == "put_events":
            entries = input.get("entries")
            if not isinstance(entries, list) or not entries:
                raise ConfigError(
                    "put_events requires a non-empty 'entries' list of "
                    "{source, detail_type, detail} objects"
                )
            if len(entries) > MAX_PUT_ENTRIES:
                raise ConfigError(
                    f"put_events accepts at most {MAX_PUT_ENTRIES} entries per call"
                )
            return ExecutionPlan(
                plan_id="aws-events-put",
                capability=capability,
                partitions=(PlanPartition(key="events/put", bounds={}),),
                hints={"entries": entries},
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
        event_bus = str(config.values.get("event_bus_name", DEFAULT_EVENT_BUS))
        creds = await self._effective_credentials(context, config)
        backend = self._backend_or_default()

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "list_instances":
            async for rec in self._execute_list_instances(
                plan, backend, creds, region, endpoint_url, instance_ids=()
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_instance":
            instance_id = str(plan.hints["instance_id"])
            found = False
            async for rec in self._execute_list_instances(
                plan, backend, creds, region, endpoint_url,
                instance_ids=(instance_id,),
            ):
                found = True
                _guard_poison(rec)
                yield rec
            if not found:
                raise NotFoundError(f"ec2 instance {instance_id} not found")
            return

        if plan.capability == "list_rules":
            async for rec in self._execute_list_rules(
                plan, backend, creds, region, endpoint_url, event_bus
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "put_events":
            entries = _normalize_entries(plan.hints["entries"], event_bus)
            try:
                result = await backend.put_events(
                    creds=creds,
                    region=region,
                    endpoint_url=endpoint_url,
                    entries=entries,
                )
            except AwsError as exc:
                _raise_for_aws(exc)
            yield {
                "failed_entry_count": result.failed_entry_count,
                "entries": list(result.entries),
                "submitted": len(entries),
                "event_bus_name": event_bus,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"aws-compute-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "ec2/instances"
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

    def _backend_or_default(self) -> AwsComputeBackend:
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

    async def _execute_list_instances(
        self,
        plan: ExecutionPlan,
        backend: AwsComputeBackend,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        *,
        instance_ids: tuple[str, ...],
    ) -> AsyncIterator[dict[str, Any]]:
        max_results = int(
            plan.hints.get("max_results", DEFAULT_MAX_RESULTS) or DEFAULT_MAX_RESULTS
        )
        cap = _cap(plan.hints.get("max_events"))
        next_token: str | None = None
        emitted = 0
        while True:
            try:
                page = await backend.describe_instances(
                    creds=creds,
                    region=region,
                    endpoint_url=endpoint_url,
                    instance_ids=instance_ids,
                    next_token=next_token,
                    max_results=max_results,
                )
            except AwsError as exc:
                _raise_for_aws(exc)
            for inst in page.instances:
                if not isinstance(inst, dict):
                    continue
                yield dict(inst)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            next_token = page.next_token
            if not next_token:
                return

    async def _execute_list_rules(
        self,
        plan: ExecutionPlan,
        backend: AwsComputeBackend,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        event_bus: str,
    ) -> AsyncIterator[dict[str, Any]]:
        max_results = int(
            plan.hints.get("max_results", DEFAULT_MAX_RESULTS) or DEFAULT_MAX_RESULTS
        )
        cap = _cap(plan.hints.get("max_events"))
        name_prefix = plan.hints.get("name_prefix")
        name_prefix = str(name_prefix) if isinstance(name_prefix, str) and name_prefix else None
        next_token: str | None = None
        emitted = 0
        while True:
            try:
                page = await backend.list_rules(
                    creds=creds,
                    region=region,
                    endpoint_url=endpoint_url,
                    event_bus_name=event_bus,
                    name_prefix=name_prefix,
                    next_token=next_token,
                    limit=max_results,
                )
            except AwsError as exc:
                _raise_for_aws(exc)
            for rule in page.rules:
                if not isinstance(rule, dict):
                    continue
                yield dict(rule)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            next_token = page.next_token
            if not next_token:
                return


# ---------------------------------------------------------------------------
# boto3 backend (real AWS / LocalStack)
# ---------------------------------------------------------------------------


class _Boto3Backend:
    """Default :class:`AwsComputeBackend` on top of boto3, run in worker threads."""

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

    async def describe_instances(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        instance_ids: tuple[str, ...],
        next_token: str | None,
        max_results: int,
    ) -> InstancePage:
        import asyncio  # noqa: PLC0415

        def _call() -> InstancePage:
            client = self._client(creds, region, endpoint_url, "ec2")
            kwargs: dict[str, Any] = {"MaxResults": max_results}
            if instance_ids:
                kwargs["InstanceIds"] = list(instance_ids)
                # InstanceIds and MaxResults are mutually exclusive in the API.
                kwargs.pop("MaxResults", None)
            if next_token:
                kwargs["NextToken"] = next_token
            with _translate_aws():
                resp = client.describe_instances(**kwargs)
            instances = tuple(
                _flatten_instance(i)
                for r in resp.get("Reservations", [])
                for i in r.get("Instances", [])
            )
            return InstancePage(
                instances=instances, next_token=resp.get("NextToken")
            )

        return await asyncio.to_thread(_call)

    async def list_rules(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        event_bus_name: str,
        name_prefix: str | None,
        next_token: str | None,
        limit: int,
    ) -> RulePage:
        import asyncio  # noqa: PLC0415

        def _call() -> RulePage:
            client = self._client(creds, region, endpoint_url, "events")
            kwargs: dict[str, Any] = {
                "EventBusName": event_bus_name,
                "Limit": min(limit, 100),
            }
            if name_prefix:
                kwargs["NamePrefix"] = name_prefix
            if next_token:
                kwargs["NextToken"] = next_token
            with _translate_aws():
                resp = client.list_rules(**kwargs)
            rules = tuple(
                {
                    "name": r.get("Name", ""),
                    "arn": r.get("Arn", ""),
                    "state": r.get("State", ""),
                    "description": r.get("Description", ""),
                    "schedule_expression": r.get("ScheduleExpression", ""),
                    "event_pattern": r.get("EventPattern", ""),
                    "event_bus_name": r.get("EventBusName", event_bus_name),
                }
                for r in resp.get("Rules", [])
            )
            return RulePage(rules=rules, next_token=resp.get("NextToken"))

        return await asyncio.to_thread(_call)

    async def put_events(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        entries: tuple[dict[str, Any], ...],
    ) -> PutEventsResult:
        import asyncio  # noqa: PLC0415

        def _call() -> PutEventsResult:
            client = self._client(creds, region, endpoint_url, "events")
            api_entries = [
                {
                    "Source": e["source"],
                    "DetailType": e["detail_type"],
                    "Detail": e["detail"],
                    "EventBusName": e["event_bus_name"],
                }
                for e in entries
            ]
            with _translate_aws():
                resp = client.put_events(Entries=api_entries)
            out = tuple(
                {
                    "event_id": e.get("EventId", ""),
                    "error_code": e.get("ErrorCode", ""),
                    "error_message": e.get("ErrorMessage", ""),
                }
                for e in resp.get("Entries", [])
            )
            return PutEventsResult(
                failed_entry_count=int(resp.get("FailedEntryCount", 0)),
                entries=out,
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
        self, creds: AwsCredentials, region: str, endpoint_url: str | None, service: str
    ) -> Any:
        return self._session(creds, region).client(
            service, endpoint_url=endpoint_url or None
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
     "TooManyRequestsException", "SlowDown"}
)
_TRANSIENT_CODES = frozenset(
    {"RequestTimeout", "InternalError", "InternalFailure", "ServiceUnavailable",
     "EndpointConnectionError", "BotoCoreError"}
)
_AUTH_CODES = frozenset(
    {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation",
     "InvalidAccessKeyId", "InvalidClientTokenId", "UnrecognizedClientException",
     "ExpiredToken", "ExpiredTokenException", "SignatureDoesNotMatch",
     "AuthFailure", "InvalidToken"}
)
_NOT_FOUND_CODES = frozenset(
    {"InvalidInstanceID.NotFound", "ResourceNotFoundException",
     "InvalidInstanceID.Malformed", "NotFound", "404"}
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


def _flatten_instance(inst: dict[str, Any]) -> dict[str, Any]:
    """Project an EC2 instance into a flat record."""
    state = inst.get("State") if isinstance(inst.get("State"), dict) else {}
    tags = {
        t.get("Key"): t.get("Value")
        for t in inst.get("Tags", [])
        if isinstance(t, dict) and "Key" in t
    }
    return {
        "instance_id": inst.get("InstanceId", ""),
        "instance_type": inst.get("InstanceType", ""),
        "state": state.get("Name", ""),
        "private_ip": inst.get("PrivateIpAddress", ""),
        "public_ip": inst.get("PublicIpAddress", ""),
        "availability_zone": (
            inst.get("Placement", {}).get("AvailabilityZone", "")
            if isinstance(inst.get("Placement"), dict)
            else ""
        ),
        "launch_time": _iso(inst.get("LaunchTime")),
        "image_id": inst.get("ImageId", ""),
        "vpc_id": inst.get("VpcId", ""),
        "subnet_id": inst.get("SubnetId", ""),
        "name": tags.get("Name", ""),
        "tags": tags,
    }


def _normalize_entries(
    entries: list[Any], event_bus: str
) -> tuple[dict[str, Any], ...]:
    """Validate + normalize caller entries into the put_events shape.

    Each entry needs ``source`` and ``detail_type``; ``detail`` may be a JSON
    string or an object (serialized to JSON). ``event_bus_name`` defaults to
    the connection's configured bus.
    """
    out: list[dict[str, Any]] = []
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            raise ConfigError(f"put_events entry #{i} must be an object")
        source = e.get("source")
        detail_type = e.get("detail_type") or e.get("detailType")
        if not isinstance(source, str) or not source:
            raise ConfigError(f"put_events entry #{i} requires a 'source'")
        if not isinstance(detail_type, str) or not detail_type:
            raise ConfigError(f"put_events entry #{i} requires a 'detail_type'")
        detail = e.get("detail", {})
        if not isinstance(detail, str):
            detail = json.dumps(detail)
        out.append(
            {
                "source": source,
                "detail_type": detail_type,
                "detail": detail,
                "event_bus_name": str(e.get("event_bus_name") or event_bus),
            }
        )
    return tuple(out)


def _cap(max_events: Any) -> int | None:
    return int(max_events) if isinstance(max_events, int) and max_events > 0 else None


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if value is not None else ""


def _clean(value: Any) -> str | None:
    """Normalise an optional string config value to ``str | None``."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _guard_poison(record: dict[str, Any]) -> None:
    if record.get(POISON_MARKER) is True:
        raise TerminalError(
            f"poison record encountered: {record.get('instance_id', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "AwsComputeBackend",
    "AwsComputeConnector",
    "AwsCredentials",
    "AwsError",
    "InstancePage",
    "PutEventsResult",
    "RulePage",
]
