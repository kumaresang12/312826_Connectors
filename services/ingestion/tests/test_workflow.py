"""Phase 13 tests: ingestion workflow, ACL capture, citation, DLP verdicts.

The suite covers the four properties the roadmap pins on Phase 13:

1. **Workflow id is deterministic.** ``ingest.{tenant}.{connector}.{corpus}``.
2. **Backfill -> delta drives cursor forward.** A second delta run
   only sees records strictly newer than the first backfill's cursor.
3. **ACL capture + query-time enforcement.** Chunks tagged with
   principal ``group:kb-internal`` are visible to a caller in that
   group and invisible to one that isn't.
4. **DLP verdict is recorded per chunk.** A body containing an SSN
   comes back with a REDACT or REFUSE verdict recorded in
   ``WorkflowOutcome.chunks_refused`` (or the redacted text is
   stored, never the raw).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime

import pytest
from cf_core import IngestionSpec
from cf_core.residency import DataClass
from cf_dlp import Action
from cf_dlp.profiles import DlpProfile
from ingestion import (
    AclScope,
    IngestedRecord,
    Ingestor,
    InMemoryEnterpriseMemory,
    Page,
    backfill_workflow,
    principals_intersect,
    workflow_id,
)

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


class _FixtureSource:
    """In-memory :class:`Source` for tests."""

    def __init__(self, records: list[IngestedRecord]) -> None:
        self._records = records

    async def pages(self, *, since: str | None) -> AsyncIterator[Page]:
        # One page containing every record with cursor > since.
        filtered = [
            r
            for r in self._records
            if since is None or (r.cursor_value or "") > since
        ]
        if not filtered:
            return
        max_cursor = max(
            (r.cursor_value for r in filtered if r.cursor_value is not None),
            default=None,
        )
        yield Page(records=tuple(filtered), next_cursor=max_cursor)


def _kb_spec(
    *,
    chunk_tokens: int = 128,
    chunk_overlap: int = 16,
    acl_field: str | None = "kb_knowledge_base",
) -> IngestionSpec:
    return IngestionSpec(
        corpus="kb_knowledge",
        capability="list_kb_articles",
        cursor_field="sys_updated_on",
        body_field="text",
        body_mime="text/html",
        chunk_tokens=chunk_tokens,
        chunk_overlap=chunk_overlap,
        acl_field=acl_field,
        sensitivity_default=DataClass.INTERNAL,
    )


def _record(
    *,
    doc_id: str,
    body: str,
    cursor: str,
    kb_base: str = "public-help",
    principals: frozenset[str] = frozenset({"group:kb-public"}),
    public: bool = False,
    tenant: str = "acme",
    body_mime: str = "text/html",
    title: str = "Doc",
) -> IngestedRecord:
    return IngestedRecord(
        tenant=tenant,
        connector="servicenow",
        connector_version="1.0.0",
        corpus="kb_knowledge",
        doc_id=doc_id,
        body=body,
        body_mime=body_mime,
        cursor_value=cursor,
        acl=AclScope(principals=principals, public=public),
        citation_fields={
            "url": f"https://sn/kb/{doc_id}",
            "title": title,
            "updated_at": datetime(2024, 1, 1),
        },
        raw={"kb_knowledge_base": kb_base, "sys_updated_on": cursor},
    )


# ---------------------------------------------------------------------------
# 1. Workflow id
# ---------------------------------------------------------------------------


def test_workflow_id_is_deterministic() -> None:
    assert (
        workflow_id(tenant="acme", connector="servicenow", corpus="kb_knowledge")
        == "ingest.acme.servicenow.kb_knowledge"
    )


# ---------------------------------------------------------------------------
# 2. Backfill happy path
# ---------------------------------------------------------------------------


async def test_backfill_ingests_documents_and_persists_cursor() -> None:
    source = _FixtureSource(
        [
            _record(
                doc_id="a",
                body="<h1>Alpha</h1><p>hello world</p>",
                cursor="2024-01-01T00:00:00",
            ),
            _record(
                doc_id="b",
                body="<h1>Beta</h1><p>goodbye world</p>",
                cursor="2024-01-02T00:00:00",
            ),
        ]
    )
    memory = InMemoryEnterpriseMemory()
    outcome = await backfill_workflow(
        source, spec=_kb_spec(), memory=memory
    )

    assert outcome.documents_seen == 2
    assert outcome.chunks_upserted >= 2  # at least one chunk per doc
    assert outcome.last_cursor == "2024-01-02T00:00:00"
    assert memory.document_count() == 2


async def test_binary_record_is_flagged_and_skipped_not_failed() -> None:
    # An object the store reports as binary (e.g. a PDF) is normalised to the
    # binary sentinel upstream; the workflow must recognise-and-skip it (0
    # chunks, counted as skipped) rather than feed the parser or raise — while
    # the cursor still advances so it is not re-scanned forever.
    from ingestion.mime import BINARY_MIME

    source = _FixtureSource(
        [
            _record(
                doc_id="doc.pdf",
                body="",
                cursor="2024-03-01T00:00:00",
                body_mime=BINARY_MIME,
            ),
            _record(
                doc_id="doc.html",
                body="<h1>Readable</h1><p>hello</p>",
                cursor="2024-03-02T00:00:00",
            ),
        ]
    )
    memory = InMemoryEnterpriseMemory()
    outcome = await backfill_workflow(source, spec=_kb_spec(), memory=memory)

    assert outcome.documents_skipped == 1
    assert outcome.documents_seen == 1  # only the html doc was chunked
    assert memory.document_count() == 1
    # Cursor advances past the skipped binary object (page-level watermark).
    assert outcome.last_cursor == "2024-03-02T00:00:00"


# ---------------------------------------------------------------------------
# 3. Delta drives cursor forward
# ---------------------------------------------------------------------------


async def test_delta_only_processes_records_newer_than_cursor() -> None:
    initial = [
        _record(doc_id="a", body="<p>old</p>", cursor="2024-01-01T00:00:00"),
    ]
    source = _FixtureSource(initial)
    memory = InMemoryEnterpriseMemory()
    ingestor = Ingestor(spec=_kb_spec(), memory=memory)

    first = await ingestor.backfill(source)
    assert first.documents_seen == 1
    assert ingestor.cursor == "2024-01-01T00:00:00"

    # Add newer + older records.
    source._records.extend(
        [
            _record(doc_id="b", body="<p>new</p>", cursor="2024-01-05T00:00:00"),
            _record(doc_id="c", body="<p>stale</p>", cursor="2024-01-01T00:00:00"),
        ]
    )

    second = await ingestor.delta(source)
    # Only the strictly-newer record is processed.
    assert second.documents_seen == 1
    assert ingestor.cursor == "2024-01-05T00:00:00"
    # The delta re-upsert did not touch the old doc.
    assert memory.document_count() == 2


async def test_delta_requires_a_prior_cursor() -> None:
    memory = InMemoryEnterpriseMemory()
    ingestor = Ingestor(spec=_kb_spec(), memory=memory)
    with pytest.raises(RuntimeError):
        await ingestor.delta(_FixtureSource([]))


# ---------------------------------------------------------------------------
# 4. ACL capture + query-time enforcement
# ---------------------------------------------------------------------------


async def test_acl_scope_gates_query_visibility() -> None:
    source = _FixtureSource(
        [
            _record(
                doc_id="pub",
                body="<p>everyone can read this</p>",
                cursor="2024-01-01T00:00:00",
                public=True,
                principals=frozenset(),
            ),
            _record(
                doc_id="priv",
                body="<p>internal only widgets</p>",
                cursor="2024-01-02T00:00:00",
                principals=frozenset({"group:kb-internal"}),
            ),
        ]
    )
    memory = InMemoryEnterpriseMemory()
    await backfill_workflow(source, spec=_kb_spec(), memory=memory)

    # Insider sees both.
    insider = frozenset({"user:alice", "group:kb-internal"})
    hits_insider = await memory.search(
        tenant="acme", query="widgets", caller_principals=insider
    )
    assert any(h.doc_id == "priv" for h in hits_insider)

    # Outsider only sees public.
    outsider = frozenset({"user:bob", "group:external"})
    hits_outsider = await memory.search(
        tenant="acme", query="read", caller_principals=outsider
    )
    assert all(h.doc_id != "priv" for h in hits_outsider)
    assert any(h.doc_id == "pub" for h in hits_outsider)


def test_principals_intersect_public_and_private() -> None:
    public = AclScope(public=True)
    private = AclScope(principals=frozenset({"group:kb-internal"}))

    # Public: even empty caller sees it.
    assert principals_intersect(public, frozenset())
    assert principals_intersect(public, {"user:x"})

    # Private: only members see it.
    assert principals_intersect(private, {"group:kb-internal"})
    assert not principals_intersect(private, {"group:external"})
    assert not principals_intersect(private, frozenset())


# ---------------------------------------------------------------------------
# 5. DLP verdict is recorded per chunk
# ---------------------------------------------------------------------------


def _refuse_pii_profile() -> DlpProfile:
    """A profile that REFUSES any PII hit -- exercises the refuse path."""

    return DlpProfile(
        name="test-refuse-pii",
        actions={DataClass.PII: Action.REFUSE},
    )


async def test_dlp_refuse_drops_chunk_and_records_reason() -> None:
    # SSN pattern is in DEFAULT_RULES, mapped to DataClass.PII.
    source = _FixtureSource(
        [
            _record(
                doc_id="poison",
                body="<p>Customer SSN: 123-45-6789 -- do not leak.</p>",
                cursor="2024-01-01T00:00:00",
            ),
        ]
    )
    memory = InMemoryEnterpriseMemory()
    outcome = await backfill_workflow(
        source,
        spec=_kb_spec(),
        memory=memory,
        dlp_profile=_refuse_pii_profile(),
    )

    assert outcome.chunks_refused >= 1
    assert outcome.refused_reasons  # non-empty
    # Nothing containing the raw SSN made it into the store.
    for chunk in memory.all_chunks():
        assert "123-45-6789" not in chunk.text


async def test_dlp_redact_replaces_text_but_still_upserts() -> None:
    redact_profile = DlpProfile(
        name="test-redact-pii",
        actions={DataClass.PII: Action.REDACT},
    )
    source = _FixtureSource(
        [
            _record(
                doc_id="mixed",
                body="<p>Contact: email hello@example.com for support.</p>",
                cursor="2024-01-01T00:00:00",
            ),
        ]
    )
    memory = InMemoryEnterpriseMemory()
    outcome = await backfill_workflow(
        source,
        spec=_kb_spec(),
        memory=memory,
        dlp_profile=redact_profile,
    )

    # The chunk still landed, but not with the raw email.
    assert outcome.chunks_upserted >= 1
    for chunk in memory.all_chunks():
        assert "hello@example.com" not in chunk.text


async def test_chunk_carries_citation_and_section_path() -> None:
    source = _FixtureSource(
        [
            _record(
                doc_id="a",
                body=(
                    "<h1>KB</h1><h2>Auth</h2>"
                    "<p>use oauth for authentication</p>"
                ),
                cursor="2024-01-01T00:00:00",
                title="How to Auth",
            ),
        ]
    )
    memory = InMemoryEnterpriseMemory()
    await backfill_workflow(source, spec=_kb_spec(), memory=memory)

    hits = await memory.search(
        tenant="acme",
        query="oauth",
        caller_principals=frozenset({"group:kb-public"}),
    )
    assert hits
    citation = hits[0].citation
    assert citation.url == "https://sn/kb/a"
    assert citation.title == "How to Auth"
    assert citation.source_connector == "servicenow"
    assert citation.source_version == "1.0.0"
    # Section path is captured on chunks that live inside a heading.
    assert citation.section is not None
    assert "Auth" in citation.section


async def test_upsert_replaces_prior_chunks_on_redelivery() -> None:
    source = _FixtureSource(
        [_record(doc_id="a", body="<p>v1</p>", cursor="2024-01-01T00:00:00")]
    )
    memory = InMemoryEnterpriseMemory()
    await backfill_workflow(source, spec=_kb_spec(), memory=memory)
    assert memory.document_count() == 1
    v1_chunks = [c for c in memory.all_chunks() if c.doc_id == "a"]
    assert any("v1" in c.text for c in v1_chunks)

    # Simulate a delta re-ingest of the same doc with new body.
    updated = [_record(doc_id="a", body="<p>v2</p>", cursor="2024-01-02T00:00:00")]
    await backfill_workflow(_FixtureSource(updated), spec=_kb_spec(), memory=memory)
    a_chunks = [c for c in memory.all_chunks() if c.doc_id == "a"]
    assert all("v1" not in c.text for c in a_chunks)
    assert any("v2" in c.text for c in a_chunks)


async def test_classifier_verdict_flows_into_chunk_data_class() -> None:
    # Record labelled Confidential via MIP header.
    rec = _record(doc_id="a", body="<p>hi</p>", cursor="2024-01-01T00:00:00")
    rec_with_label = rec.model_copy(
        update={
            "raw": {**rec.raw, "sensitivity": "Confidential"},
        }
    )
    source = _FixtureSource([rec_with_label])
    memory = InMemoryEnterpriseMemory()
    await backfill_workflow(source, spec=_kb_spec(), memory=memory)

    chunks = memory.all_chunks()
    assert chunks
    assert all(c.data_class is DataClass.CONFIDENTIAL for c in chunks)
    assert all("header:sensitivity" in c.sensitivity_sources for c in chunks)
