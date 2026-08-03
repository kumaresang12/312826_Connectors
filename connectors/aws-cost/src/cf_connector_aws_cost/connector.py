"""AwsCostConnector — 9-method canonical contract impl (FinOps read lane).

Design notes
------------

* Wave 2 **Cloud cost / billing** connector (AWS Cost Explorer / CUR). FinOps
  metering & advisories — **read-only** by design (the landscape flags
  cost-optimisation *execution* as an uncommitted gap, so there is no action
  lane here).
* All AWS I/O flows through the injectable :class:`AwsCostBackend` Protocol, so
  unit tests inject a ``FakeAwsCostBackend`` and never touch AWS. The
  ``_Boto3Backend`` fallback (boto3 in a worker thread) is only used when the
  runtime hasn't wired an alternative. Point ``endpoint_url`` at a mock for a
  local loop.
* **Auth is STS-assumed, no static keys on the wire** — identical to ``aws-s3``
  / ``aws-compute``: base creds resolved from Vault, ``sts:AssumeRole`` when
  ``role_arn`` is set (with ``external_id`` if the trust policy requires it),
  else base creds used directly. The role should carry only read-only Cost
  Explorer permissions.
* ``get_cost_and_usage`` is BATCH (paginates Cost Explorer's NextPageToken,
  one record per ResultsByTime bucket). ``get_cost_forecast`` is a single
  request/response projection.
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

#: Cost Explorer is a global service pinned to us-east-1.
DEFAULT_REGION = "us-east-1"
DEFAULT_GRANULARITY = "MONTHLY"
DEFAULT_METRIC = "UnblendedCost"
DEFAULT_ROLE_SESSION_NAME = "cf-aws-cost-connector"
_GRANULARITIES = frozenset({"DAILY", "MONTHLY", "HOURLY"})
_DATE_LEN = 10  # YYYY-MM-DD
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
class CostPage:
    """One page of Cost Explorer GetCostAndUsage (ResultsByTime buckets)."""

    results_by_time: tuple[dict[str, Any], ...] = ()
    next_token: str | None = None


class AwsError(Exception):
    """Backend-agnostic AWS failure carrying the AWS error ``code``."""

    def __init__(
        self, code: str, message: str = "", *, http_status: int | None = None
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.http_status = http_status


@runtime_checkable
class AwsCostBackend(Protocol):
    """AWS I/O seam for Cost Explorer. Credentials are passed per call."""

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

    async def get_cost_and_usage(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        time_period: dict[str, str],
        granularity: str,
        metrics: tuple[str, ...],
        group_by: tuple[dict[str, str], ...],
        filter: dict[str, Any] | None,
        next_token: str | None,
    ) -> CostPage: ...

    async def get_cost_forecast(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        time_period: dict[str, str],
        metric: str,
        granularity: str,
    ) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class AwsCostConnector(ConnectorPlugin):
    """AWS Cost Explorer connector (STS-assumed, read-only FinOps)."""

    def __init__(self, *, backend: AwsCostBackend | None = None) -> None:
        self._backend = backend
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="aws-cost",
            version="0.1.0",
            display_name="AWS Cost & Billing (Cost Explorer)",
            description=(
                "FinOps metering & advisories over AWS Cost Explorer / CUR. "
                "get_cost_and_usage paginates ResultsByTime buckets; "
                "get_cost_forecast projects spend forward. Read-only by design "
                "(no action lane). Access is via an STS-assumed read-only IAM "
                "role (no static keys)."
            ),
            vendor="connector-framework",
            config_schema=ConfigSchema(
                fields=(
                    ConfigField(
                        name="region",
                        type="string",
                        required=False,
                        default=DEFAULT_REGION,
                        description="AWS region for the Cost Explorer endpoint (us-east-1).",
                    ),
                    ConfigField(
                        name="role_arn",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "IAM role to assume, e.g. "
                            "arn:aws:iam::<acct>:role/platform-cost-readonly. "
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
                            "Override the Cost Explorer/STS endpoint (a mock for "
                            "local testing). Empty ⇒ real AWS."
                        ),
                    ),
                    ConfigField(
                        name="granularity",
                        type="string",
                        required=False,
                        default=DEFAULT_GRANULARITY,
                        description="Default granularity: DAILY, MONTHLY, or HOURLY.",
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
                    name="get_cost_and_usage",
                    display_name="Get cost and usage",
                    description=(
                        "Fetch cost/usage grouped over a time window, one record "
                        "per ResultsByTime bucket, following NextPageToken."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_cost_forecast",
                    display_name="Get cost forecast",
                    description="Project spend forward over a future time window.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            # FinOps read-only: deliberately no IngestionSpec, no action lane.
            ingestion=(),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        role_arn = config.values.get("role_arn", "")
        if role_arn and not str(role_arn).startswith("arn:aws:iam::"):
            raise ConfigError("role_arn must be an arn:aws:iam::…:role/… ARN")
        granularity = str(config.values.get("granularity", DEFAULT_GRANULARITY)).upper()
        if granularity not in _GRANULARITIES:
            raise ConfigError(f"granularity must be one of {sorted(_GRANULARITIES)}")
        if "access_key_id" not in config.secret_refs:
            raise ConfigError("access_key_id secret ref is required")
        if "secret_access_key" not in config.secret_refs:
            raise ConfigError("secret_access_key secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {
            "region": str(config.values.get("region", DEFAULT_REGION)),
            "objects": [
                {
                    "name": "CostAndUsage",
                    "service": "ce",
                    "capabilities": ["get_cost_and_usage"],
                    "id_field": "time_period_start",
                    "cursor_field": None,
                },
                {
                    "name": "CostForecast",
                    "service": "ce",
                    "capabilities": ["get_cost_forecast"],
                    "id_field": None,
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
        granularity = str(
            input.get("granularity", config.values.get("granularity", DEFAULT_GRANULARITY))
        ).upper()
        if granularity not in _GRANULARITIES:
            raise ConfigError(f"granularity must be one of {sorted(_GRANULARITIES)}")
        time_period = _validate_time_period(input.get("time_period"))

        if capability == "get_cost_and_usage":
            metrics = input.get("metrics") or [DEFAULT_METRIC]
            if not isinstance(metrics, list) or not all(
                isinstance(m, str) and m for m in metrics
            ):
                raise ConfigError("metrics must be a non-empty list of strings")
            group_by = input.get("group_by", [])
            if not isinstance(group_by, list):
                raise ConfigError("group_by must be a list of {type, key} objects")
            return ExecutionPlan(
                plan_id="aws-cost-usage",
                capability=capability,
                partitions=(PlanPartition(key="ce/cost-and-usage", bounds={}),),
                hints={
                    "time_period": time_period,
                    "granularity": granularity,
                    "metrics": metrics,
                    "group_by": group_by,
                    "filter": input.get("filter"),
                    "max_events": input.get("max_events"),
                    "resumable": False,
                },
            )

        if capability == "get_cost_forecast":
            metric = str(input.get("metric", DEFAULT_METRIC))
            return ExecutionPlan(
                plan_id="aws-cost-forecast",
                capability=capability,
                partitions=(PlanPartition(key="ce/forecast", bounds={}),),
                hints={
                    "time_period": time_period,
                    "granularity": granularity,
                    "metric": metric,
                },
            )
        raise ConfigError(f"unknown capability {capability!r}")

    # ---------------- 5. execute ----------------

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        region = str(config.values.get("region", DEFAULT_REGION))
        endpoint_url = _clean(config.values.get("endpoint_url"))
        creds = await self._effective_credentials(context, config)
        backend = self._backend_or_default()

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability == "get_cost_and_usage":
            async for rec in self._execute_cost_and_usage(
                plan, backend, creds, region, endpoint_url
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_cost_forecast":
            try:
                result = await backend.get_cost_forecast(
                    creds=creds,
                    region=region,
                    endpoint_url=endpoint_url,
                    time_period=plan.hints["time_period"],
                    metric=str(plan.hints["metric"]),
                    granularity=str(plan.hints["granularity"]),
                )
            except AwsError as exc:
                _raise_for_aws(exc)
            body = result if isinstance(result, dict) else {}
            _guard_poison(body)
            yield {
                "time_period": plan.hints["time_period"],
                "metric": plan.hints["metric"],
                "forecast": body,
            }
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"aws-cost-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "ce/cost-and-usage"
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

    def _backend_or_default(self) -> AwsCostBackend:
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
        region = str(config.values.get("region", DEFAULT_REGION))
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

    async def _execute_cost_and_usage(
        self,
        plan: ExecutionPlan,
        backend: AwsCostBackend,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
    ) -> AsyncIterator[dict[str, Any]]:
        cap = _cap(plan.hints.get("max_events"))
        group_by = tuple(
            g for g in plan.hints.get("group_by", []) if isinstance(g, dict)
        )
        metrics = tuple(plan.hints.get("metrics", (DEFAULT_METRIC,)))
        next_token: str | None = None
        emitted = 0
        while True:
            try:
                page = await backend.get_cost_and_usage(
                    creds=creds,
                    region=region,
                    endpoint_url=endpoint_url,
                    time_period=plan.hints["time_period"],
                    granularity=str(plan.hints["granularity"]),
                    metrics=metrics,
                    group_by=group_by,
                    filter=plan.hints.get("filter"),
                    next_token=next_token,
                )
            except AwsError as exc:
                _raise_for_aws(exc)
            for bucket in page.results_by_time:
                if not isinstance(bucket, dict):
                    continue
                yield _flatten_bucket(bucket)
                emitted += 1
                if cap is not None and emitted >= cap:
                    return
            next_token = page.next_token
            if not next_token:
                return


# ---------------------------------------------------------------------------
# boto3 backend (real AWS)
# ---------------------------------------------------------------------------


class _Boto3Backend:
    """Default :class:`AwsCostBackend` on top of boto3, run in worker threads."""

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

    async def get_cost_and_usage(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        time_period: dict[str, str],
        granularity: str,
        metrics: tuple[str, ...],
        group_by: tuple[dict[str, str], ...],
        filter: dict[str, Any] | None,
        next_token: str | None,
    ) -> CostPage:
        import asyncio  # noqa: PLC0415

        def _call() -> CostPage:
            client = self._client(creds, region, endpoint_url)
            kwargs: dict[str, Any] = {
                "TimePeriod": {"Start": time_period["start"], "End": time_period["end"]},
                "Granularity": granularity,
                "Metrics": list(metrics),
            }
            if group_by:
                kwargs["GroupBy"] = [
                    {"Type": g.get("type", "DIMENSION"), "Key": g.get("key", "")}
                    for g in group_by
                ]
            if filter:
                kwargs["Filter"] = filter
            if next_token:
                kwargs["NextPageToken"] = next_token
            with _translate_aws():
                resp = client.get_cost_and_usage(**kwargs)
            return CostPage(
                results_by_time=tuple(resp.get("ResultsByTime", [])),
                next_token=resp.get("NextPageToken"),
            )

        return await asyncio.to_thread(_call)

    async def get_cost_forecast(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        time_period: dict[str, str],
        metric: str,
        granularity: str,
    ) -> dict[str, Any]:
        import asyncio  # noqa: PLC0415

        def _call() -> dict[str, Any]:
            client = self._client(creds, region, endpoint_url)
            with _translate_aws():
                resp = client.get_cost_forecast(
                    TimePeriod={
                        "Start": time_period["start"],
                        "End": time_period["end"],
                    },
                    Metric=metric,
                    Granularity=granularity,
                )
            return {
                "total": resp.get("Total", {}),
                "forecast_results_by_time": resp.get("ForecastResultsByTime", []),
            }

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
            "ce", endpoint_url=endpoint_url or None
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
     "TooManyRequestsException", "LimitExceededException"}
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
    {"ResourceNotFoundException", "DataUnavailableException", "NotFound", "404"}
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


def _validate_time_period(value: Any) -> dict[str, str]:
    """Validate the caller's {start, end} window (both YYYY-MM-DD)."""
    if not isinstance(value, dict):
        raise ConfigError("time_period is required as {start, end} (YYYY-MM-DD)")
    start = value.get("start")
    end = value.get("end")
    for label, date in (("start", start), ("end", end)):
        if not isinstance(date, str) or len(date) != _DATE_LEN:
            raise ConfigError(f"time_period.{label} must be a YYYY-MM-DD date")
    if str(start) >= str(end):
        raise ConfigError("time_period.start must be before time_period.end")
    return {"start": str(start), "end": str(end)}


def _flatten_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    """Project a Cost Explorer ResultsByTime bucket into a flat record."""
    period = bucket.get("TimePeriod") if isinstance(bucket.get("TimePeriod"), dict) else {}
    record: dict[str, Any] = {
        "time_period_start": period.get("Start", ""),
        "time_period_end": period.get("End", ""),
        "estimated": bool(bucket.get("Estimated", False)),
        "total": bucket.get("Total", {}),
        "groups": bucket.get("Groups", []),
    }
    # Preserve the poison marker so the guard in execute() can trip on it.
    if bucket.get(POISON_MARKER) is True:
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
            f"poison record encountered: {record.get('time_period_start', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "AwsCostBackend",
    "AwsCostConnector",
    "AwsCredentials",
    "AwsError",
    "CostPage",
]
