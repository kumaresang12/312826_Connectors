"""S3Connector — 9-method canonical contract impl (batch object lane).

Design notes
------------

* All AWS I/O flows through the injectable :class:`AwsBackend` Protocol,
  so unit tests inject a ``FakeAwsBackend`` and never touch AWS. The
  ``_Boto3Backend`` fallback (boto3 in a worker thread) is only used when
  the runtime hasn't wired an alternative.
* **Auth is STS-assumed, no static keys on the wire.** Base credentials
  (an access key + secret that the target role's trust policy allows to
  assume it) are resolved from Vault at run time; when ``role_arn`` is
  set the connector calls ``sts:AssumeRole`` (presenting ``external_id``
  when the role requires it) and uses the returned short-lived creds for
  every S3 call. With no ``role_arn`` the base creds are used directly
  (e.g. a pre-vended session).
* ``list_objects`` paginates a prefix and emits object metadata; it does
  not persist a cursor. ``sync_objects`` is the resumable batch lane: it
  loads a checkpoint (continuation token + ``LastModified`` high-water
  mark), emits only objects newer than the watermark, and persists the
  checkpoint per page — the postgres-cdc pattern applied to S3.
* ``get_object`` fetches a single object's body (base64, size-capped) for
  on-demand reads.
* AWS/botocore error codes map onto the SDK error taxonomy (ADR-0003) so
  the runtime retries throttling/5xx and DLQs auth/not-found.
* ``POISON_MARKER`` in an emitted record trips ``TerminalError`` — the
  same DLQ e2e affordance the salesforce/github reference connectors use.
"""

from __future__ import annotations

import base64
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

DEFAULT_MAX_KEYS = 1000
#: S3's hard ceiling on ``MaxKeys`` per ``ListObjectsV2`` page.
MAX_KEYS_LIMIT = 1000
DEFAULT_ROLE_SESSION_NAME = "cf-s3-connector"
#: HTTP 5xx range treated as transient upstream failures.
_HTTP_SERVER_ERROR_MIN = 500
_HTTP_SERVER_ERROR_MAX = 600
#: Cap on a single object's body returned by ``get_object`` (1 MiB). Keeps
#: run payloads bounded; larger objects surface truncated with a flag.
DEFAULT_MAX_OBJECT_BYTES = 1_048_576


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
class ListResult:
    """One page of a ``ListObjectsV2`` call."""

    objects: tuple[dict[str, Any], ...] = ()
    common_prefixes: tuple[str, ...] = ()
    is_truncated: bool = False
    next_continuation_token: str | None = None


@dataclass(frozen=True, slots=True)
class GetResult:
    """The (size-capped) body + metadata of one object."""

    key: str
    content_type: str
    size: int
    etag: str
    last_modified: str
    body: bytes
    truncated: bool = False


