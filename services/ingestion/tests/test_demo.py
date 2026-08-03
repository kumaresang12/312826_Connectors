"""Tests for the synthetic demo corpus + its resume semantics.

The demo source is what makes the durability demo runnable without live
credentials, so its two contracts matter: a full backfill yields every doc, and
a ``since`` cursor resumes strictly after the last durably-processed record
(exactly what a Temporal activity retry replays after a worker crash).
"""

from __future__ import annotations

from ingestion.demo import (
    DEMO_CONNECTOR,
    DEMO_CONNECTOR_VERSION,
    DEMO_CORPUS,
    DemoSource,
    register_demo_corpus,
)
from ingestion.durable import IngestionRegistry, IngestRequest, run_ingestion
from ingestion.memory import InMemoryEnterpriseMemory


async def _drain(source: DemoSource, *, since: str | None) -> list[str]:
    cursors: list[str] = []
    async for page in source.pages(since=since):
        for rec in page.records:
            assert rec.cursor_value is not None
            cursors.append(rec.cursor_value)
    return cursors


async def test_backfill_yields_every_doc_in_monotonic_order() -> None:
    source = DemoSource(tenant="dev", docs=25, page_size=10, delay_seconds=0.0)
    cursors = await _drain(source, since=None)
    assert len(cursors) == 25
    assert cursors == sorted(cursors)  # lexical == numeric via zero-padding
    assert cursors[0] == "000000"
    assert cursors[-1] == "000024"


async def test_since_resumes_strictly_after_cursor() -> None:
    source = DemoSource(tenant="dev", docs=25, page_size=10, delay_seconds=0.0)
    # Resume as if a crash left the durable cursor at doc 9.
    cursors = await _drain(source, since="000009")
    assert cursors[0] == "000010"
    assert len(cursors) == 15  # 10..24 inclusive
    assert all(c > "000009" for c in cursors)


async def test_registered_corpus_runs_end_to_end_and_resumes() -> None:
    memory = InMemoryEnterpriseMemory()
    registry = IngestionRegistry(memory=memory)
    register_demo_corpus(registry, docs=20, page_size=5, delay_seconds=0.0)

    request = IngestRequest(
        tenant="dev",
        connector=DEMO_CONNECTOR,
        connector_version=DEMO_CONNECTOR_VERSION,
        corpus=DEMO_CORPUS,
        mode="backfill",
    )

    # A "crashed" first attempt that resumed nothing sees the whole corpus.
    full = await run_ingestion(registry, request)
    assert full.documents_seen == 20
    assert full.last_cursor == "000019"
    assert memory.document_count() == 20

    # A resumed attempt (resume_cursor set, as a Temporal heartbeat would) only
    # processes what remains — proving the cursor, not the counters, is durable.
    resumed = await run_ingestion(registry, request, resume_cursor="000014")
    assert resumed.documents_seen == 5  # docs 15..19
    assert resumed.last_cursor == "000019"
