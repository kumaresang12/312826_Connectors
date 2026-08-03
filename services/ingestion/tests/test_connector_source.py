"""Workstream C: connector → ingestion `Source` adapter tests (offline).

Two layers:

1. **Integration** — the *real* ServiceNow connector (fake HTTP transport) is
   driven through the adapter + `run_ingestion`, proving a connector's declared
   `IngestionSpec` corpus ingests end-to-end into Enterprise Memory with ACL +
   citation derived from the source record.
2. **Unit** — a minimal fake plugin exercises the adapter's batching,
   per-page cursor, adapter-side delta filter, and ACL derivation directly.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from cf_connector_servicenow import ServiceNowConnector
from cf_connector_servicenow.connector import HTTPResponse
from cf_core import (
    ConnectionConfig,
    ExecutionPlan,
    IngestionSpec,
    PlanPartition,
    SecretRef,
)
from cf_core.residency import DataClass
from cf_sdk import ConnectorPlugin, InMemorySecretResolver
from ingestion import (
    IngestionRegistry,
    IngestRequest,
    InMemoryEnterpriseMemory,
    run_ingestion,
)
from ingestion.connector_source import (
    ConnectorCorpusSource,
    ConnectorSourceProvider,
    register_connector_corpus,
)

# ---------------------------------------------------------------------------
# 1. Integration: real ServiceNow connector through the adapter
# ---------------------------------------------------------------------------


class _FakeServiceNowHTTP:
    """Fake ServiceNow transport: token endpoint + one KB page."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        # OAuth token exchange.
        return HTTPResponse(status_code=200, body={"access_token": "fake-token"})

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        offset = int((params or {}).get("sysparm_offset", 0))
        # Everything on the first page; a short page terminates the walk.
        rows = self._rows if offset == 0 else []
        return HTTPResponse(status_code=200, body={"result": rows})


def _kb_row(sys_id: str, updated: str, *, kb: str = "kb-internal") -> dict[str, Any]:
    return {
        "sys_id": sys_id,
        "sys_updated_on": updated,
        "text": f"<h1>Article {sys_id}</h1><p>how to reset your widget {sys_id}</p>",
        "short_description": f"Reset widget {sys_id}",
        "kb_knowledge_base": kb,
    }


def _servicenow_config() -> ConnectionConfig:
    return ConnectionConfig(
        connector="servicenow",
        connector_version="0.1.0",
        tenant="acme",
        values={
            "instance_url": "https://dev12345.service-now.com",
            "client_id": "cid",
            "grant_type": "client_credentials",
            "page_size": 200,
        },
        secret_refs={"client_secret": SecretRef(uri="vault://secret/snow#client_secret")},
    )


async def _spec_for_async(plugin: ConnectorPlugin, *, corpus: str) -> IngestionSpec:
    pkg = await plugin.spec()
    for spec in pkg.ingestion:
        if spec.corpus == corpus:
            return spec
    raise AssertionError(f"connector did not declare corpus {corpus!r}")


async def test_servicenow_kb_ingests_through_adapter() -> None:
    plugin = ServiceNowConnector(
        http=_FakeServiceNowHTTP(
            [
                _kb_row("a1", "2024-01-01 00:00:00"),
                _kb_row("a2", "2024-01-02 00:00:00"),
            ]
        )
    )
    spec = await _spec_for_async(plugin, corpus="kb_knowledge")

    memory = InMemoryEnterpriseMemory()
    registry = IngestionRegistry(memory=memory)
    register_connector_corpus(
        registry,
        plugin=plugin,
        connector="servicenow",
        connector_version="0.1.0",
        tenant="acme",
        config=_servicenow_config(),
        spec=spec,
        doc_id_field="sys_id",
        secrets=InMemorySecretResolver(
            {"vault://secret/snow#client_secret": "shhh"}
        ),
    )

    result = await run_ingestion(
        registry,
        IngestRequest(
            tenant="acme",
            connector="servicenow",
            connector_version="0.1.0",
            corpus="kb_knowledge",
            mode="backfill",
        ),
    )

    assert result.documents_seen == 2
    assert result.chunks_upserted >= 2
    assert result.last_cursor == "2024-01-02 00:00:00"
    assert memory.document_count() == 2

    # ACL derived from kb_knowledge_base; a member of that base sees the doc.
    hits = await memory.search(
        tenant="acme",
        query="widget",
        caller_principals=frozenset({"kb_knowledge_base:kb-internal"}),
    )
    assert hits
    assert hits[0].citation.title == "Reset widget a1" or any(
        h.citation.title.startswith("Reset widget") for h in hits
    )
    # An outsider principal cannot see the internal article.
    outsider = await memory.search(
        tenant="acme",
        query="widget",
        caller_principals=frozenset({"kb_knowledge_base:other"}),
    )
    assert not outsider


