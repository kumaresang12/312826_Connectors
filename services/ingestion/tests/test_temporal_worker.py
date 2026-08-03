"""A-P1 Temporal-adapter tests.

The whole module is **skipped** when the ``temporal`` extra is not installed
(mirrors the northbound-mcp SDK-contract skip) so CI stays green without
``temporalio``. When the extra *is* present we assert the workflow/activity
definitions load, and — when a Temporal test server can be started — we run the
workflow end-to-end against an in-memory registry to prove the durable path
produces the same result as the in-process runner.
"""

from __future__ import annotations

import uuid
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
    InMemoryEnterpriseMemory,
    Page,
)

temporalio = pytest.importorskip(
    "temporalio", reason="temporal extra not installed (pip install ingestion[temporal])"
)

from ingestion.temporal_worker import (  # noqa: E402
    INGEST_ACTIVITY,
    INGEST_TASK_QUEUE,
    IngestCorpusWorkflow,
    IngestionActivities,
    build_worker,
)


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


def _record(doc_id: str, cursor: str) -> IngestedRecord:
    return IngestedRecord(
        tenant="acme",
        connector="servicenow",
        connector_version="1.0.0",
        corpus="kb_knowledge",
        doc_id=doc_id,
        body=f"<h1>{doc_id}</h1><p>hello {doc_id}</p>",
        cursor_value=cursor,
        acl=AclScope(principals=frozenset({"group:kb-public"})),
        citation_fields={"url": f"https://sn/{doc_id}", "title": doc_id,
                         "updated_at": datetime(2024, 1, 1)},
        raw={"kb_knowledge_base": "public", "sys_updated_on": cursor},
    )


class _Source:
    def __init__(self, records: list[IngestedRecord]) -> None:
        self._records = sorted(records, key=lambda r: r.cursor_value or "")

    async def pages(self, *, since: str | None) -> AsyncIterator[Page]:
        for r in self._records:
            if since is None or (r.cursor_value or "") > since:
                yield Page(records=(r,), next_cursor=r.cursor_value)


class _Provider:
    def __init__(self, source: _Source) -> None:
        self._source = source

    def build(self, request: IngestRequest) -> _Source:
        return self._source


def _registry() -> IngestionRegistry:
    reg = IngestionRegistry(memory=InMemoryEnterpriseMemory())
    reg.register(
        connector="servicenow",
        corpus="kb_knowledge",
        provider=_Provider(_Source([_record("a", "1"), _record("b", "2")])),
        spec=_spec(),
    )
    return reg


def test_definitions_load() -> None:
    # The decorators attach Temporal metadata; assert both are registered.
    from temporalio import activity, workflow

    assert workflow._Definition.from_class(IngestCorpusWorkflow) is not None
    acts = IngestionActivities(_registry())
    defn = activity._Definition.from_callable(acts.ingest_corpus)
    assert defn is not None
    assert defn.name == INGEST_ACTIVITY
    assert INGEST_TASK_QUEUE == "cf-ingestion"


async def test_workflow_end_to_end() -> None:
    """Run the workflow on a Temporal test server if one can be started."""
    from temporalio.contrib.pydantic import pydantic_data_converter

    try:
        from temporalio.testing import WorkflowEnvironment
    except ImportError:  # pragma: no cover
        pytest.skip("temporalio.testing unavailable")

    try:
        env = await WorkflowEnvironment.start_time_skipping(
            data_converter=pydantic_data_converter
        )
    except Exception as exc:  # pragma: no cover - needs the test-server binary
        pytest.skip(f"no Temporal test server available: {exc}")

    async with env:
        reg = _registry()
        async with build_worker(env.client, reg, task_queue=INGEST_TASK_QUEUE):
            req = IngestRequest(
                tenant="acme",
                connector="servicenow",
                connector_version="1.0.0",
                corpus="kb_knowledge",
                mode="backfill",
            )
            result = await env.client.execute_workflow(
                IngestCorpusWorkflow.run,
                req,
                id=f"{req.temporal_id()}-{uuid.uuid4().hex[:8]}",
                task_queue=INGEST_TASK_QUEUE,
            )
            assert result.documents_seen == 2
            assert result.last_cursor == "2"
            assert reg.memory.document_count() == 2
