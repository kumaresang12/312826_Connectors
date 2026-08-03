"""A-P1 durable-core tests (offline; no ``temporalio`` required).

These exercise :func:`ingestion.durable.run_ingestion` and the registry — the
pure driver the Temporal activity wraps. The Temporal glue itself is covered
by ``test_temporal_worker.py`` (skipped when the extra is absent).

Properties pinned:

1. Backfill drives every page and populates a serializable :class:`IngestResult`.
2. ``on_page`` is called once per page with the running cursor (the heartbeat
   the activity uses for liveness + resume).
3. ``resume_cursor`` skips already-checkpointed pages (crash-resume).
4. Delta requires a ``since``; a backfill starts from the beginning.
5. Registry resolution + request-id determinism.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime

import pytest
from cf_core import IngestionSpec
from cf_core.residency import DataClass
from ingestion import (
    AclScope,
    IngestedRecord,
    IngestionRegistry,
    IngestRequest,
    IngestResult,
    InMemoryEnterpriseMemory,
    Page,
    run_ingestion,
    workflow_id,
)


def _kb_spec() -> IngestionSpec:
    return IngestionSpec(
        corpus="kb_knowledge",
        capability="list_kb_articles",
        cursor_field="sys_updated_on",
        body_field="text",
        body_mime="text/html",
        chunk_tokens=128,
        chunk_overlap=16,
        acl_field="kb_knowledge_base",
        sensitivity_default=DataClass.INTERNAL,
    )


def _record(*, doc_id: str, cursor: str) -> IngestedRecord:
    return IngestedRecord(
        tenant="acme",
        connector="servicenow",
        connector_version="1.0.0",
        corpus="kb_knowledge",
        doc_id=doc_id,
        body=f"<h1>{doc_id}</h1><p>hello world {doc_id}</p>",
        body_mime="text/html",
        cursor_value=cursor,
        acl=AclScope(principals=frozenset({"group:kb-public"})),
        citation_fields={
            "url": f"https://sn/kb/{doc_id}",
            "title": doc_id,
            "updated_at": datetime(2024, 1, 1),
        },
        raw={"kb_knowledge_base": "public", "sys_updated_on": cursor},
    )


class _PagedSource:
    """Multi-page fixture source: records after ``since`` in fixed-size pages."""

    def __init__(self, records: list[IngestedRecord], *, page_size: int = 1) -> None:
        self._records = sorted(records, key=lambda r: r.cursor_value or "")
        self._page_size = page_size

    async def pages(self, *, since: str | None) -> AsyncIterator[Page]:
        newer = [
            r for r in self._records if since is None or (r.cursor_value or "") > since
        ]
        for i in range(0, len(newer), self._page_size):
            batch = newer[i : i + self._page_size]
            yield Page(
                records=tuple(batch),
                next_cursor=batch[-1].cursor_value,
            )


class _Provider:
    """A :class:`SourceProvider` returning a fixed paged source."""

    def __init__(self, source: _PagedSource) -> None:
        self._source = source

    def build(self, request: IngestRequest) -> _PagedSource:
        return self._source


def _registry(source: _PagedSource) -> IngestionRegistry:
    reg = IngestionRegistry(memory=InMemoryEnterpriseMemory())
    reg.register(
        connector="servicenow",
        corpus="kb_knowledge",
        provider=_Provider(source),
        spec=_kb_spec(),
    )
    return reg


def _request(mode: str = "backfill", since: str | None = None) -> IngestRequest:
    return IngestRequest(
        tenant="acme",
        connector="servicenow",
        connector_version="1.0.0",
        corpus="kb_knowledge",
        mode=mode,  # type: ignore[arg-type]
        since=since,
    )


# 1. Backfill drives everything + serializable result.
async def test_backfill_processes_all_pages() -> None:
    src = _PagedSource(
        [_record(doc_id=d, cursor=c) for d, c in [("a", "1"), ("b", "2"), ("c", "3")]],
        page_size=1,
    )
    reg = _registry(src)
    result = await run_ingestion(reg, _request())

    assert isinstance(result, IngestResult)
    assert result.documents_seen == 3
    assert result.chunks_upserted >= 3
    assert result.last_cursor == "3"
    assert reg.memory.document_count() == 3
    # Histogram keys are strings (JSON-native), not enums.
    assert all(isinstance(k, str) for k in result.data_class_counts)


# 2. on_page heartbeat fires once per page with the running cursor.
async def test_on_page_heartbeats_each_page_cursor() -> None:
    src = _PagedSource(
        [_record(doc_id=d, cursor=c) for d, c in [("a", "1"), ("b", "2"), ("c", "3")]],
        page_size=1,
    )
    reg = _registry(src)
    seen: list[str | None] = []
    await run_ingestion(reg, _request(), on_page=seen.append)

    assert seen == ["1", "2", "3"]


# 3. resume_cursor skips already-checkpointed pages.
async def test_resume_cursor_skips_completed_pages() -> None:
    src = _PagedSource(
        [_record(doc_id=d, cursor=c) for d, c in [("a", "1"), ("b", "2"), ("c", "3")]],
        page_size=1,
    )
    reg = _registry(src)
    # Simulate a crash after page "2": resume must only process "c" (cursor 3).
    result = await run_ingestion(reg, _request(), resume_cursor="2")

    assert result.documents_seen == 1
    assert result.last_cursor == "3"
    assert reg.memory.document_count() == 1


# 4a. Delta requires a since cursor.
async def test_delta_requires_since() -> None:
    src = _PagedSource([_record(doc_id="a", cursor="1")])
    reg = _registry(src)
    with pytest.raises(ValueError, match="delta"):
        await run_ingestion(reg, _request(mode="delta", since=None))


# 4b. Delta only processes records strictly newer than since.
async def test_delta_processes_only_newer() -> None:
    src = _PagedSource(
        [_record(doc_id=d, cursor=c) for d, c in [("a", "1"), ("b", "2"), ("c", "3")]],
    )
    reg = _registry(src)
    result = await run_ingestion(reg, _request(mode="delta", since="2"))

    assert result.documents_seen == 1
    assert result.last_cursor == "3"


# 4c. resolve_auto lowers 'auto' to backfill/delta; passes others through.
def test_resolve_auto_lowers_to_backfill_and_delta() -> None:
    from ingestion.durable import resolve_auto

    auto = _request(mode="auto")
    # No prior cursor -> fresh backfill (since cleared).
    back = resolve_auto(auto, None)
    assert back.mode == "backfill"
    assert back.since is None
    # A prior cursor -> delta resuming from it.
    delta = resolve_auto(auto, "42")
    assert delta.mode == "delta"
    assert delta.since == "42"
    # Non-auto requests are returned unchanged.
    explicit = _request(mode="delta", since="7")
    assert resolve_auto(explicit, "999") is explicit


# 4d. run_ingestion defensively lowers a stray 'auto' to a backfill.
async def test_auto_mode_defaults_to_backfill_in_driver() -> None:
    src = _PagedSource(
        [_record(doc_id=d, cursor=c) for d, c in [("a", "1"), ("b", "2")]],
        page_size=1,
    )
    reg = _registry(src)
    result = await run_ingestion(reg, _request(mode="auto"))
    assert result.documents_seen == 2
    assert result.last_cursor == "2"


# 5a. Unknown corpus raises a clear KeyError.
async def test_registry_resolve_unknown_raises() -> None:
    reg = IngestionRegistry(memory=InMemoryEnterpriseMemory())
    with pytest.raises(KeyError, match="no ingestion source registered"):
        await run_ingestion(reg, _request())


# 5b. Request id is the deterministic workflow id.
def test_request_temporal_id_matches_workflow_id() -> None:
    req = _request()
    assert req.temporal_id() == workflow_id(
        tenant="acme", connector="servicenow", corpus="kb_knowledge"
    )
    assert req.temporal_id() == "ingest.acme.servicenow.kb_knowledge"