# ---------------------------------------------------------------------------
# 2. Unit: adapter batching / delta / ACL with a minimal fake plugin
# ---------------------------------------------------------------------------


class _FakePlugin(ConnectorPlugin):
    """Minimal plugin: `plan` + `execute` only (the adapter uses just those)."""

    def __init__(self, records: list[dict[str, Any]]) -> None:
        self._records = records

    async def spec(self) -> Any:  # pragma: no cover - not exercised
        raise NotImplementedError

    async def validate(self, config: ConnectionConfig) -> None:
        return None

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {}

    async def plan(
        self, config: ConnectionConfig, capability: str, input: dict[str, Any]
    ) -> ExecutionPlan:
        return ExecutionPlan(
            plan_id="fake",
            capability=capability,
            partitions=(PlanPartition(key="all", bounds={}),),
        )

    async def execute(
        self, context: Any, config: ConnectionConfig, plan: ExecutionPlan
    ) -> AsyncIterator[dict[str, Any]]:
        for rec in self._records:
            yield rec

    async def checkpoint(self, context: Any) -> Any:  # pragma: no cover
        raise NotImplementedError

    async def health(self, config: ConnectionConfig) -> Any:  # pragma: no cover
        raise NotImplementedError


def _doc_spec(acl_field: str | None = None) -> IngestionSpec:
    return IngestionSpec(
        corpus="docs",
        capability="list_docs",
        cursor_field="updated_at",
        body_field="body",
        body_mime="text/plain",
        acl_field=acl_field,
        sensitivity_default=DataClass.INTERNAL,
    )


def _config() -> ConnectionConfig:
    return ConnectionConfig(
        connector="fake", connector_version="1.0.0", tenant="acme", values={}
    )


def _source(records: list[dict[str, Any]], *, page_size: int = 2, acl_field=None):
    return ConnectorCorpusSource(
        plugin=_FakePlugin(records),
        connector="fake",
        connector_version="1.0.0",
        tenant="acme",
        config=_config(),
        spec=_doc_spec(acl_field),
        doc_id_field="id",
        page_size=page_size,
    )


async def _drain(source: ConnectorCorpusSource, *, since: str | None = None):
    return [page async for page in source.pages(since=since)]


async def test_batches_into_pages_with_max_cursor() -> None:
    records = [
        {"id": f"d{i}", "updated_at": str(i), "body": f"body {i}"} for i in range(5)
    ]
    pages = await _drain(_source(records, page_size=2))
    # 5 records, page_size 2 -> 3 pages (2, 2, 1).
    assert [len(p.records) for p in pages] == [2, 2, 1]
    # Per-page next_cursor is the max cursor value in that page.
    assert [p.next_cursor for p in pages] == ["1", "3", "4"]


async def test_delta_since_skips_older_records() -> None:
    records = [
        {"id": f"d{i}", "updated_at": str(i), "body": f"body {i}"} for i in range(5)
    ]
    pages = await _drain(_source(records, page_size=10), since="2")
    ids = [r.doc_id for p in pages for r in p.records]
    # Only cursors strictly greater than "2" survive.
    assert ids == ["d3", "d4"]


async def test_no_acl_field_is_public() -> None:
    records = [{"id": "d0", "updated_at": "1", "body": "hello"}]
    pages = await _drain(_source(records, acl_field=None))
    rec = pages[0].records[0]
    assert rec.acl.public is True


async def test_acl_field_derives_namespaced_principal() -> None:
    records = [{"id": "d0", "updated_at": "1", "body": "hello", "space": "eng"}]
    pages = await _drain(_source(records, acl_field="space"))
    rec = pages[0].records[0]
    assert rec.acl.public is False
    assert "space:eng" in rec.acl.principals


