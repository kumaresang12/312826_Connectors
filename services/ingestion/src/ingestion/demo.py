"""Credential-free demo corpus for exercising the durable ingestion path.

Real connector corpora (ServiceNow ``kb_knowledge``, SharePoint ``documents``,
S3 ``objects``) need live credentials to page a source, which makes a
crash-and-resume durability demo awkward to run locally. This module provides a
**synthetic** :class:`~ingestion.source.Source` that needs no external system:
it emits a fixed number of small documents across pages, sleeping between pages
so a backfill runs long enough to kill the worker mid-run and watch Temporal
resume it from the last heartbeated cursor.

It is wired only when ``CF_INGEST_DEMO`` is truthy (see ``ingestion.__main__``)
— it never registers in a default worker, so production task queues stay clean.

Cursor discipline
-----------------
The cursor is the zero-padded document index (``"000000"``, ``"000001"`` …) so
**string** comparison — what the workflow/driver uses — is monotonic. On resume
the source is handed ``since=<last cursor>`` and skips everything at or before
it, so the run continues rather than restarting the corpus.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from cf_core.ingestion import CitationSpec, IngestionSpec
from cf_core.residency import DataClass

from ingestion.acl import AclScope
from ingestion.durable import IngestionRegistry, IngestRequest
from ingestion.record import IngestedRecord
from ingestion.source import Page, Source

#: Demo corpus identity. Kept distinct from any real connector name so a demo
#: run can never collide with a live corpus in the registry.
DEMO_CONNECTOR = "demo"
DEMO_CONNECTOR_VERSION = "0.0.0"
DEMO_CORPUS = "docs"

DEFAULT_DEMO_DOCS = 200
DEFAULT_DEMO_PAGE_SIZE = 10
DEFAULT_DEMO_DELAY_SECONDS = 1.5

#: Cursor width — zero-pad the index so lexical order == numeric order.
_CURSOR_WIDTH = 6


def demo_spec() -> IngestionSpec:
    """The :class:`IngestionSpec` for the synthetic ``demo/docs`` corpus."""
    return IngestionSpec(
        corpus=DEMO_CORPUS,
        capability="noop",  # the demo source is self-driving; no connector call
        cursor_field="cursor",
        doc_id_field="id",
        body_field="body",
        body_mime="text/plain",
        acl_field=None,
        sensitivity_default=DataClass.INTERNAL,
        citation=CitationSpec(url="url", title="title", updated_at="updated_at"),
    )


class DemoSource:
    """A pageable synthetic corpus (no external dependencies)."""

    def __init__(
        self,
        *,
        tenant: str,
        docs: int = DEFAULT_DEMO_DOCS,
        page_size: int = DEFAULT_DEMO_PAGE_SIZE,
        delay_seconds: float = DEFAULT_DEMO_DELAY_SECONDS,
    ) -> None:
        self._tenant = tenant
        self._docs = max(1, docs)
        self._page_size = max(1, page_size)
        self._delay_seconds = max(0.0, delay_seconds)

    async def pages(self, *, since: str | None) -> AsyncIterator[Page]:
        batch: list[IngestedRecord] = []
        batch_cursor: str | None = None
        for i in range(self._docs):
            cursor = f"{i:0{_CURSOR_WIDTH}d}"
            # Resume filter: skip everything already durably processed.
            if since is not None and cursor <= since:
                continue
            batch.append(self._record(i, cursor))
            batch_cursor = cursor
            if len(batch) >= self._page_size:
                # Sleep *before* yielding so a page always represents real work
                # in flight when a crash lands — the heartbeat then records this
                # page's cursor as the resume point.
                if self._delay_seconds:
                    await asyncio.sleep(self._delay_seconds)
                yield Page(records=tuple(batch), next_cursor=batch_cursor)
                batch = []
                batch_cursor = None
        if batch:
            if self._delay_seconds:
                await asyncio.sleep(self._delay_seconds)
            yield Page(records=tuple(batch), next_cursor=batch_cursor)

    def _record(self, index: int, cursor: str) -> IngestedRecord:
        doc_id = f"demo-doc-{cursor}"
        body = (
            f"Demo document number {index}. This synthetic corpus exercises the "
            f"durable ingestion pipeline: parse, chunk, classify, DLP-scan, and "
            f"upsert into Enterprise Memory. Record {index} of the demo backfill."
        )
        return IngestedRecord(
            tenant=self._tenant,
            connector=DEMO_CONNECTOR,
            connector_version=DEMO_CONNECTOR_VERSION,
            corpus=DEMO_CORPUS,
            doc_id=doc_id,
            body=body,
            body_mime="text/plain",
            cursor_value=cursor,
            acl=AclScope(public=True),
            citation_fields={
                "url": f"cf://demo/docs/{doc_id}",
                "title": f"Demo document {index}",
                "updated_at": None,
            },
            raw={"id": doc_id, "cursor": cursor, "index": index},
        )


class DemoSourceProvider:
    """Builds a :class:`DemoSource` for an :class:`IngestRequest`."""

    def __init__(
        self,
        *,
        docs: int = DEFAULT_DEMO_DOCS,
        page_size: int = DEFAULT_DEMO_PAGE_SIZE,
        delay_seconds: float = DEFAULT_DEMO_DELAY_SECONDS,
    ) -> None:
        self._docs = docs
        self._page_size = page_size
        self._delay_seconds = delay_seconds

    def build(self, request: IngestRequest) -> Source:
        return DemoSource(
            tenant=request.tenant,
            docs=self._docs,
            page_size=self._page_size,
            delay_seconds=self._delay_seconds,
        )


def register_demo_corpus(
    registry: IngestionRegistry,
    *,
    docs: int = DEFAULT_DEMO_DOCS,
    page_size: int = DEFAULT_DEMO_PAGE_SIZE,
    delay_seconds: float = DEFAULT_DEMO_DELAY_SECONDS,
) -> None:
    """Register the synthetic ``demo/docs`` corpus into ``registry``."""
    registry.register(
        connector=DEMO_CONNECTOR,
        corpus=DEMO_CORPUS,
        provider=DemoSourceProvider(
            docs=docs, page_size=page_size, delay_seconds=delay_seconds
        ),
        spec=demo_spec(),
    )


__all__ = [
    "DEMO_CONNECTOR",
    "DEMO_CONNECTOR_VERSION",
    "DEMO_CORPUS",
    "DemoSource",
    "DemoSourceProvider",
    "demo_spec",
    "register_demo_corpus",
]