class AwsError(Exception):
    """Backend-agnostic AWS failure carrying the AWS error ``code``.

    The real boto3 backend translates ``botocore.exceptions.ClientError``
    (and connection errors) into this so error-taxonomy mapping lives in
    one connector-side place and stays fully testable without botocore.
    """

    def __init__(
        self, code: str, message: str = "", *, http_status: int | None = None
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.http_status = http_status


@runtime_checkable
class AwsBackend(Protocol):
    """AWS I/O seam. Credentials are passed explicitly per call because
    they're resolved (and possibly STS-assumed) per run, so the backend
    holds no long-lived client."""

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

    async def list_objects_v2(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        bucket: str,
        prefix: str,
        continuation_token: str | None,
        start_after: str | None,
        max_keys: int,
        delimiter: str | None,
    ) -> ListResult: ...

    async def get_object(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        bucket: str,
        key: str,
        max_bytes: int,
    ) -> GetResult: ...

    async def head_bucket(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        bucket: str,
    ) -> None: ...


# ---------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------


class S3Connector(ConnectorPlugin):
    """AWS S3 batch object connector (STS-assumed, read-only)."""

    def __init__(self, *, backend: AwsBackend | None = None) -> None:
        # backend is None by default; the runtime instantiates the plugin
        # via the zero-arg constructor. Tests inject a fake.
        self._backend = backend
        # Set during execute() so checkpoint() (which only gets context)
        # can return the right partition's latest checkpoint.
        self._last_plan_id: str | None = None
        self._last_partition_key: str | None = None

    # ---------------- 1. spec ----------------

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="aws-s3",
            version="0.1.0",
            display_name="AWS S3",
            description=(
                "Batch object connector for AWS S3. Lists and reads objects "
                "under a bucket/prefix via an STS-assumed IAM role (no static "
                "keys). sync_objects is resumable via a continuation-token + "
                "LastModified checkpoint; get_object fetches a single object."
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
                        name="bucket",
                        type="string",
                        required=True,
                        description="Target S3 bucket name.",
                    ),
                    ConfigField(
                        name="prefix",
                        type="string",
                        required=False,
                        default="",
                        description="Key prefix to scope listing, e.g. ingest/.",
                    ),
                    ConfigField(
                        name="role_arn",
                        type="string",
                        required=False,
                        default="",
                        description=(
                            "IAM role to assume for access, e.g. "
                            "arn:aws:iam::<acct>:role/platform-s3-readonly. "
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
                            "Override the S3/STS endpoint (MinIO / LocalStack "
                            "for local testing). Empty ⇒ real AWS."
                        ),
                    ),
                    ConfigField(
                        name="max_keys",
                        type="integer",
                        required=False,
                        default=DEFAULT_MAX_KEYS,
                        description="Objects requested per ListObjectsV2 page.",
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
                    name="list_objects",
                    display_name="List objects",
                    description=(
                        "Paginate objects under the configured bucket/prefix "
                        "and emit their metadata. Honours start_after, "
                        "max_keys and max_events. Not resumable."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="sync_objects",
                    display_name="Sync objects (incremental)",
                    description=(
                        "Resumable incremental listing: emits objects with "
                        "LastModified after the persisted watermark and "
                        "checkpoints the continuation token + watermark per "
                        "page. The batch ingestion lane."
                    ),
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
                Capability(
                    name="get_object",
                    display_name="Get one object",
                    description=(
                        "Fetch a single object's body (base64, size-capped) "
                        "and metadata by key."
                    ),
                    mode=CapabilityMode.REQUEST_RESPONSE,
                    traits=frozenset(),
                ),
            ),
            # Workstream C: expose a bucket/prefix as an Enterprise Memory
            # corpus. sync_objects pages object metadata and keys the delta on
            # each object's monotonic ``last_modified`` (upsert by ``key``).
            # When the ingestion adapter drives it (``include_body``), the lane
            # hydrates each object's body inline (get_object + UTF-8 decode) so
            # the pipeline parses/chunks real content; a plain sync_objects call
            # stays metadata-only.
            ingestion=(
                IngestionSpec(
                    corpus="objects",
                    capability="sync_objects",
                    cursor_field="last_modified",
                    doc_id_field="key",
                    body_field="body",
                    # Per-object content-type drives parser selection: the
                    # hydrated record carries S3's ``content_type``, which the
                    # ingestion adapter normalises to html/markdown/plain (or
                    # flags binary → skipped). ``body_mime`` is the fallback
                    # when the object has no/empty content-type.
                    body_mime="text/plain",
                    mime_field="content_type",
                    # A consumer that only received object *metadata* (a
                    # sync_objects run without ``include_body``, delivered as an
                    # event) can fetch each body itself through ``get_object``
                    # rather than needing the run to have carried it. That keeps
                    # object bytes off the event transport entirely, so object
                    # size stops bounding whether a document can be ingested.
                    fetch_capability="get_object",
                    acl_field=None,
                    sensitivity_default=DataClass.INTERNAL,
                    citation=CitationSpec(
                        url="key",
                        title="key",
                        updated_at="last_modified",
                    ),
                ),
            ),
            min_sdk_version="0.1.0",
        )

    # ---------------- 2. validate ----------------

    async def validate(self, config: ConnectionConfig) -> None:
        region = config.values.get("region")
        if not isinstance(region, str) or not region:
            raise ConfigError("region is required")
        bucket = config.values.get("bucket")
        if not isinstance(bucket, str) or not bucket:
            raise ConfigError("bucket is required")
        prefix = config.values.get("prefix", "")
        if not isinstance(prefix, str):
            raise ConfigError("prefix must be a string")
        role_arn = config.values.get("role_arn", "")
        if role_arn and not str(role_arn).startswith("arn:aws:iam::"):
            raise ConfigError("role_arn must be an arn:aws:iam::…:role/… ARN")
        max_keys = config.values.get("max_keys", DEFAULT_MAX_KEYS)
        try:
            mk = int(max_keys)
        except (TypeError, ValueError) as exc:
            raise ConfigError("max_keys must be an integer") from exc
        if not (1 <= mk <= MAX_KEYS_LIMIT):
            raise ConfigError(f"max_keys must be between 1 and {MAX_KEYS_LIMIT}")
        # Base credentials must be declared as secret refs — never inline.
        if "access_key_id" not in config.secret_refs:
            raise ConfigError("access_key_id secret ref is required")
        if "secret_access_key" not in config.secret_refs:
            raise ConfigError("secret_access_key secret ref is required")

    # ---------------- 3. discover ----------------

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        # Static catalog. The 9-method ``discover(config)`` carries no
        # RunContext, so it can't resolve the Vault-held credentials a live
        # probe would need — mirror the github reference connector and
        # describe the configured target instead. A live bucket walk
        # belongs on ``list_objects`` / ``sync_objects`` (which do get a
        # context + resolver).
        region = str(config.values.get("region", ""))
        bucket = str(config.values.get("bucket", ""))
        prefix = str(config.values.get("prefix", ""))
        return {
            "bucket": bucket,
            "region": region,
            "prefix": prefix,
            "objects": [
                {
                    "name": f"s3://{bucket}/{prefix}" if bucket else "",
                    "type": "object_prefix",
                    "capabilities": ["list_objects", "sync_objects", "get_object"],
                    "id_field": "key",
                    "cursor_field": "last_modified",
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
        bucket = str(config.values.get("bucket", ""))
        prefix = str(input.get("prefix", config.values.get("prefix", "")))

        if capability in ("list_objects", "sync_objects"):
            max_keys = int(
                input.get("max_keys", config.values.get("max_keys", DEFAULT_MAX_KEYS))
            )
            max_events = input.get("max_events")
            start_after = input.get("start_after")
            resumable = capability == "sync_objects"
            # The ingestion adapter sets ``include_body`` so this lane hydrates
            # each object's body (get_object + decode) inline — turning the
            # metadata listing into full documents the pipeline can chunk. A
            # plain ``sync_objects``/``list_objects`` call leaves it False and
            # stays metadata-only (cheap, no per-object GET).
            include_body = bool(input.get("include_body", False))
            # sync_objects uses a STABLE plan_id so its watermark persists
            # across runs (the postgres-cdc slot pattern). list_objects is
            # one-shot, so its id can vary.
            plan_id = (
                f"s3-sync-{bucket}-{prefix or 'root'}"
                if resumable
                else f"s3-list-{bucket}-{prefix or 'root'}"
            )
            return ExecutionPlan(
                plan_id=plan_id,
                capability=capability,
                partitions=(
                    PlanPartition(
                        key=prefix or "root",
                        bounds={"prefix": prefix, "start_after": start_after},
                    ),
                ),
                batch_size=max_keys,
                hints={
                    "prefix": prefix,
                    "max_keys": max_keys,
                    "max_events": max_events,
                    "start_after": start_after,
                    "resumable": resumable,
                    "include_body": include_body,
                    "max_bytes": int(
                        input.get("max_bytes", DEFAULT_MAX_OBJECT_BYTES)
                    ),
                },
            )

        if capability == "get_object":
            key = input.get("key")
            if not isinstance(key, str) or not key:
                raise ConfigError("get_object requires a non-empty 'key'")
            max_bytes = int(input.get("max_bytes", DEFAULT_MAX_OBJECT_BYTES))
            return ExecutionPlan(
                plan_id=f"s3-get-{bucket}-{key}",
                capability=capability,
                partitions=(PlanPartition(key=key, bounds={"key": key}),),
                hints={"key": key, "max_bytes": max_bytes},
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
        bucket = str(config.values["bucket"])
        endpoint_url = _clean(config.values.get("endpoint_url"))
        creds = await self._effective_credentials(context, config)
        backend = self._backend_or_default()

        self._last_plan_id = plan.plan_id
        self._last_partition_key = plan.partitions[0].key

        if plan.capability in ("list_objects", "sync_objects"):
            async for rec in self._execute_list(
                context, config, plan, backend, creds, region, bucket, endpoint_url
            ):
                _guard_poison(rec)
                yield rec
            return

        if plan.capability == "get_object":
            key = plan.hints["key"]
            max_bytes = int(plan.hints.get("max_bytes", DEFAULT_MAX_OBJECT_BYTES))
            try:
                got = await backend.get_object(
                    creds=creds,
                    region=region,
                    endpoint_url=endpoint_url,
                    bucket=bucket,
                    key=key,
                    max_bytes=max_bytes,
                )
            except AwsError as exc:
                _raise_for_aws(exc)
            rec = _object_body_record(got)
            _guard_poison(rec)
            yield rec
            return

        raise ConfigError(f"unknown capability {plan.capability!r}")

    # ---------------- 6. checkpoint ----------------

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        plan_id = self._last_plan_id or context.attributes.get(
            "plan_id", f"s3-{context.run_id}"
        )
        partition_key = self._last_partition_key or context.attributes.get(
            "partition_key", "root"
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
        # Validate-only: health() gets no RunContext, so it cannot resolve
        # secrets to actually reach AWS. Structural validation keeps it
        # fast and side-effect free; a live HeadBucket probe belongs on a
        # context-carrying path.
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

    def _backend_or_default(self) -> AwsBackend:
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
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
        backend: AwsBackend,
        creds: AwsCredentials,
        region: str,
        bucket: str,
        endpoint_url: str | None,
    ) -> AsyncIterator[dict[str, Any]]:
        prefix = str(plan.hints.get("prefix", ""))
        max_keys = int(plan.hints.get("max_keys", DEFAULT_MAX_KEYS) or DEFAULT_MAX_KEYS)
        max_events = plan.hints.get("max_events")
        cap = int(max_events) if isinstance(max_events, int) and max_events > 0 else None
        resumable = bool(plan.hints.get("resumable"))
        include_body = bool(plan.hints.get("include_body", False))
        body_max_bytes = int(plan.hints.get("max_bytes", DEFAULT_MAX_OBJECT_BYTES))
        partition_key = plan.partitions[0].key

        # Resume: load the persisted checkpoint (watermark + in-flight
        # continuation token). Non-resumable list starts fresh but still
        # honours an explicit start_after from the caller.
        watermark: datetime | None = None
        continuation_token: str | None = None
        base_sequence = 0
        start_after = plan.hints.get("start_after")
        if resumable and context.checkpoint is not None:
            latest = await context.checkpoint.load(
                plan_id=plan.plan_id, partition_key=partition_key
            )
            if latest is not None:
                base_sequence = latest.sequence
                cursor = _decode_token(latest.token)
                watermark = _parse_dt(cursor.get("last_modified"))
                continuation_token = cursor.get("continuation_token") or None

        emitted = 0
        max_lm = watermark
        page_index = 0
        while True:
            try:
                page = await backend.list_objects_v2(
                    creds=creds,
                    region=region,
                    endpoint_url=endpoint_url,
                    bucket=bucket,
                    prefix=prefix,
                    continuation_token=continuation_token,
                    start_after=(start_after if continuation_token is None else None),
                    max_keys=max_keys,
                    delimiter=None,
                )
            except AwsError as exc:
                _raise_for_aws(exc)

            for obj in page.objects:
                lm = _parse_dt(obj.get("last_modified"))
                # Incremental filter: skip objects at/older than the
                # watermark on the resumable lane.
                if (
                    resumable
                    and watermark is not None
                    and lm is not None
                    and lm <= watermark
                ):
                    continue
                if lm is not None and (max_lm is None or lm > max_lm):
                    max_lm = lm
                rec = dict(obj)
                if include_body:
                    rec = await self._hydrate_body(
                        backend=backend,
                        creds=creds,
                        region=region,
                        endpoint_url=endpoint_url,
                        bucket=bucket,
                        record=rec,
                        max_bytes=body_max_bytes,
                    )
                yield rec
                emitted += 1
                if cap is not None and emitted >= cap:
                    break

            continuation_token = page.next_continuation_token

            # Persist a checkpoint per page on the resumable lane so a
            # crashed run resumes mid-listing and the watermark advances.
            if resumable and context.checkpoint is not None:
                page_index += 1
                await context.checkpoint.persist(
                    Checkpoint(
                        plan_id=plan.plan_id,
                        partition_key=partition_key,
                        token=_encode_token(
                            continuation_token=continuation_token,
                            last_modified=max_lm,
                        ),
                        records_emitted=emitted,
                        created_at=datetime.now(UTC),
                        sequence=base_sequence + page_index,
                    )
                )

            if cap is not None and emitted >= cap:
                return
            if not page.is_truncated or not continuation_token:
                return

    async def _hydrate_body(
        self,
        *,
        backend: AwsBackend,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        bucket: str,
        record: dict[str, Any],
        max_bytes: int,
    ) -> dict[str, Any]:
        """Fetch + inline an object's body so the ingestion pipeline can chunk it.

        Decodes the (size-capped) body as UTF-8 text for text-shaped objects and
        stamps the object's ``content_type`` on the record — the ingestion
        adapter maps that per-object type to the right parser (html/markdown/
        plain) or flags it binary. A binary object (pdf, image, …) is *not*
        decoded (we skip shipping garbage text); its ``content_type`` alone lets
        the pipeline recognise-and-skip it. ``errors="replace"`` keeps a stray
        non-UTF-8 text object from failing the whole backfill. A get for a
        just-listed key that 404s (deleted between list + get) maps through the
        normal taxonomy — the workflow's retry/DLQ policy then applies.
        """
        key = str(record.get("key", ""))
        if not key:
            return record
        try:
            got = await backend.get_object(
                creds=creds,
                region=region,
                endpoint_url=endpoint_url,
                bucket=bucket,
                key=key,
                max_bytes=max_bytes,
            )
        except AwsError as exc:
            _raise_for_aws(exc)
        enriched = dict(record)
        enriched["truncated"] = got.truncated
        extract_mime = _extractable_mime(key=key, content_type=got.content_type)
        text_mime = _texty_mime(key=key, content_type=got.content_type)
        if extract_mime is not None:
            # Extractable binary (PDF/DOCX): base64-ship the raw bytes and stamp
            # the canonical content-type so the ingestion pipeline extracts text
            # from it (instead of skipping). Recognised by content-type or, when
            # S3 serves the object as ``application/octet-stream``, the key's
            # extension.
            enriched["content_type"] = extract_mime
            enriched["body"] = base64.b64encode(got.body).decode("ascii")
        elif text_mime is not None:
            # Text object — decode UTF-8 (errors=replace so one stray byte never
            # fails the backfill). ``text_mime`` normalises the content-type,
            # covering text files S3 serves without a useful type (e.g. a ``.txt``
            # as ``application/octet-stream``).
            enriched["content_type"] = text_mime
            enriched["body"] = got.body.decode("utf-8", errors="replace")
        else:
            # Unhandled binary (image, archive, …) — leave the body empty; the
            # ingestion adapter reads ``content_type`` and skips it (recognised,
            # not chunked).
            enriched["content_type"] = got.content_type
            enriched["body"] = ""
        return enriched


#: Canonical MIMEs the ingestion pipeline can extract text from (mirrors
#: ``ingestion.mime`` — PDF + modern Word). Object bytes for these are
#: base64-shipped for the pipeline to decode + chunk.
_PDF_MIME = "application/pdf"
_DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
#: Transport content-types that map to an extractable MIME.
_EXTRACTABLE_CONTENT_TYPES = {
    "application/pdf": _PDF_MIME,
    "application/x-pdf": _PDF_MIME,
    _DOCX_MIME: _DOCX_MIME,
}
#: Extension fallback for objects S3 serves without a useful content-type
#: (commonly ``application/octet-stream`` for console/API uploads).
_EXTRACTABLE_SUFFIXES = {".pdf": _PDF_MIME, ".docx": _DOCX_MIME}


def _extractable_mime(*, key: str, content_type: str | None) -> str | None:
    """Return the canonical extractable MIME for an object, or ``None``.

    Prefers the transport ``content_type``; falls back to the key's extension
    so a ``.pdf``/``.docx`` served as ``application/octet-stream`` is still
    recognised and text-extracted downstream.
    """
    if content_type:
        mime = content_type.split(";", 1)[0].strip().lower()
        if mime in _EXTRACTABLE_CONTENT_TYPES:
            return _EXTRACTABLE_CONTENT_TYPES[mime]
    lowered = key.lower()
    for suffix, mime in _EXTRACTABLE_SUFFIXES.items():
        if lowered.endswith(suffix):
            return mime
    return None


#: ``application/*`` content types the plain/text parsers can still read.
_TEXTY_APPLICATION = frozenset(
    {
        "application/json",
        "application/xml",
        "application/xhtml+xml",
        "application/x-yaml",
        "application/yaml",
    }
)


#: Key extensions → text content-type, for objects S3 serves without a useful
#: type (commonly ``application/octet-stream`` for console/API uploads). Lets a
#: ``.txt``/``.md``/… still be decoded and chunked rather than skipped.
_TEXT_SUFFIXES = {
    ".txt": "text/plain",
    ".text": "text/plain",
    ".log": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".json": "application/json",
    ".xml": "application/xml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".html": "text/html",
    ".htm": "text/html",
}


def _looks_texty(content_type: str | None) -> bool:
    """Cheap text-vs-binary guess from an object's transport content-type.

    Used only to decide whether to UTF-8 decode the body here; the ingestion
    adapter does the authoritative parser-MIME mapping. Empty/unknown ⇒ texty
    (decode with replacement is harmless), so we only *skip* decode for a
    clearly-binary type (image/*, application/pdf, application/octet-stream, …).
    """
    if not content_type:
        return True
    mime = content_type.split(";", 1)[0].strip().lower()
    if not mime:
        return True
    if mime.startswith("text/"):
        return True
    return mime in _TEXTY_APPLICATION


def _texty_mime(*, key: str, content_type: str | None) -> str | None:
    """Return the text content-type to stamp on an object, or ``None``.

    Prefers the transport ``content_type`` when it is already texty; otherwise
    falls back to a known text extension on the key (so a ``.txt`` served as
    ``application/octet-stream`` is still decoded and chunked). ``None`` means
    "not text" — the caller treats it as unhandled binary.
    """
    if _looks_texty(content_type):
        # Empty/unknown keeps the connector's prior behaviour (adapter maps a
        # blank type to the spec's fallback body_mime); a real texty type passes
        # through so html/markdown keep their layout-aware parser.
        return content_type if content_type else ""
    lowered = key.lower()
    for suffix, mime in _TEXT_SUFFIXES.items():
        if lowered.endswith(suffix):
            return mime
    return None


# ---------------------------------------------------------------------------
# boto3 backend (real AWS)
# ---------------------------------------------------------------------------


class _Boto3Backend:
    """Default :class:`AwsBackend` on top of boto3, run in worker threads.

    boto3 is synchronous, so each call is dispatched via
    ``asyncio.to_thread`` to keep the connector's async contract. Imports
    are lazy so importing this module without boto3 installed never fails.
    """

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

    async def list_objects_v2(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        bucket: str,
        prefix: str,
        continuation_token: str | None,
        start_after: str | None,
        max_keys: int,
        delimiter: str | None,
    ) -> ListResult:
        import asyncio  # noqa: PLC0415

        def _call() -> ListResult:
            client = self._s3(creds, region, endpoint_url)
            kwargs: dict[str, Any] = {"Bucket": bucket, "MaxKeys": max_keys}
            if prefix:
                kwargs["Prefix"] = prefix
            if continuation_token:
                kwargs["ContinuationToken"] = continuation_token
            elif start_after:
                kwargs["StartAfter"] = start_after
            if delimiter:
                kwargs["Delimiter"] = delimiter
            with _translate_aws():
                resp = client.list_objects_v2(**kwargs)
            objects = tuple(
                {
                    "key": o["Key"],
                    "size": int(o.get("Size", 0)),
                    "etag": str(o.get("ETag", "")).strip('"'),
                    "last_modified": _iso(o.get("LastModified")),
                    "storage_class": o.get("StorageClass", "STANDARD"),
                }
                for o in resp.get("Contents", [])
            )
            common = tuple(
                p["Prefix"] for p in resp.get("CommonPrefixes", []) if "Prefix" in p
            )
            return ListResult(
                objects=objects,
                common_prefixes=common,
                is_truncated=bool(resp.get("IsTruncated", False)),
                next_continuation_token=resp.get("NextContinuationToken"),
            )

        return await asyncio.to_thread(_call)

    async def get_object(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        bucket: str,
        key: str,
        max_bytes: int,
    ) -> GetResult:
        import asyncio  # noqa: PLC0415

        def _call() -> GetResult:
            client = self._s3(creds, region, endpoint_url)
            with _translate_aws():
                resp = client.get_object(Bucket=bucket, Key=key)
                raw = resp["Body"].read(max_bytes + 1)
            truncated = len(raw) > max_bytes
            body = raw[:max_bytes]
            return GetResult(
                key=key,
                content_type=resp.get("ContentType", ""),
                size=int(resp.get("ContentLength", len(body))),
                etag=str(resp.get("ETag", "")).strip('"'),
                last_modified=_iso(resp.get("LastModified")),
                body=body,
                truncated=truncated,
            )

        return await asyncio.to_thread(_call)

    async def head_bucket(
        self,
        *,
        creds: AwsCredentials,
        region: str,
        endpoint_url: str | None,
        bucket: str,
    ) -> None:
        import asyncio  # noqa: PLC0415

        def _call() -> None:
            client = self._s3(creds, region, endpoint_url)
            with _translate_aws():
                client.head_bucket(Bucket=bucket)

        await asyncio.to_thread(_call)

    def _session(self, creds: AwsCredentials, region: str) -> Any:
        import boto3  # noqa: PLC0415

        return boto3.session.Session(
            aws_access_key_id=creds.access_key_id,
            aws_secret_access_key=creds.secret_access_key,
            aws_session_token=creds.session_token,
            region_name=region,
        )

    def _s3(self, creds: AwsCredentials, region: str, endpoint_url: str | None) -> Any:
        return self._session(creds, region).client(
            "s3", endpoint_url=endpoint_url or None
        )


class _translate_aws:
    """Convert botocore errors into :class:`AwsError`.

    Kept as a context manager so every boto3 call site is one ``with``
    line and the botocore import stays lazy + local.
    """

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


#: AWS error codes we treat as retryable rate-limit signals.
_RATE_LIMIT_CODES = frozenset(
    {"Throttling", "ThrottlingException", "SlowDown", "RequestLimitExceeded",
     "TooManyRequestsException", "ProvisionedThroughputExceededException"}
)
#: Transient/again-later codes.
_TRANSIENT_CODES = frozenset(
    {"RequestTimeout", "RequestTimeTooSkewed", "InternalError",
     "ServiceUnavailable", "EndpointConnectionError", "BotoCoreError",
     "503 SlowDown"}
)
#: Auth / credential codes.
_AUTH_CODES = frozenset(
    {"AccessDenied", "AccessDeniedException", "InvalidAccessKeyId",
     "InvalidClientTokenId", "UnrecognizedClientException", "ExpiredToken",
     "ExpiredTokenException", "SignatureDoesNotMatch", "AuthFailure",
     "InvalidToken"}
)
#: Not-found codes.
_NOT_FOUND_CODES = frozenset({"NoSuchBucket", "NoSuchKey", "NotFound", "404"})


def _raise_for_aws(exc: AwsError) -> NoReturn:
    """Map an :class:`AwsError` onto the SDK error taxonomy (ADR-0003)."""
    code = exc.code
    if code in _RATE_LIMIT_CODES:
        raise RateLimitedError(f"s3 throttled: {code}") from exc
    if code in _AUTH_CODES:
        raise AuthError(f"s3 auth failed: {code}: {exc}") from exc
    if code in _NOT_FOUND_CODES:
        raise NotFoundError(f"s3 resource not found: {code}") from exc
    if code in _TRANSIENT_CODES:
        raise TransientTargetError(f"s3 transient: {code}") from exc
    if exc.http_status is not None and (
        _HTTP_SERVER_ERROR_MIN <= int(exc.http_status) < _HTTP_SERVER_ERROR_MAX
    ):
        raise TransientTargetError(f"s3 upstream {exc.http_status}: {code}") from exc
    raise TerminalError(f"s3 rejected the request: {code}: {exc}") from exc


def _object_body_record(got: GetResult) -> dict[str, Any]:
    return {
        "key": got.key,
        "content_type": got.content_type,
        "size": got.size,
        "etag": got.etag,
        "last_modified": got.last_modified,
        "truncated": got.truncated,
        "body_base64": base64.b64encode(got.body).decode("ascii"),
    }


def _encode_token(*, continuation_token: str | None, last_modified: datetime | None) -> str:
    return json.dumps(
        {
            "continuation_token": continuation_token,
            "last_modified": last_modified.isoformat() if last_modified else None,
        }
    )


def _decode_token(token: str) -> dict[str, Any]:
    if not token:
        return {}
    try:
        data = json.loads(token)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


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
            f"poison record encountered: {record.get('key', '<unknown>')!r}"
        )


__all__ = [
    "POISON_MARKER",
    "AwsBackend",
    "AwsCredentials",
    "AwsError",
    "GetResult",
    "ListResult",
    "S3Connector",
]
