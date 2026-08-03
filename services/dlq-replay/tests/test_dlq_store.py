"""Store + ingest helper tests."""

from __future__ import annotations

import pytest
from runtime_worker.kafka import encode_dlq

from dlq_replay import (
    DLQEntry,
    DLQStatus,
    InMemoryDLQStore,
    ingest_envelope,
    make_entry_id,
)
from conftest import make_request, make_result  # type: ignore[import-not-found]


class TestEntryId:
    def test_stable_across_calls(self) -> None:
        req = make_request(run_id="run-42")
        assert make_entry_id(req) == "salesforce-orders:run-42"

    def test_encodes_connector_and_run_id(self) -> None:
        req = make_request(connector="postgres-cdc", run_id="run-7")
        assert make_entry_id(req) == "postgres-cdc:run-7"


class TestInMemoryStore:
    async def test_put_and_get(self, sample_entry: DLQEntry) -> None:
        store = InMemoryDLQStore()
        await store.put(sample_entry)
        got = await store.get(sample_entry.id)
        assert got is sample_entry
        assert await store.size() == 1

    async def test_put_duplicate_id_refreshes_payload(
        self, sample_entry: DLQEntry
    ) -> None:
        store = InMemoryDLQStore()
        await store.put(sample_entry)

        # Different attempt count on the same run_id — should NOT create
        # a second row, but should refresh the request+result payload.
        req2 = make_request(attempt=7)
        res2 = make_result(req2)
        dup = DLQEntry(
            id=sample_entry.id,
            tenant=req2.tenant,
            connector=req2.connector,
            capability=req2.capability,
            request=req2,
            result=res2,
        )
        await store.put(dup)
        assert await store.size() == 1
        got = await store.get(sample_entry.id)
        assert got is not None
        assert got.request.attempt == 7

    async def test_list_filters_by_status(self, sample_entry: DLQEntry) -> None:
        store = InMemoryDLQStore()
        await store.put(sample_entry)
        pending = await store.list(status=DLQStatus.PENDING)
        replayed = await store.list(status=DLQStatus.REPLAYED)
        assert len(pending) == 1
        assert replayed == []

    async def test_list_filters_by_tenant_and_connector(
        self, sample_entry: DLQEntry
    ) -> None:
        store = InMemoryDLQStore()
        await store.put(sample_entry)
        assert len(await store.list(tenant="acme")) == 1
        assert await store.list(tenant="other") == []
        assert len(await store.list(connector="salesforce-orders")) == 1
        assert await store.list(connector="postgres-cdc") == []

    async def test_list_respects_limit(self, sample_entry: DLQEntry) -> None:
        store = InMemoryDLQStore()
        # Build a batch of distinct entries by mutating the id.
        for i in range(5):
            req = make_request(run_id=f"run-{i}")
            res = make_result(req)
            await store.put(
                DLQEntry(
                    id=make_entry_id(req),
                    tenant=req.tenant,
                    connector=req.connector,
                    capability=req.capability,
                    request=req,
                    result=res,
                )
            )
        assert len(await store.list(limit=3)) == 3

    async def test_capacity_evicts_terminal_before_pending(self) -> None:
        store = InMemoryDLQStore(capacity=2)
        # Two pending entries, one already marked replayed.
        req1 = make_request(run_id="r1")
        req2 = make_request(run_id="r2")
        req3 = make_request(run_id="r3")
        for req in (req1, req2):
            await store.put(
                DLQEntry(
                    id=make_entry_id(req),
                    tenant=req.tenant,
                    connector=req.connector,
                    capability=req.capability,
                    request=req,
                    result=make_result(req),
                )
            )
        # Manually mark r1 replayed.
        r1 = await store.get(make_entry_id(req1))
        assert r1 is not None
        r1.status = DLQStatus.REPLAYED
        await store.update(r1)
        # Adding r3 pushes size to 3; evictor must drop r1 (terminal), not r2 (pending).
        await store.put(
            DLQEntry(
                id=make_entry_id(req3),
                tenant=req3.tenant,
                connector=req3.connector,
                capability=req3.capability,
                request=req3,
                result=make_result(req3),
            )
        )
        assert await store.get(make_entry_id(req1)) is None
        assert await store.get(make_entry_id(req2)) is not None
        assert await store.get(make_entry_id(req3)) is not None

    def test_capacity_must_be_nonnegative(self) -> None:
        with pytest.raises(ValueError, match="capacity"):
            InMemoryDLQStore(capacity=-1)


class TestIngestEnvelope:
    async def test_ingests_a_valid_runtime_worker_envelope(self) -> None:
        store = InMemoryDLQStore()
        req = make_request()
        res = make_result(req)
        entry = await ingest_envelope(store, encode_dlq(req, res))
        assert entry.tenant == req.tenant
        assert entry.connector == req.connector
        assert entry.status is DLQStatus.PENDING
        # And it's actually in the store.
        assert await store.get(entry.id) is entry

    async def test_rejects_malformed_envelope(self) -> None:
        store = InMemoryDLQStore()
        with pytest.raises(ValueError, match="request.*result"):
            await ingest_envelope(store, b'{"bogus": true}')
