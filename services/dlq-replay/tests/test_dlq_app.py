"""HTTP tests for the dlq-replay admin surface."""

from __future__ import annotations

from httpx import AsyncClient

from dlq_replay import DLQEntry, InMemoryDLQStore
from dlq_replay.replay import InMemoryEmitter


class TestHealthAndStats:
    async def test_healthz(self, client: AsyncClient) -> None:
        resp = await client.get("/v1/dlq/healthz")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["store"] == "InMemoryDLQStore"

    async def test_stats_starts_empty(self, client: AsyncClient) -> None:
        resp = await client.get("/v1/dlq/stats")
        assert resp.status_code == 200
        assert resp.json() == {"total": 0, "pending": 0, "replayed": 0, "discarded": 0}


class TestListAndRead:
    async def test_list_returns_entry_after_ingest(
        self,
        client: AsyncClient,
        store: InMemoryDLQStore,
        sample_entry: DLQEntry,
    ) -> None:
        await store.put(sample_entry)
        resp = await client.get("/v1/dlq")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 1
        assert body[0]["id"] == sample_entry.id

    async def test_list_filters_by_status_query_alias(
        self,
        client: AsyncClient,
        store: InMemoryDLQStore,
        sample_entry: DLQEntry,
    ) -> None:
        await store.put(sample_entry)
        # ``status_filter`` is the Python param; the query alias is ``status``.
        pending = await client.get("/v1/dlq", params={"status": "pending"})
        replayed = await client.get("/v1/dlq", params={"status": "replayed"})
        assert len(pending.json()) == 1
        assert replayed.json() == []

    async def test_get_unknown_id_is_404(self, client: AsyncClient) -> None:
        resp = await client.get("/v1/dlq/nope:nope")
        assert resp.status_code == 404


class TestReplay:
    async def test_replay_emits_and_marks_entry(
        self,
        client: AsyncClient,
        store: InMemoryDLQStore,
        emitter: InMemoryEmitter,
        sample_entry: DLQEntry,
    ) -> None:
        await store.put(sample_entry)
        resp = await client.post(f"/v1/dlq/{sample_entry.id}/replay")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["id"] == sample_entry.id
        assert body["replay_count"] == 1
        # Emitter observed exactly one publish onto the runs topic.
        assert len(emitter.sent) == 1
        sent = emitter.sent[0]
        assert sent.topic == "cf.runs.salesforce-orders"
        headers = dict(sent.headers)
        assert headers["cf-replayed-from"] == sample_entry.id.encode("utf-8")
        # Store now marks the entry replayed with the new run_id.
        entry = await store.get(sample_entry.id)
        assert entry is not None
        assert entry.status.value == "replayed"
        assert entry.replay_run_id is not None

    async def test_second_replay_increments_counter(
        self,
        client: AsyncClient,
        store: InMemoryDLQStore,
        emitter: InMemoryEmitter,
        sample_entry: DLQEntry,
    ) -> None:
        await store.put(sample_entry)
        await client.post(f"/v1/dlq/{sample_entry.id}/replay")
        resp = await client.post(f"/v1/dlq/{sample_entry.id}/replay")
        assert resp.json()["replay_count"] == 2
        assert len(emitter.sent) == 2
        # The two replays MUST have different run_ids so the scheduler
        # doesn't dedup them.
        run_ids = {t.key for t in emitter.sent}
        assert len(run_ids) == 2

    async def test_replay_of_unknown_is_404(self, client: AsyncClient) -> None:
        resp = await client.post("/v1/dlq/nope:nope/replay")
        assert resp.status_code == 404

    async def test_replay_of_discarded_is_409(
        self,
        client: AsyncClient,
        store: InMemoryDLQStore,
        sample_entry: DLQEntry,
    ) -> None:
        await store.put(sample_entry)
        await client.post(
            f"/v1/dlq/{sample_entry.id}/discard",
            json={"reason": "no longer relevant"},
        )
        resp = await client.post(f"/v1/dlq/{sample_entry.id}/replay")
        assert resp.status_code == 409

    async def test_replayed_request_carries_forwarded_idempotency_key(
        self,
        client: AsyncClient,
        store: InMemoryDLQStore,
        emitter: InMemoryEmitter,
        sample_entry: DLQEntry,
    ) -> None:
        await store.put(sample_entry)
        await client.post(f"/v1/dlq/{sample_entry.id}/replay")

        # Decode the emitted RunRequest and confirm the idempotency key
        # was preserved — target-system dedup depends on it.
        from runtime_worker.kafka import decode_request

        decoded = decode_request(emitter.sent[0].value)
        assert decoded.idempotency_key == sample_entry.request.idempotency_key
        # But the run_id was regenerated.
        assert decoded.run_id != sample_entry.request.run_id
        assert decoded.attempt == 1


class TestDiscard:
    async def test_discard_marks_entry_with_reason(
        self,
        client: AsyncClient,
        store: InMemoryDLQStore,
        sample_entry: DLQEntry,
    ) -> None:
        await store.put(sample_entry)
        resp = await client.post(
            f"/v1/dlq/{sample_entry.id}/discard",
            json={"reason": "duplicate of ticket-1234"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "discarded"
        assert body["discard_reason"] == "duplicate of ticket-1234"

    async def test_discard_of_unknown_is_404(self, client: AsyncClient) -> None:
        resp = await client.post("/v1/dlq/nope/discard", json={})
        assert resp.status_code == 404
