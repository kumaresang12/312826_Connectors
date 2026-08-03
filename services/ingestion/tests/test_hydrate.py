"""Tests for on-demand body fetch (:mod:`ingestion.hydrate`).

The receiver-level behaviour lives in ``test_webhook_sink.py``; these cover the
decisions the hydrator makes on its own, which are easy to get subtly wrong:

* which records need a fetch (an absent body, and a *truncated* one),
* how a fetched body is typed for the parser, and
* which connection an event's ``connection_id`` resolves to — guessing wrong
  here would read a different bucket than the one that fired the event.
"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import pytest
from cf_core import ConnectionConfig, ExecutionPlan, PlanPartition
from cf_core.ingestion import CitationSpec, IngestionSpec
from cf_core.residency import DataClass
from ingestion.acl import AclScope
from ingestion.bootstrap import ConnectionInfo
from ingestion.hydrate import (
    BodyHydrator,
    BodyTooLarge,
    BodyUnavailable,
    ConnectionResolver,
    FetchedBody,
    apply_body,
    needs_body,
    resolve_body_mime,
)
from ingestion.mime import BINARY_MIME, DOCX_MIME, PDF_MIME
from ingestion.record import IngestedRecord

SPEC = IngestionSpec(
    corpus="objects",
    capability="sync_objects",
    cursor_field="last_modified",
    doc_id_field="key",
    body_field="body",
    body_mime="text/plain",
    mime_field="content_type",
    fetch_capability="get_object",
    sensitivity_default=DataClass.INTERNAL,
    citation=CitationSpec(url="key", title="key", updated_at="last_modified"),
)


def _record(**overrides: Any) -> IngestedRecord:
    base: dict[str, Any] = {
        "tenant": "acme-eu",
        "connector": "aws-s3",
        "connector_version": "0.1.0",
        "corpus": "objects",
        "doc_id": "a.txt",
        "body": "",
        "body_mime": "text/plain",
        "acl": AclScope(public=True),
        "raw": {},
    }
    base.update(overrides)
    return IngestedRecord(**base)


def _info(instance_id: str, *, bucket: str = "one") -> ConnectionInfo:
    return ConnectionInfo(
        id=instance_id,
        tenant="acme-eu",
        name=f"s3-{bucket}",
        connector="aws-s3",
        connector_version="0.1.0",
        config_values={"region": "eu-west-2", "bucket": bucket},
        secret_refs={"access_key_id": "vault://secret/data/tenants/acme-eu/s3#key"},
    )


class TestNeedsBody:
    def test_absent_body_needs_one(self) -> None:
        assert needs_body(_record()) is True

    def test_whitespace_only_body_needs_one(self) -> None:
        assert needs_body(_record(body="   \n ")) is True

    def test_present_body_does_not(self) -> None:
        assert needs_body(_record(body="content")) is False

    def test_present_bytes_do_not(self) -> None:
        assert needs_body(_record(body_bytes=b"%PDF-1.7", body_mime=PDF_MIME)) is False

    def test_truncated_body_needs_a_full_refetch(self) -> None:
        """A prefix parses "successfully" into a wrong document."""
        record = _record(body="the first half", raw={"truncated": True})
        assert needs_body(record) is True


class TestResolveMime:
    @pytest.mark.parametrize(
        ("content_type", "doc_id", "expected"),
        [
            ("text/plain", "a.txt", "text/plain"),
            ("text/html", "a.html", "text/html"),
            ("application/pdf", "a.pdf", PDF_MIME),
            # The store is authoritative when it says something useful…
            ("application/pdf", "mislabelled.txt", PDF_MIME),
            # …and the key's extension gets a say when it does not.
            ("application/octet-stream", "guide.pdf", PDF_MIME),
            ("application/octet-stream", "report.docx", DOCX_MIME),
            ("application/octet-stream", "notes.txt", "text/plain"),
            # Neither knows: stays binary so the workflow records-and-skips.
            ("application/octet-stream", "blob", BINARY_MIME),
            ("image/png", "logo.png", BINARY_MIME),
        ],
    )
    def test_mime_resolution(self, content_type: str, doc_id: str, expected: str) -> None:
        assert resolve_body_mime(doc_id=doc_id, content_type=content_type, spec=SPEC) == expected


class TestApplyBody:
    def test_text_is_decoded_onto_body(self) -> None:
        out = apply_body(
            _record(),
            fetched=FetchedBody(data=b"hello there", content_type="text/plain"),
            spec=SPEC,
        )
        assert out.body == "hello there"
        assert out.body_bytes is None

    def test_undecodable_text_degrades_rather_than_failing(self) -> None:
        out = apply_body(
            _record(),
            fetched=FetchedBody(data=b"caf\xe9", content_type="text/plain"),
            spec=SPEC,
        )
        assert "caf" in out.body

    def test_extractable_binary_travels_as_bytes(self) -> None:
        out = apply_body(
            _record(doc_id="guide.pdf"),
            fetched=FetchedBody(data=b"%PDF-1.7 ...", content_type="application/pdf"),
            spec=SPEC,
        )
        assert out.body_bytes == b"%PDF-1.7 ..."
        assert out.body == ""
        assert out.body_mime == PDF_MIME

    def test_unsupported_binary_is_left_empty_for_the_skip_gate(self) -> None:
        out = apply_body(
            _record(doc_id="logo.png"),
            fetched=FetchedBody(data=b"\x89PNG", content_type="image/png"),
            spec=SPEC,
        )
        assert out.body == ""
        assert out.body_bytes is None
        assert out.body_mime == BINARY_MIME


class _Plugin:
    """Minimal ``get_object`` provider; ``record`` is what execute yields."""

    #: Class-level because plugins are held as classes and instantiated per
    #: fetch, which is how the real loader works.
    record: ClassVar[dict[str, Any]] = {}
    seen_input: ClassVar[dict[str, Any]] = {}

    async def plan(
        self, config: ConnectionConfig, capability: str, input: dict[str, Any]
    ) -> ExecutionPlan:
        _Plugin.seen_input = dict(input)
        return ExecutionPlan(
            plan_id="s3-get-x",
            capability=capability,
            partitions=(PlanPartition(key="x", bounds={}),),
            hints=dict(input),
        )

    async def execute(
        self, context: Any, config: ConnectionConfig, plan: ExecutionPlan
    ) -> AsyncIterator[dict[str, Any]]:
        if _Plugin.record:
            yield dict(_Plugin.record)


class _Connections:
    async def resolve(self, *, tenant: str, connector: str, connection_id: str) -> ConnectionConfig:
        return ConnectionConfig(
            connector=connector, connector_version="0.1.0", tenant=tenant, values={}
        )


def _hydrator(**kwargs: Any) -> BodyHydrator:
    return BodyHydrator(
        connections=_Connections(),  # type: ignore[arg-type]
        plugins={"aws-s3": _Plugin},  # type: ignore[dict-item]
        **kwargs,
    )


class TestFetch:
    @pytest.fixture(autouse=True)
    def _reset(self) -> None:
        _Plugin.record = {}

    async def test_addresses_the_capability_by_the_spec_doc_id_field(self) -> None:
        """S3 keys get_object on ``key``; the spec is what says so."""
        _Plugin.record = {
            "body_base64": base64.b64encode(b"hi").decode(),
            "content_type": "text/plain",
        }
        await _hydrator(max_bytes=99).fetch(
            spec=SPEC,
            tenant="acme-eu",
            connector="aws-s3",
            connection_id="c1",
            doc_id="dir/a.txt",
        )
        assert _Plugin.seen_input == {"key": "dir/a.txt", "max_bytes": 99}  # type: ignore[attr-defined]

    async def test_truncated_response_refuses_rather_than_corrupting(self) -> None:
        _Plugin.record = {
            "body_base64": base64.b64encode(b"partial").decode(),
            "content_type": "application/pdf",
            "truncated": True,
        }
        with pytest.raises(BodyTooLarge, match="CF_INGEST_BODY_MAX_BYTES"):
            await _hydrator().fetch(
                spec=SPEC,
                tenant="acme-eu",
                connector="aws-s3",
                connection_id="c1",
                doc_id="big.pdf",
            )

    async def test_missing_body_field_is_unavailable(self) -> None:
        _Plugin.record = {"content_type": "text/plain"}
        with pytest.raises(BodyUnavailable, match="body_base64"):
            await _hydrator().fetch(
                spec=SPEC,
                tenant="acme-eu",
                connector="aws-s3",
                connection_id="c1",
                doc_id="a.txt",
            )

    async def test_no_record_is_unavailable(self) -> None:
        with pytest.raises(BodyUnavailable, match="no record"):
            await _hydrator().fetch(
                spec=SPEC,
                tenant="acme-eu",
                connector="aws-s3",
                connection_id="c1",
                doc_id="a.txt",
            )

    async def test_uninstalled_connector_is_unavailable(self) -> None:
        with pytest.raises(BodyUnavailable, match="not installed"):
            await _hydrator().fetch(
                spec=SPEC,
                tenant="acme-eu",
                connector="servicenow",
                connection_id="c1",
                doc_id="a.txt",
            )

    async def test_connector_without_fetch_capability_is_unavailable(self) -> None:
        spec = SPEC.model_copy(update={"fetch_capability": None})
        with pytest.raises(BodyUnavailable, match="no fetch_capability"):
            await _hydrator().fetch(
                spec=spec,
                tenant="acme-eu",
                connector="aws-s3",
                connection_id="c1",
                doc_id="a.txt",
            )

    def test_supports_reports_both_halves_of_the_requirement(self) -> None:
        hydrator = _hydrator()
        assert hydrator.supports(SPEC, "aws-s3") is True
        assert hydrator.supports(SPEC, "servicenow") is False
        assert (
            hydrator.supports(SPEC.model_copy(update={"fetch_capability": None}), "aws-s3") is False
        )


class TestConnectionResolver:
    async def test_matches_the_event_connection_id(self) -> None:
        rows = [_info("c1", bucket="one"), _info("c2", bucket="two")]

        async def fetch(base: str, **kwargs: Any) -> list[ConnectionInfo]:
            return rows

        resolver = ConnectionResolver(base_url="http://cp", fetch=fetch)
        config = await resolver.resolve(tenant="acme-eu", connector="aws-s3", connection_id="c2")
        assert config.values["bucket"] == "two"
        # vault:// values must arrive as refs, not as literal config values.
        assert "access_key_id" in config.secret_refs

    async def test_matches_the_connection_name_too(self) -> None:
        """The results bridge stamps the name, the control plane keys by UUID."""
        rows = [_info("c1", bucket="one"), _info("c2", bucket="two")]

        async def fetch(base: str, **kwargs: Any) -> list[ConnectionInfo]:
            return rows

        resolver = ConnectionResolver(base_url="http://cp", fetch=fetch)
        config = await resolver.resolve(
            tenant="acme-eu", connector="aws-s3", connection_id="s3-two"
        )
        assert config.values["bucket"] == "two"

    async def test_ambiguous_placeholder_is_refused(self) -> None:
        """Guessing could read a different bucket than the one that fired."""
        rows = [_info("c1", bucket="one"), _info("c2", bucket="two")]

        async def fetch(base: str, **kwargs: Any) -> list[ConnectionInfo]:
            return rows

        resolver = ConnectionResolver(base_url="http://cp", fetch=fetch)
        with pytest.raises(BodyUnavailable, match="whose id or name is"):
            await resolver.resolve(tenant="acme-eu", connector="aws-s3", connection_id="unknown")

    async def test_sole_connection_is_used_when_the_id_is_a_placeholder(self) -> None:
        async def fetch(base: str, **kwargs: Any) -> list[ConnectionInfo]:
            return [_info("c1", bucket="only")]

        resolver = ConnectionResolver(base_url="http://cp", fetch=fetch)
        config = await resolver.resolve(
            tenant="acme-eu", connector="aws-s3", connection_id="unknown-connection"
        )
        assert config.values["bucket"] == "only"

    async def test_result_is_cached_within_the_ttl(self) -> None:
        calls: list[int] = []

        async def fetch(base: str, **kwargs: Any) -> list[ConnectionInfo]:
            calls.append(1)
            return [_info("c1")]

        # One reading per resolve: inside the TTL, inside, then past it.
        clock = iter([0.0, 1.0, 400.0])
        resolver = ConnectionResolver(
            base_url="http://cp", fetch=fetch, ttl_seconds=300, clock=lambda: next(clock)
        )
        for _ in range(3):
            await resolver.resolve(tenant="acme-eu", connector="aws-s3", connection_id="c1")
        # Third call is past the TTL, so exactly one re-read.
        assert len(calls) == 2