async def test_missing_doc_id_falls_back_to_cursor() -> None:
    records = [{"updated_at": "7", "body": "hello"}]  # no id field
    pages = await _drain(_source(records))
    assert pages[0].records[0].doc_id == "docs:7"


def _mime_spec() -> IngestionSpec:
    return IngestionSpec(
        corpus="docs",
        capability="list_docs",
        cursor_field="updated_at",
        body_field="body",
        body_mime="text/plain",
        mime_field="content_type",
        acl_field=None,
        sensitivity_default=DataClass.INTERNAL,
    )


def _mime_source(records: list[dict[str, Any]]) -> ConnectorCorpusSource:
    return ConnectorCorpusSource(
        plugin=_FakePlugin(records),
        connector="fake",
        connector_version="1.0.0",
        tenant="acme",
        config=_config(),
        spec=_mime_spec(),
        doc_id_field="id",
        page_size=10,
    )


async def test_mime_field_resolves_per_record_body_mime() -> None:
    from ingestion.mime import PDF_MIME

    records = [
        {"id": "h", "updated_at": "1", "body": "<h1>x</h1>", "content_type": "text/html"},
        {"id": "p", "updated_at": "2", "body": "x", "content_type": "application/pdf"},
        {"id": "j", "updated_at": "3", "body": "{}", "content_type": "application/json"},
        {"id": "n", "updated_at": "4", "body": "x"},  # no content_type -> fallback
    ]
    pages = await _drain(_mime_source(records))
    by_id = {r.doc_id: r.body_mime for p in pages for r in p.records}
    assert by_id["h"] == "text/html"
    assert by_id["p"] == PDF_MIME  # pdf recognised (extracted downstream)
    assert by_id["j"] == "text/plain"
    assert by_id["n"] == "text/plain"  # falls back to the spec's body_mime


async def test_extractable_binary_decodes_body_bytes() -> None:
    import base64

    from ingestion.mime import DOCX_MIME, PDF_MIME

    raw_pdf = b"%PDF-1.4 tiny"
    records = [
        {
            "id": "p",
            "updated_at": "1",
            "body": base64.b64encode(raw_pdf).decode("ascii"),
            "content_type": "application/pdf",
        },
        {
            "id": "d",
            "updated_at": "2",
            "body": base64.b64encode(b"PK docx").decode("ascii"),
            "content_type": DOCX_MIME,
        },
        {
            "id": "bad",
            "updated_at": "3",
            "body": "!!! not base64 !!!",
            "content_type": "application/pdf",
        },
    ]
    pages = await _drain(_mime_source(records))
    by_id = {r.doc_id: r for p in pages for r in p.records}

    # PDF/DOCX bytes are base64-decoded onto body_bytes; the string body is empty.
    assert by_id["p"].body_mime == PDF_MIME
    assert by_id["p"].body_bytes == raw_pdf
    assert by_id["p"].body == ""
    assert by_id["d"].body_mime == DOCX_MIME
    assert by_id["d"].body_bytes == b"PK docx"
    # A malformed base64 payload degrades to empty bytes (workflow skips it),
    # never an exception that fails the page.
    assert by_id["bad"].body_mime == PDF_MIME
    assert by_id["bad"].body_bytes is None


def test_provider_is_tenant_aware() -> None:
    provider = ConnectorSourceProvider(
        connector="fake",
        connector_version="1.0.0",
        spec=_doc_spec(),
        plugin_factory=lambda: _FakePlugin([]),
    )
    provider.bind(
        tenant="acme", connection="c-acme", connection_id="uuid-acme", config=_config()
    )
    provider.bind(tenant="globex", connection="c-globex", config=_config())
    assert provider.tenants == ("acme", "globex")

    # connection_for returns the control-plane instance id used for run linkage;
    # it falls back to the connection name when no explicit id was bound.
    assert provider.connection_for("acme") == "uuid-acme"
    assert provider.connection_for("globex") == "c-globex"
    assert provider.connection_for("nope") is None

    src = provider.build(
        IngestRequest(
            tenant="acme", connector="fake", connector_version="1.0.0", corpus="docs"
        )
    )
    assert isinstance(src, ConnectorCorpusSource)

    # A tenant with no bound connection is rejected, not silently served.
    with pytest.raises(KeyError):
        provider.build(
            IngestRequest(
                tenant="nope",
                connector="fake",
                connector_version="1.0.0",
                corpus="docs",
            )
        )
