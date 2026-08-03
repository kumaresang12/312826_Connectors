"""Unit tests for S3Connector.

Every test injects a fake ``AwsBackend`` so the connector never touches
AWS. The 9-method contract is exercised by ``TestContract``; the
STS-assume auth path, continuation-token pagination, incremental
watermark/resume, error taxonomy, and poison path get their own classes.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_s3 import (
    POISON_MARKER,
    AwsCredentials,
    AwsError,
    GetResult,
    ListResult,
    S3Connector,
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
    RateLimitedError,
    RunContext,
    TerminalError,
    TransientTargetError,
)

_AK = "vault://kv/data/tenants/acme/s3#access_key_id"
_SK = "vault://kv/data/tenants/acme/s3#secret_access_key"
_XID = "vault://kv/data/tenants/acme/s3#external_id"


# ---------------------------------------------------------------------------
# Test fakes
# ---------------------------------------------------------------------------


class FakeAwsBackend:
    """Deterministic AWS backend fake.

    ``pages`` are returned in order from ``list_objects_v2``; ``objects``
    maps key -> GetResult for ``get_object``. ``errors`` maps a method
    name to an :class:`AwsError` to raise. Every call is captured on
    ``calls`` / ``assume_calls`` for assertions.
    """

    def __init__(
        self,
        *,
        pages: list[ListResult] | None = None,
        objects: dict[str, GetResult] | None = None,
        assume: AwsCredentials | None = None,
        errors: dict[str, AwsError] | None = None,
    ) -> None:
        self._pages = list(pages or [])
        self._objects = dict(objects or {})
        self._assume = assume
        self._errors = dict(errors or {})
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.assume_calls: list[dict[str, Any]] = []
        self._page_idx = 0

    async def assume_role(
        self, *, base, region, role_arn, role_session_name, external_id, endpoint_url
    ) -> AwsCredentials:
        self.assume_calls.append(
            {
                "role_arn": role_arn,
                "external_id": external_id,
                "role_session_name": role_session_name,
                "base": base,
            }
        )
        if "assume_role" in self._errors:
            raise self._errors["assume_role"]
        return self._assume or AwsCredentials("ASIA-FAKE", "assumed-secret", "sess-tok")

    async def list_objects_v2(
        self,
        *,
        creds,
        region,
        endpoint_url,
        bucket,
        prefix,
        continuation_token,
        start_after,
        max_keys,
        delimiter,
    ) -> ListResult:
        self.calls.append(
            (
                "list",
                {
                    "bucket": bucket,
                    "prefix": prefix,
                    "continuation_token": continuation_token,
                    "start_after": start_after,
                    "max_keys": max_keys,
                    "delimiter": delimiter,
                    "creds": creds,
                },
            )
        )
        if "list_objects_v2" in self._errors:
            raise self._errors["list_objects_v2"]
        if self._page_idx >= len(self._pages):
            return ListResult()
        page = self._pages[self._page_idx]
        self._page_idx += 1
        return page

    async def get_object(
        self, *, creds, region, endpoint_url, bucket, key, max_bytes
    ) -> GetResult:
        self.calls.append(("get", {"bucket": bucket, "key": key, "max_bytes": max_bytes}))
        if "get_object" in self._errors:
            raise self._errors["get_object"]
        if key not in self._objects:
            raise AwsError("NoSuchKey", http_status=404)
        return self._objects[key]

    async def head_bucket(self, *, creds, region, endpoint_url, bucket) -> None:
        if "head_bucket" in self._errors:
            raise self._errors["head_bucket"]


def _base_refs() -> dict[str, SecretRef]:
    return {
        "access_key_id": SecretRef(uri=_AK),
        "secret_access_key": SecretRef(uri=_SK),
    }


def _obj(key: str, *, lm: str, size: int = 10, etag: str = "e", **extra: Any) -> dict[str, Any]:
    rec = {
        "key": key,
        "size": size,
        "etag": etag,
        "last_modified": lm,
        "storage_class": "STANDARD",
    }
    rec.update(extra)
    return rec


def make_config(
    *, role_arn: str = "", with_external_id: bool = False, **overrides: Any
) -> ConnectionConfig:
    secret_refs = {
        "access_key_id": SecretRef(uri=_AK),
        "secret_access_key": SecretRef(uri=_SK),
    }
    if with_external_id:
        secret_refs["external_id"] = SecretRef(uri=_XID)
    values = {
        "region": overrides.pop("region", "eu-west-2"),
        "bucket": overrides.pop("bucket", "my-bucket"),
        "prefix": overrides.pop("prefix", "ingest/"),
    }
    if role_arn:
        values["role_arn"] = role_arn
    if "max_keys" in overrides:
        values["max_keys"] = overrides.pop("max_keys")
    return ConnectionConfig(
        connector="aws-s3",
        connector_version="0.1.0",
        tenant="acme",
        values=values,
        secret_refs=secret_refs,
        **overrides,
    )


def make_context(
    *,
    with_resolver: bool = True,
    external_id: str | None = None,
    checkpoint: InMemoryCheckpointHandle | None = None,
) -> RunContext:
    resolver = None
    if with_resolver:
        resolver = InMemorySecretResolver()
        resolver.register(_AK, "AKIA-BASE")
        resolver.register(_SK, "base-secret")
        if external_id is not None:
            resolver.register(_XID, external_id)
    return RunContext(
        run_id="run-1",
        tenant="acme",
        trace_id="trace-1",
        idempotency_key="idem-1",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=1,
        secrets=resolver,
        checkpoint=checkpoint or InMemoryCheckpointHandle(),
    )


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(S3Connector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await S3Connector().spec()
        assert pkg.name == "aws-s3"
        assert pkg.version == "0.1.0"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {"list_objects", "sync_objects", "get_object"}

    async def test_spec_list_objects_advertises_pagination(self) -> None:
        pkg = await S3Connector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_objects")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_base_creds_are_required_secrets(self) -> None:
        pkg = await S3Connector().spec()
        by_name = {f.name: f for f in pkg.config_schema.fields}
        assert by_name["access_key_id"].type == "secret"
        assert by_name["access_key_id"].required is True
        assert by_name["secret_access_key"].required is True
        # external_id / session_token are optional secrets.
        assert by_name["external_id"].required is False

    async def test_validate_requires_region(self) -> None:
        cfg = ConnectionConfig(
            connector="aws-s3",
            connector_version="0.1.0",
            tenant="acme",
            values={"bucket": "b"},
            secret_refs=_base_refs(),
        )
        with pytest.raises(ConfigError, match="region"):
            await S3Connector().validate(cfg)

    async def test_validate_requires_bucket(self) -> None:
        cfg = ConnectionConfig(
            connector="aws-s3",
            connector_version="0.1.0",
            tenant="acme",
            values={"region": "eu-west-2"},
            secret_refs=_base_refs(),
        )
        with pytest.raises(ConfigError, match="bucket"):
            await S3Connector().validate(cfg)

    async def test_validate_rejects_bad_role_arn(self) -> None:
        with pytest.raises(ConfigError, match="role_arn"):
            await S3Connector().validate(make_config(role_arn="not-an-arn"))

    async def test_validate_rejects_out_of_range_max_keys(self) -> None:
        with pytest.raises(ConfigError, match="max_keys"):
            await S3Connector().validate(make_config(max_keys=5000))

    async def test_validate_requires_base_credential_refs(self) -> None:
        cfg = ConnectionConfig(
            connector="aws-s3",
            connector_version="0.1.0",
            tenant="acme",
            values={"region": "eu-west-2", "bucket": "b"},
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="access_key_id"):
            await S3Connector().validate(cfg)

    async def test_validate_accepts_good_config(self) -> None:
        await S3Connector().validate(
            make_config(role_arn="arn:aws:iam::123456789012:role/s3-ro")
        )

    async def test_discover_returns_static_catalog(self) -> None:
        cat = await S3Connector().discover(make_config())
        assert cat["bucket"] == "my-bucket"
        assert cat["prefix"] == "ingest/"
        assert cat["objects"][0]["cursor_field"] == "last_modified"

    async def test_plan_sync_objects_uses_stable_plan_id(self) -> None:
        # A stable plan_id is what lets the watermark persist across runs.
        p1 = await S3Connector().plan(make_config(), "sync_objects", {})
        p2 = await S3Connector().plan(make_config(), "sync_objects", {})
        assert isinstance(p1, ExecutionPlan)
        assert p1.plan_id == p2.plan_id
        assert p1.plan_id.startswith("s3-sync-")
        assert p1.hints["resumable"] is True

    async def test_plan_list_objects_is_not_resumable(self) -> None:
        plan = await S3Connector().plan(make_config(), "list_objects", {})
        assert plan.hints["resumable"] is False

    async def test_plan_get_object_requires_key(self) -> None:
        with pytest.raises(ConfigError, match="key"):
            await S3Connector().plan(make_config(), "get_object", {})

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await S3Connector().plan(make_config(), "delete_object", {})

    async def test_health_healthy_for_good_config(self) -> None:
        report = await S3Connector().health(make_config())
        assert report.status is HealthStatus.HEALTHY

    async def test_health_unhealthy_for_bad_config(self) -> None:
        cfg = ConnectionConfig(
            connector="aws-s3",
            connector_version="0.1.0",
            tenant="acme",
            values={"bucket": "b"},
            secret_refs=_base_refs(),
        )
        report = await S3Connector().health(cfg)
        assert report.status is HealthStatus.UNHEALTHY

    async def test_checkpoint_zero_on_fresh_run(self) -> None:
        cp = await S3Connector().checkpoint(make_context())
        assert cp.sequence == 0
        assert cp.records_emitted == 0

    async def test_upgrade_defaults_to_noop(self) -> None:
        plan = await S3Connector().upgrade("0.1.0", "0.2.0")
        assert plan.from_version == "0.1.0"
        assert plan.to_version == "0.2.0"

    async def test_teardown_is_noop(self) -> None:
        assert await S3Connector().teardown(make_config()) is None


# ---------------------------------------------------------------------------
# Auth (STS AssumeRole)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_uses_base_creds_directly_without_role_arn(self) -> None:
        backend = FakeAwsBackend(
            pages=[ListResult(objects=(_obj("k", lm="2025-01-01T00:00:00+00:00"),))]
        )
        c = S3Connector(backend=backend)
        plan = await c.plan(make_config(), "list_objects", {})
        _ = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert backend.assume_calls == []
        # The base creds (not assumed) reached the S3 call.
        assert backend.calls[0][1]["creds"].access_key_id == "AKIA-BASE"

    async def test_assumes_role_and_passes_external_id(self) -> None:
        backend = FakeAwsBackend(
            pages=[ListResult(objects=(_obj("k", lm="2025-01-01T00:00:00+00:00"),))]
        )
        c = S3Connector(backend=backend)
        cfg = make_config(
            role_arn="arn:aws:iam::927382858966:role/platform-s3-readonly",
            with_external_id=True,
        )
        ctx = make_context(external_id="EXT-123")
        plan = await c.plan(cfg, "list_objects", {})
        _ = [r async for r in c.execute(ctx, cfg, plan)]
        assert len(backend.assume_calls) == 1
        assert backend.assume_calls[0]["role_arn"].endswith("platform-s3-readonly")
        assert backend.assume_calls[0]["external_id"] == "EXT-123"
        # The *assumed* creds (not the base) were used for the S3 call.
        assert backend.calls[0][1]["creds"].access_key_id == "ASIA-FAKE"

    async def test_missing_resolver_is_auth_error(self) -> None:
        backend = FakeAwsBackend(pages=[ListResult()])
        c = S3Connector(backend=backend)
        plan = await c.plan(make_config(), "list_objects", {})
        with pytest.raises(AuthError):
            async for _ in c.execute(make_context(with_resolver=False), make_config(), plan):
                pass

    async def test_assume_role_access_denied_is_auth_error(self) -> None:
        backend = FakeAwsBackend(errors={"assume_role": AwsError("AccessDenied", http_status=403)})
        c = S3Connector(backend=backend)
        cfg = make_config(role_arn="arn:aws:iam::123456789012:role/s3-ro", with_external_id=True)
        plan = await c.plan(cfg, "list_objects", {})
        with pytest.raises(AuthError):
            async for _ in c.execute(make_context(external_id="x"), cfg, plan):
                pass


# ---------------------------------------------------------------------------
# execute() — list_objects
# ---------------------------------------------------------------------------


class TestExecuteListObjects:
    async def test_single_page_returns_records(self) -> None:
        page = ListResult(
            objects=(
                _obj("a.txt", lm="2025-01-01T00:00:00+00:00"),
                _obj("b.txt", lm="2025-01-02T00:00:00+00:00"),
            )
        )
        c = S3Connector(backend=FakeAwsBackend(pages=[page]))
        plan = await c.plan(make_config(), "list_objects", {})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["key"] for r in records] == ["a.txt", "b.txt"]

    async def test_walks_continuation_token(self) -> None:
        page1 = ListResult(
            objects=(_obj("a", lm="2025-01-01T00:00:00+00:00"),),
            is_truncated=True,
            next_continuation_token="tok-2",
        )
        page2 = ListResult(objects=(_obj("b", lm="2025-01-02T00:00:00+00:00"),))
        backend = FakeAwsBackend(pages=[page1, page2])
        c = S3Connector(backend=backend)
        plan = await c.plan(make_config(), "list_objects", {})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["key"] for r in records] == ["a", "b"]
        # Second page call carried the continuation token from page 1.
        assert backend.calls[0][1]["continuation_token"] is None
        assert backend.calls[1][1]["continuation_token"] == "tok-2"

    async def test_max_events_caps_emission(self) -> None:
        page = ListResult(
            objects=tuple(_obj(f"k{n}", lm="2025-01-01T00:00:00+00:00") for n in range(10))
        )
        c = S3Connector(backend=FakeAwsBackend(pages=[page]))
        plan = await c.plan(make_config(), "list_objects", {"max_events": 3})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert len(records) == 3

    async def test_start_after_passed_to_first_page(self) -> None:
        backend = FakeAwsBackend(
            pages=[ListResult(objects=(_obj("z", lm="2025-01-01T00:00:00+00:00"),))]
        )
        c = S3Connector(backend=backend)
        plan = await c.plan(make_config(), "list_objects", {"start_after": "m/"})
        _ = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert backend.calls[0][1]["start_after"] == "m/"


# ---------------------------------------------------------------------------
# execute() — sync_objects (incremental + resume)
# ---------------------------------------------------------------------------


class TestSyncObjects:
    async def test_persists_checkpoint_with_watermark(self) -> None:
        page = ListResult(
            objects=(
                _obj("a", lm="2025-01-01T00:00:00+00:00"),
                _obj("b", lm="2025-01-03T00:00:00+00:00"),
            )
        )
        handle = InMemoryCheckpointHandle()
        ctx = make_context(checkpoint=handle)
        c = S3Connector(backend=FakeAwsBackend(pages=[page]))
        plan = await c.plan(make_config(), "sync_objects", {})
        records = [r async for r in c.execute(ctx, make_config(), plan)]
        assert [r["key"] for r in records] == ["a", "b"]
        cp = await handle.load(plan_id=plan.plan_id, partition_key=plan.partitions[0].key)
        assert cp is not None
        assert cp.sequence == 1
        assert "2025-01-03" in cp.token  # watermark advanced to the newest object

    async def test_resume_skips_objects_at_or_below_watermark(self) -> None:
        handle = InMemoryCheckpointHandle()
        cfg = make_config()

        # Run 1 sees a + b (watermark advances to b's 2025-01-03).
        run1 = ListResult(
            objects=(
                _obj("a", lm="2025-01-01T00:00:00+00:00"),
                _obj("b", lm="2025-01-03T00:00:00+00:00"),
            )
        )
        c1 = S3Connector(backend=FakeAwsBackend(pages=[run1]))
        plan1 = await c1.plan(cfg, "sync_objects", {})
        r1 = [r async for r in c1.execute(make_context(checkpoint=handle), cfg, plan1)]
        assert [r["key"] for r in r1] == ["a", "b"]

        # Run 2 re-lists a (old) + c (new). Only c is newer than the watermark.
        run2 = ListResult(
            objects=(
                _obj("a", lm="2025-01-01T00:00:00+00:00"),
                _obj("c", lm="2025-01-05T00:00:00+00:00"),
            )
        )
        c2 = S3Connector(backend=FakeAwsBackend(pages=[run2]))
        plan2 = await c2.plan(cfg, "sync_objects", {})
        r2 = [r async for r in c2.execute(make_context(checkpoint=handle), cfg, plan2)]
        assert [r["key"] for r in r2] == ["c"]

        cp = await handle.load(plan_id=plan2.plan_id, partition_key=plan2.partitions[0].key)
        assert cp is not None
        assert cp.sequence == 2  # strictly increased across runs
        assert "2025-01-05" in cp.token

    async def test_include_body_hydrates_object_content(self) -> None:
        # The ingestion adapter passes include_body=True so the listing lane
        # fetches each object's body inline (metadata → full document).
        page = ListResult(
            objects=(
                _obj("a.txt", lm="2025-01-01T00:00:00+00:00"),
                _obj("b.txt", lm="2025-01-02T00:00:00+00:00"),
            )
        )
        objects = {
            "a.txt": GetResult(
                key="a.txt",
                content_type="text/plain",
                size=5,
                etag="e1",
                last_modified="2025-01-01T00:00:00+00:00",
                body=b"hello",
            ),
            "b.txt": GetResult(
                key="b.txt",
                content_type="text/plain",
                size=5,
                etag="e2",
                last_modified="2025-01-02T00:00:00+00:00",
                body=b"world",
            ),
        }
        backend = FakeAwsBackend(pages=[page], objects=objects)
        c = S3Connector(backend=backend)
        plan = await c.plan(make_config(), "sync_objects", {"include_body": True})
        assert plan.hints["include_body"] is True
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert [r["key"] for r in records] == ["a.txt", "b.txt"]
        # Body is decoded text (not base64) so text/plain parsing can chunk it.
        assert records[0]["body"] == "hello"
        assert records[1]["body"] == "world"
        # One GET per listed object was issued.
        gets = [k for method, args in backend.calls if method == "get" for k in [args["key"]]]
        assert gets == ["a.txt", "b.txt"]

    async def test_sync_objects_without_include_body_stays_metadata_only(self) -> None:
        # A plain sync_objects call must not issue per-object GETs.
        page = ListResult(objects=(_obj("a.txt", lm="2025-01-01T00:00:00+00:00"),))
        backend = FakeAwsBackend(pages=[page])
        c = S3Connector(backend=backend)
        plan = await c.plan(make_config(), "sync_objects", {})
        assert plan.hints["include_body"] is False
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert "body" not in records[0]
        assert not any(method == "get" for method, _ in backend.calls)

    async def test_include_body_base64_ships_extractable_binary(self) -> None:
        # A PDF/DOCX object is extractable: we base64-ship the raw bytes and
        # stamp the canonical content_type so the ingestion pipeline extracts
        # text from it (rather than skipping). ``\xff\xfe`` -> base64 "//4=".
        import base64

        page = ListResult(objects=(_obj("scan.pdf", lm="2025-01-01T00:00:00+00:00"),))
        objects = {
            "scan.pdf": GetResult(
                key="scan.pdf",
                content_type="application/pdf",
                size=2,
                etag="e",
                last_modified="2025-01-01T00:00:00+00:00",
                body=b"\xff\xfe",
            )
        }
        c = S3Connector(backend=FakeAwsBackend(pages=[page], objects=objects))
        plan = await c.plan(make_config(), "sync_objects", {"include_body": True})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert base64.b64decode(records[0]["body"]) == b"\xff\xfe"
        assert records[0]["content_type"] == "application/pdf"

    async def test_include_body_recognises_docx_by_key_extension(self) -> None:
        # S3 often serves console/API uploads as application/octet-stream. A
        # ``.docx`` key is still recognised via its extension: base64-shipped and
        # stamped with the canonical DOCX content_type.
        import base64

        docx_mime = (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        page = ListResult(objects=(_obj("memo.docx", lm="2025-01-01T00:00:00+00:00"),))
        objects = {
            "memo.docx": GetResult(
                key="memo.docx",
                content_type="application/octet-stream",
                size=3,
                etag="e",
                last_modified="2025-01-01T00:00:00+00:00",
                body=b"PK\x03",
            )
        }
        c = S3Connector(backend=FakeAwsBackend(pages=[page], objects=objects))
        plan = await c.plan(make_config(), "sync_objects", {"include_body": True})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert base64.b64decode(records[0]["body"]) == b"PK\x03"
        assert records[0]["content_type"] == docx_mime

    async def test_include_body_recognises_text_by_key_extension(self) -> None:
        # A .txt served as application/octet-stream (S3 default for uploads with
        # no content-type) is still decoded as text via its extension and stamped
        # text/plain — otherwise it would be wrongly skipped as binary.
        page = ListResult(objects=(_obj("notes.txt", lm="2025-01-01T00:00:00+00:00"),))
        objects = {
            "notes.txt": GetResult(
                key="notes.txt",
                content_type="application/octet-stream",
                size=5,
                etag="e",
                last_modified="2025-01-01T00:00:00+00:00",
                body=b"hello",
            )
        }
        c = S3Connector(backend=FakeAwsBackend(pages=[page], objects=objects))
        plan = await c.plan(make_config(), "sync_objects", {"include_body": True})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert records[0]["body"] == "hello"
        assert records[0]["content_type"] == "text/plain"

    async def test_include_body_skips_unhandled_binary(self) -> None:
        # A genuinely-unhandled binary (image/octet-stream with no known
        # extension) is recognised, not decoded: body stays empty and the
        # workflow skips it (no garbage text, no wasted base64 payload).
        page = ListResult(objects=(_obj("photo.png", lm="2025-01-01T00:00:00+00:00"),))
        objects = {
            "photo.png": GetResult(
                key="photo.png",
                content_type="image/png",
                size=2,
                etag="e",
                last_modified="2025-01-01T00:00:00+00:00",
                body=b"\xff\xfe",
            )
        }
        c = S3Connector(backend=FakeAwsBackend(pages=[page], objects=objects))
        plan = await c.plan(make_config(), "sync_objects", {"include_body": True})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert records[0]["body"] == ""  # not decoded
        assert records[0]["content_type"] == "image/png"  # still flagged

    async def test_include_body_decodes_texty_non_utf8_without_failing(self) -> None:
        # A text object with stray non-UTF-8 bytes still decodes (errors=replace)
        # so one bad byte never fails the whole backfill.
        page = ListResult(objects=(_obj("notes.txt", lm="2025-01-01T00:00:00+00:00"),))
        objects = {
            "notes.txt": GetResult(
                key="notes.txt",
                content_type="text/plain; charset=utf-8",
                size=2,
                etag="e",
                last_modified="2025-01-01T00:00:00+00:00",
                body=b"\xff\xfe",
            )
        }
        c = S3Connector(backend=FakeAwsBackend(pages=[page], objects=objects))
        plan = await c.plan(make_config(), "sync_objects", {"include_body": True})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert records[0]["body"] == "\ufffd\ufffd"

    async def test_checkpoint_returns_latest_after_execute(self) -> None:
        page = ListResult(objects=(_obj("a", lm="2025-01-02T00:00:00+00:00"),))
        handle = InMemoryCheckpointHandle()
        ctx = make_context(checkpoint=handle)
        c = S3Connector(backend=FakeAwsBackend(pages=[page]))
        plan = await c.plan(make_config(), "sync_objects", {})
        _ = [r async for r in c.execute(ctx, make_config(), plan)]
        cp = await c.checkpoint(ctx)
        assert cp.sequence == 1
        assert cp.records_emitted == 1


# ---------------------------------------------------------------------------
# execute() — get_object
# ---------------------------------------------------------------------------


class TestGetObject:
    async def test_returns_base64_body_and_metadata(self) -> None:
        got = GetResult(
            key="docs/readme.txt",
            content_type="text/plain",
            size=5,
            etag="abc",
            last_modified="2025-01-01T00:00:00+00:00",
            body=b"hello",
        )
        backend = FakeAwsBackend(objects={"docs/readme.txt": got})
        c = S3Connector(backend=backend)
        plan = await c.plan(make_config(), "get_object", {"key": "docs/readme.txt"})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert records[0]["key"] == "docs/readme.txt"
        assert records[0]["body_base64"] == base64.b64encode(b"hello").decode()
        assert records[0]["truncated"] is False

    async def test_truncated_flag_is_surfaced(self) -> None:
        got = GetResult(
            key="big.bin",
            content_type="application/octet-stream",
            size=999,
            etag="e",
            last_modified="2025-01-01T00:00:00+00:00",
            body=b"partial",
            truncated=True,
        )
        c = S3Connector(backend=FakeAwsBackend(objects={"big.bin": got}))
        plan = await c.plan(make_config(), "get_object", {"key": "big.bin"})
        records = [r async for r in c.execute(make_context(), make_config(), plan)]
        assert records[0]["truncated"] is True

    async def test_missing_key_is_not_found(self) -> None:
        c = S3Connector(backend=FakeAwsBackend(objects={}))
        plan = await c.plan(make_config(), "get_object", {"key": "nope"})
        with pytest.raises(NotFoundError):
            async for _ in c.execute(make_context(), make_config(), plan):
                pass


# ---------------------------------------------------------------------------
# Error taxonomy
# ---------------------------------------------------------------------------


class TestErrorTaxonomyMapping:
    async def _run_list_with(self, error: AwsError) -> None:
        backend = FakeAwsBackend(errors={"list_objects_v2": error})
        c = S3Connector(backend=backend)
        plan = await c.plan(make_config(), "list_objects", {})
        async for _ in c.execute(make_context(), make_config(), plan):
            pass

    async def test_access_denied_is_auth_error(self) -> None:
        with pytest.raises(AuthError):
            await self._run_list_with(AwsError("AccessDenied", http_status=403))

    async def test_expired_token_is_auth_error(self) -> None:
        with pytest.raises(AuthError):
            await self._run_list_with(AwsError("ExpiredToken", http_status=400))

    async def test_no_such_bucket_is_not_found(self) -> None:
        with pytest.raises(NotFoundError):
            await self._run_list_with(AwsError("NoSuchBucket", http_status=404))

    async def test_throttling_is_rate_limited(self) -> None:
        with pytest.raises(RateLimitedError):
            await self._run_list_with(AwsError("Throttling", http_status=503))

    async def test_slow_down_is_rate_limited(self) -> None:
        with pytest.raises(RateLimitedError):
            await self._run_list_with(AwsError("SlowDown", http_status=503))

    async def test_service_unavailable_is_transient(self) -> None:
        with pytest.raises(TransientTargetError):
            await self._run_list_with(AwsError("ServiceUnavailable", http_status=503))

    async def test_5xx_without_known_code_is_transient(self) -> None:
        with pytest.raises(TransientTargetError):
            await self._run_list_with(AwsError("WeirdError", http_status=500))

    async def test_unknown_client_error_is_terminal(self) -> None:
        with pytest.raises(TerminalError):
            await self._run_list_with(AwsError("MalformedXML", http_status=400))


# ---------------------------------------------------------------------------
# Poison / entry point
# ---------------------------------------------------------------------------


class TestPoisonRecord:
    async def test_poison_marker_triggers_terminal_error(self) -> None:
        page = ListResult(
            objects=(
                _obj("ok", lm="2025-01-01T00:00:00+00:00"),
                _obj("bad", lm="2025-01-02T00:00:00+00:00", **{POISON_MARKER: True}),
            )
        )
        c = S3Connector(backend=FakeAwsBackend(pages=[page]))
        plan = await c.plan(make_config(), "list_objects", {})
        seen: list[dict[str, Any]] = []
        with pytest.raises(TerminalError, match="poison"):
            async for r in c.execute(make_context(), make_config(), plan):
                seen.append(r)
        assert [r["key"] for r in seen] == ["ok"]


class TestEntryPoint:
    def test_class_is_discoverable_by_plugin_loader(self) -> None:
        from runtime_worker import PluginLoader

        loader = PluginLoader()
        loader.register("aws-s3", S3Connector)
        assert "aws-s3" in loader.names
        cls = loader.get("aws-s3")
        assert issubclass(cls, ConnectorPlugin)
        assert isinstance(loader.instantiate("aws-s3"), ConnectorPlugin)
