"""A-P4 throughput tests: bounded-concurrency fan-out + batched embed/upsert.

The load-bearing invariant is that **throughput knobs never change the
outcome**: raising ``max_concurrency`` or ``upsert_batch_size`` may reorder
*when* work happens, but the counters, cursor, refusal-reason order, and the
set of stored chunks are identical to the original strictly-sequential path
(``max_concurrency=1``, ``upsert_batch_size=1``). The rest of the suite proves
the batching and concurrency actually take effect.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime

import pytest
from cf_core import IngestionSpec
from cf_core.residency import DataClass
from cf_dlp import Action
from cf_dlp.profiles import DlpProfile
from ingestion import (
    AclScope,
    DocumentUpsert,
    IngestedRecord,
    IngestTuning,
    InMemoryEnterpriseMemory,
    Page,
    backfill_workflow,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _MultiPageSource:
    """Yields records split across ``page_size`` pages (cursor-filtered)."""

    def __init__(self, records: list[IngestedRecord], *, page_size: int) -> None:
        self._records = records
        self._page_size = page_size

    async def pages(self, *, since: str | None) -> AsyncIterator[Page]:
        filtered = [
            r
            for r in self._records
            if since is None or (r.cursor_value or "") > since
        ]
        for i in range(0, len(filtered), self._page_size):
            batch = filtered[i : i + self._page_size]
            max_cursor = max(
                (r.cursor_value for r in batch if r.cursor_value is not None),
                default=None,
            )
            yield Page(records=tuple(batch), next_cursor=max_cursor)


@dataclass
class _SpyMemory:
    """Wraps :class:`InMemoryEnterpriseMemory`, recording batch shapes + peak concurrency.

    ``upsert_batch`` awaits a tick so overlapping calls are observable, then
    delegates to the real in-memory store (so ``all_chunks`` / ``document_count``
    stay meaningful for assertions).
    """

    inner: InMemoryEnterpriseMemory = field(default_factory=InMemoryEnterpriseMemory)
    batch_sizes: list[int] = field(default_factory=list)
    _inflight: int = 0
    peak_inflight: int = 0

    async def upsert_chunks(self, **kwargs: object) -> None:  # pragma: no cover
        await self.inner.upsert_chunks(**kwargs)  # type: ignore[arg-type]

    async def upsert_batch(self, documents: Sequence[DocumentUpsert]) -> None:
        self.batch_sizes.append(len(documents))
        self._inflight += 1
        self.peak_inflight = max(self.peak_inflight, self._inflight)
        try:
            await asyncio.sleep(0)  # yield so concurrent flushes overlap
            await self.inner.upsert_batch(documents)
        finally:
            self._inflight -= 1

    async def search(self, **kwargs: object) -> list:  # pragma: no cover
        return await self.inner.search(**kwargs)  # type: ignore[arg-type]

    def document_count(self) -> int:
        return self.inner.document_count()

    def all_chunks(self) -> list:
        return self.inner.all_chunks()


def _spec() -> IngestionSpec:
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


def _record(*, doc_id: str, body: str, cursor: str) -> IngestedRecord:
    return IngestedRecord(
        tenant="acme",
        connector="servicenow",
        connector_version="1.0.0",
        corpus="kb_knowledge",
        doc_id=doc_id,
        body=body,
        body_mime="text/html",
        cursor_value=cursor,
        acl=AclScope(principals=frozenset({"group:kb-public"}), public=False),
        citation_fields={
            "url": f"https://sn/kb/{doc_id}",
            "title": doc_id,
            "updated_at": datetime(2024, 1, 1),
        },
        raw={"kb_knowledge_base": "public-help", "sys_updated_on": cursor},
    )


def _corpus(n: int) -> list[IngestedRecord]:
    """A mixed corpus: normal docs, a binary skip, and a DLP-refused doc."""
    records: list[IngestedRecord] = []
    for i in range(n):
        records.append(
            _record(
                doc_id=f"doc-{i:03d}",
                body=f"<h1>Doc {i}</h1><p>alpha beta gamma {i} content here</p>",
                cursor=f"2024-01-01T00:{i:02d}:00",
            )
        )
    # A binary record (skipped, not parsed).
    binary = _record(
        doc_id="bin", body="", cursor="2024-01-01T01:00:00"
    ).model_copy(update={"body_mime": "application/octet-stream"})
    records.append(binary)
    # A doc whose only chunk is refused by DLP (still upserted empty).
    records.append(
        _record(
            doc_id="poison",
            body="<p>Customer SSN: 123-45-6789 do not leak.</p>",
            cursor="2024-01-01T02:00:00",
        )
    )
    return records


def _refuse_pii() -> DlpProfile:
    return DlpProfile(name="refuse-pii", actions={DataClass.PII: Action.REFUSE})


# ---------------------------------------------------------------------------
# 1. Outcome is invariant to the throughput knobs
# ---------------------------------------------------------------------------


async def test_outcome_is_invariant_to_tuning() -> None:
    records = _corpus(25)

    async def _run(tuning: IngestTuning) -> tuple:
        memory = InMemoryEnterpriseMemory()
        outcome = await backfill_workflow(
            _MultiPageSource(records, page_size=7),
            spec=_spec(),
            memory=memory,
            dlp_profile=_refuse_pii(),
            tuning=tuning,
        )
        return (
            outcome.documents_seen,
            outcome.documents_skipped,
            outcome.chunks_upserted,
            outcome.chunks_refused,
            outcome.last_cursor,
            list(outcome.refused_reasons),
            dict(outcome.data_class_counts),
            memory.document_count(),
        )

    baseline = await _run(IngestTuning(max_concurrency=1, upsert_batch_size=1))
    # Sanity-check a few load-bearing facts about the baseline itself:
    # 25 parseable + 1 all-refused doc reach upsert; the binary is skipped.
    assert baseline[0] == 26  # documents_seen
    assert baseline[1] == 1  # documents_skipped (binary)
    assert baseline[3] == 1  # chunks_refused (poison doc)
    assert baseline[4] == "2024-01-01T02:00:00"  # last_cursor
    assert baseline[7] == 26  # documents in store (poison stored empty)

    for tuning in (
        IngestTuning(max_concurrency=4, upsert_batch_size=1),
        IngestTuning(max_concurrency=1, upsert_batch_size=8),
        IngestTuning(max_concurrency=8, upsert_batch_size=8),
        IngestTuning(max_concurrency=16, upsert_batch_size=32),
    ):
        assert await _run(tuning) == baseline, f"outcome changed under {tuning}"


async def test_sequential_and_concurrent_store_identical_chunks() -> None:
    records = _corpus(12)
    baseline_mem = InMemoryEnterpriseMemory()
    concurrent_mem = InMemoryEnterpriseMemory()

    await backfill_workflow(
        _MultiPageSource(records, page_size=5),
        spec=_spec(),
        memory=baseline_mem,
        dlp_profile=_refuse_pii(),
        tuning=IngestTuning(max_concurrency=1, upsert_batch_size=1),
    )
    await backfill_workflow(
        _MultiPageSource(records, page_size=5),
        spec=_spec(),
        memory=concurrent_mem,
        dlp_profile=_refuse_pii(),
        tuning=IngestTuning(max_concurrency=8, upsert_batch_size=4),
    )

    def _fingerprint(mem: InMemoryEnterpriseMemory) -> list[tuple[str, str, int]]:
        return sorted(
            (c.doc_id, c.text, c.order) for c in mem.all_chunks()
        )

    assert _fingerprint(baseline_mem) == _fingerprint(concurrent_mem)


# ---------------------------------------------------------------------------
# 2. Batching actually batches
# ---------------------------------------------------------------------------


async def test_upserts_are_grouped_into_batches() -> None:
    records = [
        _record(
            doc_id=f"d{i}",
            body=f"<p>content number {i} here</p>",
            cursor=f"2024-01-01T00:{i:02d}:00",
        )
        for i in range(10)
    ]
    spy = _SpyMemory()
    # One page of 10 docs, batch size 4 -> batches of [4, 4, 2].
    await backfill_workflow(
        _MultiPageSource(records, page_size=10),
        spec=_spec(),
        memory=spy,
        tuning=IngestTuning(max_concurrency=8, upsert_batch_size=4),
    )

    assert sum(spy.batch_sizes) == 10
    assert max(spy.batch_sizes) <= 4
    assert len(spy.batch_sizes) == 3  # ceil(10 / 4)


async def test_batch_size_one_is_one_document_per_call() -> None:
    records = [
        _record(doc_id=f"d{i}", body="<p>x y z</p>", cursor=f"2024-01-01T00:{i:02d}:00")
        for i in range(5)
    ]
    spy = _SpyMemory()
    await backfill_workflow(
        _MultiPageSource(records, page_size=5),
        spec=_spec(),
        memory=spy,
        tuning=IngestTuning(max_concurrency=1, upsert_batch_size=1),
    )
    assert spy.batch_sizes == [1, 1, 1, 1, 1]


# ---------------------------------------------------------------------------
# 3. Concurrency is bounded
# ---------------------------------------------------------------------------


async def test_inflight_upserts_never_exceed_max_concurrency() -> None:
    # 20 single-doc batches, limit 3 -> peak in-flight must be <= 3.
    records = [
        _record(doc_id=f"d{i}", body="<p>a b c</p>", cursor=f"2024-01-01T00:{i:02d}:00")
        for i in range(20)
    ]
    spy = _SpyMemory()
    await backfill_workflow(
        _MultiPageSource(records, page_size=20),
        spec=_spec(),
        memory=spy,
        tuning=IngestTuning(max_concurrency=3, upsert_batch_size=1),
    )
    assert spy.peak_inflight <= 3
    assert spy.peak_inflight >= 2  # concurrency did engage (not serialised)


# ---------------------------------------------------------------------------
# 4. Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mc", "bs"),
    [(0, 1), (-1, 1), (1, 0), (1, -5)],
)
def test_tuning_rejects_non_positive_knobs(mc: int, bs: int) -> None:
    with pytest.raises(ValueError):
        IngestTuning(max_concurrency=mc, upsert_batch_size=bs)
