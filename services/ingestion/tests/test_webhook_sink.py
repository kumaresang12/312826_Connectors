"""Tests for the webhook → Enterprise Memory receiver.

Two things are worth proving here beyond the happy path, because both are
what separate this from a naive "forward the records at Cognee" shim:

* the signature is the only thing standing between the open internet and a
  tenant's memory, so every way of getting it wrong must be a 401;
* deliveries go through the *real* ingestion pipeline, so governance
  (classification, citations, the binary-skip gate) must be observable on
  what lands in memory; and
* a delivery that names objects without carrying them must still ingest them,
  because that is the shape that makes object size irrelevant — the receiver
  fetches each body from the source instead of the event transporting it.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

import pytest
from cf_core import ConnectionConfig, ExecutionPlan, PlanPartition
from cf_core.events import EventEnvelope
from cf_core.ingestion import CitationSpec, IngestionSpec
from cf_core.residency import DataClass
from cf_sdk import RetryableError, RunContext, TerminalError
from fastapi.testclient import TestClient
from ingestion.hydrate import BodyHydrator
from ingestion.memory import InMemoryEnterpriseMemory
from ingestion.webhook_sink import (
    SinkSettings,
    SpecResolver,
    create_app,
    records_from_envelope,
)

SECRET = b"a" * 32
TENANT = "acme-eu"
CONNECTION_ID = "e6d88201-fc39-4775-bdb0-6cb774ffb398"

#: Mirrors what the aws-s3 wheel declares for its sync_objects corpus, so the
#: mapping under test is the one the real connector drives — including the
#: ``fetch_capability`` that lets a metadata-only delivery be hydrated.
S3_SPEC = IngestionSpec(
    corpus="objects",
    capability="sync_objects",
    cursor_field="last_modified",
    doc_id_field="key",
    body_field="body",
    body_mime="text/plain",
    mime_field="content_type",
    fetch_capability="get_object",
    acl_field=None,
    sensitivity_default=DataClass.INTERNAL,
    citation=CitationSpec(url="key", title="key", updated_at="last_modified"),
)

#: The fake bucket the hydrator reads from: ``key -> (bytes, content_type)``.
#: Module-level because plugins are discovered as *classes* and instantiated
#: per fetch, exactly as the real loader does.
_BUCKET: dict[str, tuple[bytes, str]] = {}

#: Set to raise from ``execute`` to simulate an upstream failure.
_FETCH_ERROR: list[Exception] = []


@dataclass(frozen=True)
class _FakePackage:
    version: str
    ingestion: tuple[IngestionSpec, ...]


class _FakeS3Plugin:
    """Stands in for the aws-s3 wheel: declares the spec, serves get_object."""

    async def spec(self) -> _FakePackage:
        return _FakePackage(version="0.1.0", ingestion=(S3_SPEC,))

    async def plan(
        self, config: ConnectionConfig, capability: str, input: dict[str, Any]
    ) -> ExecutionPlan:
        assert capability == "get_object"
        # The hydrator addresses the capability by the spec's doc_id_field,
        # which for S3 is `key`. If that contract breaks, this KeyErrors.
        key = input["key"]
        return ExecutionPlan(
            plan_id=f"s3-get-{key}",
            capability=capability,
            partitions=(PlanPartition(key=key, bounds={"key": key}),),
            hints={"key": key, "max_bytes": int(input["max_bytes"])},
        )

    async def execute(
        self, context: RunContext, config: ConnectionConfig, plan: ExecutionPlan
    ) -> AsyncIterator[dict[str, Any]]:
        if _FETCH_ERROR:
            raise _FETCH_ERROR[0]
        key = str(plan.hints["key"])
        max_bytes = int(plan.hints["max_bytes"])
        data, content_type = _BUCKET[key]
        yield {
            "key": key,
            "content_type": content_type,
            "size": len(data),
            "etag": "d41d8cd98f00b204e9800998ecf8427e",
            "last_modified": "2026-07-01T00:00:00Z",
            "truncated": len(data) > max_bytes,
            "body_base64": base64.b64encode(data[:max_bytes]).decode("ascii"),
        }


class _FakeConnections:
    """Stands in for the control-plane lookup of the event's connection."""

    async def resolve(self, *, tenant: str, connector: str, connection_id: str) -> ConnectionConfig:
        assert connection_id == CONNECTION_ID
        return ConnectionConfig(
            connector=connector,
            connector_version="0.1.0",
            tenant=tenant,
            values={"region": "eu-west-2", "bucket": "karthik-cf"},
        )


class _CountingMemory(InMemoryEnterpriseMemory):
    """Counts upsert calls — the unit Cognee turns into a cognify."""

    def __init__(self) -> None:
        super().__init__()
        self.upserts = 0

    async def upsert_batch(self, documents: Any) -> None:
        self.upserts += 1
        await super().upsert_batch(documents)


class _SlowMemory(InMemoryEnterpriseMemory):
    """Takes longer than the sender is willing to wait."""

    def __init__(self, delay: float = 0.3) -> None:
        super().__init__()
        self._delay = delay

    async def upsert_batch(self, documents: Any) -> None:
        await asyncio.sleep(self._delay)
        await super().upsert_batch(documents)


class _SlowBrokenMemory(InMemoryEnterpriseMemory):
    """Fails, but only after the request has had to be acknowledged."""

    def __init__(self, delay: float = 0.3) -> None:
        super().__init__()
        self._delay = delay
        self.calls = 0

    async def upsert_batch(self, documents: Any) -> None:
        self.calls += 1
        await asyncio.sleep(self._delay)
        raise RuntimeError("cognee is down")


def _await_outcome(client: TestClient, *, timeout: float = 5.0) -> dict[str, Any]:
    """Poll ``/statusz`` until a background delivery records its outcome."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        recent = client.get("/statusz").json()["recent"]
        if recent:
            return dict(recent[-1])
        time.sleep(0.05)
    raise AssertionError("no delivery outcome was recorded")


@pytest.fixture(autouse=True)
def _clean_bucket() -> Iterator[None]:
    _BUCKET.clear()
    _FETCH_ERROR.clear()
    yield
    _BUCKET.clear()
    _FETCH_ERROR.clear()


def _resolver() -> SpecResolver:
    return SpecResolver(plugins={"aws-s3": _FakeS3Plugin})


def _hydrator(**overrides: Any) -> BodyHydrator:
    return BodyHydrator(
        connections=_FakeConnections(),  # type: ignore[arg-type]
        plugins={"aws-s3": _FakeS3Plugin},  # type: ignore[dict-item]
        **overrides,
    )


def _settings(**overrides: Any) -> SinkSettings:
    base = {"secret": SECRET, "path": "/hooks/cf"}
    base.update(overrides)
    return SinkSettings(**base)  # type: ignore[arg-type]


def _object(key: str, body: str, *, content_type: str = "text/plain") -> dict[str, Any]:
    return {
        "key": key,
        "size": len(body),
        "etag": "d41d8cd98f00b204e9800998ecf8427e",
        "last_modified": "2026-07-01T00:00:00Z",
        "storage_class": "STANDARD",
        "content_type": content_type,
        "truncated": False,
        "body": body,
    }


def _listed(key: str, *, size: int = 0, truncated: bool = False) -> dict[str, Any]:
    """One object as ``sync_objects`` lists it: metadata, no body.

    This is the delivery shape that keeps object bytes off the event plane, so
    it is the shape most of the fetch tests use.
    """
    record: dict[str, Any] = {
        "key": key,
        "size": size,
        "etag": "d41d8cd98f00b204e9800998ecf8427e",
        "last_modified": "2026-07-01T00:00:00Z",
        "storage_class": "STANDARD",
    }
    if truncated:
        record["truncated"] = True
    return record


def _envelope(
    records: list[dict[str, Any]],
    *,
    status: str = "ok",
    capability: str = "sync_objects",
    connector: str = "aws-s3",
    event_id: str | None = None,
    data_classes: list[Any] | None = None,
) -> bytes:
    payload: dict[str, Any] = {
        "run_id": "run-1",
        "status": status,
        "attempts": 1,
        "records": records,
        "error_type": None,
        "error_message": None,
    }
    if data_classes is not None:
        payload["data_classes"] = data_classes
    envelope = EventEnvelope(
        tenant_id=TENANT,
        connection_id="e6d88201-fc39-4775-bdb0-6cb774ffb398",
        connector=connector,
        capability=capability,
        payload=payload,
    )
    data = envelope.model_dump(mode="json")
    if event_id is not None:
        data["id"] = event_id
    # Same serialisation the delivery worker signs: compact and key-sorted.
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def _headers(
    body: bytes,
    *,
    secret: bytes = SECRET,
    timestamp: int | None = None,
    scheme: str = "v1",
    event_id: str = "evt-1",
) -> dict[str, str]:
    ts = int(time.time()) if timestamp is None else timestamp
    mac = hmac.new(secret, f"{ts}.".encode() + body, sha256).hexdigest()
    return {
        "content-type": "application/json",
        "x-cf-signature": f"{scheme}={mac}",
        "x-cf-timestamp": str(ts),
        "x-cf-event-id": event_id,
        "x-cf-delivery-id": "dlv-1",
    }


def _client(
    memory: InMemoryEnterpriseMemory,
    *,
    hydrator: BodyHydrator | None = None,
    **overrides: Any,
) -> TestClient:
    settings = _settings(**overrides)
    if hydrator is None and settings.hydrate:
        hydrator = _hydrator()
    app = create_app(settings=settings, memory=memory, resolver=_resolver(), hydrator=hydrator)
    return TestClient(app)


class TestSlowDeliveries:
    """The sender allows 10s per attempt; a large object takes minutes.

    Answering only when the work is done means every attempt times out while
    the receiver keeps going, so the sender's six retries start six ingests of
    the same object and dead-letter a delivery that actually succeeded. That
    happened in production before this behaviour existed.
    """

    def test_work_that_outlives_the_request_is_accepted(self) -> None:
        memory = _SlowMemory()
        body = _envelope([_object("a.txt", "hello")])
        with _client(memory, sync_budget_seconds=0.05) as client:
            resp = client.post("/hooks/cf", content=body, headers=_headers(body))

            assert resp.status_code == 202
            assert resp.json()["status"] == "accepted"
            assert resp.json()["documents_expected"] == 1
            outcome = _await_outcome(client)

        assert outcome["status"] == "ingested"
        assert outcome["chunks_upserted"] == 1
        assert memory._store  # it really did land, after the reply

    def test_a_retry_of_accepted_work_does_not_repeat_it(self) -> None:
        """The fix for the storm: six attempts must not mean six ingests."""
        memory = _SlowMemory()
        body = _envelope([_object("a.txt", "hello")])
        with _client(memory, sync_budget_seconds=0.05) as client:
            first = client.post("/hooks/cf", content=body, headers=_headers(body))
            second = client.post("/hooks/cf", content=body, headers=_headers(body))

            assert first.status_code == 202
            assert second.json()["status"] == "duplicate"
            _await_outcome(client)

        assert len(memory._store) == 1

    def test_failure_after_acceptance_is_recorded_and_unclaimed(self) -> None:
        """Nothing else will retry it, so the id must not stay claimed."""
        memory = _SlowBrokenMemory()
        body = _envelope([_object("a.txt", "hello")])
        with _client(memory, sync_budget_seconds=0.05, background_attempts=1) as client:
            assert client.post("/hooks/cf", content=body, headers=_headers(body)).status_code == 202
            outcome = _await_outcome(client)
            assert outcome["status"] == "failed"
            assert "cognee is down" in outcome["error"]

            # Unclaimed, so a redelivery is honoured rather than swallowed.
            again = client.post("/hooks/cf", content=body, headers=_headers(body))
            assert again.json()["status"] != "duplicate"

    def test_failure_within_the_budget_still_asks_the_sender_to_retry(self) -> None:
        """The sender's retry is durable, so prefer it whenever it is available."""
        memory = _SlowBrokenMemory(delay=0.0)
        body = _envelope([_object("a.txt", "hello")])
        with _client(memory, sync_budget_seconds=5.0) as client:
            resp = client.post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.status_code == 503


class TestSignature:
    """Every route to an unverifiable delivery must be a 401."""

    @pytest.mark.parametrize(
        ("kwargs", "why"),
        [
            ({"secret": b"b" * 32}, "wrong secret"),
            ({"timestamp": int(time.time()) - 4000}, "stale timestamp"),
            ({"timestamp": int(time.time()) + 4000}, "future timestamp"),
            ({"scheme": "v2"}, "unknown scheme"),
        ],
    )
    def test_rejected(self, kwargs: dict[str, Any], why: str) -> None:
        memory = InMemoryEnterpriseMemory()
        body = _envelope([_object("a.txt", "hello")])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body, **kwargs))
        assert resp.status_code == 401, why
        assert memory._store == {}

    def test_missing_headers_rejected(self) -> None:
        body = _envelope([_object("a.txt", "hello")])
        resp = _client(InMemoryEnterpriseMemory()).post(
            "/hooks/cf", content=body, headers={"content-type": "application/json"}
        )
        assert resp.status_code == 401

    def test_tampered_body_rejected(self) -> None:
        """Signing one body and sending another must not pass."""
        memory = InMemoryEnterpriseMemory()
        signed = _envelope([_object("a.txt", "hello")])
        tampered = _envelope([_object("a.txt", "goodbye")])
        resp = _client(memory).post("/hooks/cf", content=tampered, headers=_headers(signed))
        assert resp.status_code == 401
        assert memory._store == {}

    def test_secret_is_mandatory(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("CF_INGEST_SINK_SECRET", raising=False)
        with pytest.raises(RuntimeError, match="CF_INGEST_SINK_SECRET"):
            SinkSettings.from_env()


class TestIngest:
    def test_records_land_with_governance_applied(self) -> None:
        memory = InMemoryEnterpriseMemory()
        body = _envelope([_object("reports/q3.txt", "Revenue grew 12% in Q3.")])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.status_code == 200
        payload = resp.json()
        assert payload["status"] == "ingested"
        assert payload["documents_seen"] == 1
        assert payload["chunks_upserted"] >= 1

        # Suffixed corpus keeps this path's documents off the lane's key space.
        key = (TENANT, "objects-webhook", "reports/q3.txt")
        assert key in memory._store
        chunk = memory._store[key][0]
        # The governance the naive shim would have dropped:
        assert "Revenue grew 12%" in chunk.text
        assert chunk.citation.url == "reports/q3.txt"
        assert chunk.citation.source_connector == "aws-s3"
        assert chunk.data_class is DataClass.INTERNAL
        assert chunk.acl.public is True

    def test_a_declared_class_survives_a_body_with_nothing_left_to_find(self) -> None:
        """The end of the P5 chain: a pipeline's verdict reaches the chunk.

        The body here is clean — as it would be after a pipeline's ``dlp`` step
        redacted it — so this lane's own scan finds nothing. Before the
        declared signal existed the chunk would be stored ``internal``, and the
        act of redacting the document would have downgraded its label.
        """
        memory = InMemoryEnterpriseMemory()
        body = _envelope(
            [_object("cases/1.txt", "caller [EMAIL] reported an outage")],
            data_classes=["pii"],
        )
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.status_code == 200, resp.text
        chunk = memory._store[(TENANT, "objects-webhook", "cases/1.txt")][0]
        assert chunk.data_class is DataClass.PII
        assert "declared" in chunk.sensitivity_sources

    def test_local_scan_can_still_raise_a_declared_class(self) -> None:
        """Merged as a signal, so the stricter of the two wins."""
        memory = InMemoryEnterpriseMemory()
        body = _envelope(
            [_object("cases/2.txt", "patient MRN 4471902 was admitted")],
            data_classes=["internal"],
        )
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.status_code == 200, resp.text
        # PHI is REFUSE under the strict profile, so the document lands with no
        # chunks — which is itself the proof the stricter class won.
        assert memory._store[(TENANT, "objects-webhook", "cases/2.txt")] == []

    def test_binary_record_is_skipped_not_stored(self) -> None:
        """Proves the parseability gate runs — a raw forward would store it."""
        memory = InMemoryEnterpriseMemory()
        _BUCKET["logo.png"] = (b"\x89PNG\r\n\x1a\n", "image/png")
        body = _envelope([_object("logo.png", "", content_type="image/png")])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.status_code == 200
        assert resp.json()["documents_skipped"] == 1
        assert memory._store == {}

    def test_redelivery_replaces_rather_than_duplicates(self) -> None:
        """A corrected object must not leave the old chunks behind."""
        memory = InMemoryEnterpriseMemory()
        client = _client(memory)
        first = _envelope([_object("a.txt", "old content")])
        client.post("/hooks/cf", content=first, headers=_headers(first, event_id="e1"))
        second = _envelope([_object("a.txt", "new content")])
        client.post("/hooks/cf", content=second, headers=_headers(second, event_id="e2"))

        chunks = memory._store[(TENANT, "objects-webhook", "a.txt")]
        assert len(chunks) == 1
        assert "new content" in chunks[0].text

    def test_empty_corpus_suffix_writes_the_lane_corpus(self) -> None:
        memory = InMemoryEnterpriseMemory()
        body = _envelope([_object("a.txt", "hello there")])
        _client(memory, corpus_suffix="").post("/hooks/cf", content=body, headers=_headers(body))
        assert (TENANT, "objects", "a.txt") in memory._store


class TestBodyFetch:
    """The delivery names the objects; the receiver reads them from the source.

    This is what decouples ingestion from the event plane's message limits, so
    these tests are the ones that matter for "size must not stop us".
    """

    def test_metadata_only_delivery_is_ingested(self) -> None:
        memory = InMemoryEnterpriseMemory()
        _BUCKET["reports/q3.txt"] = (b"Revenue grew 12% in Q3.", "text/plain")
        body = _envelope([_listed("reports/q3.txt")])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        payload = resp.json()
        assert payload["status"] == "ingested"
        assert payload["bodies_fetched"] == 1
        assert payload["bodies_unavailable"] == []
        chunk = memory._store[(TENANT, "objects-webhook", "reports/q3.txt")][0]
        assert "Revenue grew 12%" in chunk.text
        # Governance still applies to a fetched body, not just a delivered one.
        assert chunk.data_class is DataClass.INTERNAL
        assert chunk.citation.url == "reports/q3.txt"

    def test_object_far_larger_than_the_event_limit_is_ingested(self) -> None:
        """5 MiB — above the 4 MiB the :execute buffer would ever carry."""
        memory = InMemoryEnterpriseMemory()
        filler = ("Quarterly revenue detail. " * 40).encode()
        content = filler * (5 * 1024 * 1024 // len(filler) + 1)
        assert len(content) > 4 * 1024 * 1024
        _BUCKET["big.txt"] = (content, "text/plain")

        body = _envelope([_listed("big.txt")])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.json()["bodies_fetched"] == 1
        assert len(memory._store[(TENANT, "objects-webhook", "big.txt")]) > 1

    def test_truncated_delivered_body_is_refetched_whole(self) -> None:
        """A prefix is worse than nothing: it must be replaced, not parsed."""
        memory = InMemoryEnterpriseMemory()
        _BUCKET["a.txt"] = (b"the whole document, every word of it", "text/plain")
        clipped = _object("a.txt", "the whole")
        clipped["truncated"] = True

        body = _envelope([clipped])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.json()["bodies_fetched"] == 1
        text = memory._store[(TENANT, "objects-webhook", "a.txt")][0].text
        assert "every word of it" in text

    def test_delivered_body_is_not_refetched(self) -> None:
        """An inline body is authoritative — the empty bucket proves no fetch."""
        memory = InMemoryEnterpriseMemory()
        body = _envelope([_object("a.txt", "already here, no fetch needed")])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.json()["bodies_fetched"] == 0
        assert (TENANT, "objects-webhook", "a.txt") in memory._store

    def test_oversized_object_is_reported_not_truncated(self) -> None:
        """One object over the cap must not silently store a clipped document…"""
        memory = InMemoryEnterpriseMemory()
        _BUCKET["huge.txt"] = (b"x" * 4096, "text/plain")
        _BUCKET["small.txt"] = (b"a modest document", "text/plain")

        body = _envelope([_listed("huge.txt"), _listed("small.txt")])
        resp = _client(memory, hydrator=_hydrator(max_bytes=1024)).post(
            "/hooks/cf", content=body, headers=_headers(body)
        )

        payload = resp.json()
        assert [entry["doc_id"] for entry in payload["bodies_unavailable"]] == ["huge.txt"]
        assert "CF_INGEST_BODY_MAX_BYTES" in payload["bodies_unavailable"][0]["reason"]
        assert (TENANT, "objects-webhook", "huge.txt") not in memory._store
        # …nor stop its neighbours from being ingested.
        assert (TENANT, "objects-webhook", "small.txt") in memory._store

    def test_octet_stream_falls_back_to_the_key_extension(self) -> None:
        """Object stores serve unlabelled uploads as octet-stream."""
        memory = InMemoryEnterpriseMemory()
        _BUCKET["notes.txt"] = (b"plain words", "application/octet-stream")
        body = _envelope([_listed("notes.txt")])
        _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        chunk = memory._store[(TENANT, "objects-webhook", "notes.txt")][0]
        assert "plain words" in chunk.text

    def test_missing_object_is_skipped_not_retried_forever(self) -> None:
        """Deleted between the event and the fetch: retrying cannot help."""
        memory = InMemoryEnterpriseMemory()
        _FETCH_ERROR.append(TerminalError("NoSuchKey"))
        body = _envelope([_listed("gone.txt")])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.status_code == 200
        assert resp.json()["bodies_unavailable"][0]["doc_id"] == "gone.txt"

    def test_upstream_throttling_is_a_503_so_the_sender_retries(self) -> None:
        memory = InMemoryEnterpriseMemory()
        _FETCH_ERROR.append(RetryableError("SlowDown"))
        body = _envelope([_listed("a.txt")])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.status_code == 503

    def test_small_documents_share_one_upsert(self) -> None:
        """One upsert is one cognify, so batching is a cost control.

        A page per document would multiply graph building by the number of
        documents in a delivery.
        """
        memory = _CountingMemory()
        for name in ("a.txt", "b.txt", "c.txt"):
            _BUCKET[name] = (b"a modest document", "text/plain")

        body = _envelope([_listed("a.txt"), _listed("b.txt"), _listed("c.txt")])
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))

        assert resp.json()["bodies_fetched"] == 3
        assert memory.upserts == 1

    def test_a_large_document_gets_its_own_upsert(self) -> None:
        """…while a big one is released before the next body is fetched."""
        memory = _CountingMemory()
        _BUCKET["big.txt"] = (b"x" * 4096, "text/plain")
        _BUCKET["small.txt"] = (b"a modest document", "text/plain")

        body = _envelope([_listed("big.txt"), _listed("small.txt")])
        _client(memory, page_bytes=2048).post("/hooks/cf", content=body, headers=_headers(body))

        assert memory.upserts == 2

    def test_disabled_fetching_ignores_a_metadata_only_delivery(self) -> None:
        memory = InMemoryEnterpriseMemory()
        body = _envelope([_listed("a.txt")])
        resp = _client(memory, hydrate=False).post(
            "/hooks/cf", content=body, headers=_headers(body)
        )

        assert resp.status_code == 200
        assert resp.json()["status"] == "ignored"
        assert "CF_INGEST_SINK_HYDRATE" in resp.json()["reason"]
        assert memory._store == {}


class TestDeliverySemantics:
    """Status codes decide whether the sender retries, so they are contract."""

    def test_duplicate_event_id_is_not_reprocessed(self) -> None:
        memory = InMemoryEnterpriseMemory()
        client = _client(memory)
        body = _envelope([_object("a.txt", "hello there")])
        headers = _headers(body, event_id="same")
        assert (
            client.post("/hooks/cf", content=body, headers=headers).json()["status"] == "ingested"
        )

        # Re-sign with a fresh timestamp but the same event id.
        again = client.post("/hooks/cf", content=body, headers=_headers(body, event_id="same"))
        assert again.json()["status"] == "duplicate"

    @pytest.mark.parametrize(
        ("kwargs", "reason"),
        [
            ({"status": "terminal_error"}, "failed run"),
            ({"status": "retryable_error"}, "retrying run"),
            ({"capability": "list_objects"}, "capability with no corpus"),
            ({"connector": "not-installed"}, "unknown connector"),
        ],
    )
    def test_nothing_to_ingest_is_a_200(self, kwargs: dict[str, Any], reason: str) -> None:
        """Not an error: retrying would never change the outcome."""
        memory = InMemoryEnterpriseMemory()
        body = _envelope([_object("a.txt", "hello")], **kwargs)
        resp = _client(memory).post("/hooks/cf", content=body, headers=_headers(body))
        assert resp.status_code == 200, reason
        assert resp.json()["status"] == "ignored"
        assert memory._store == {}

    def test_no_records_is_a_200(self) -> None:
        body = _envelope([])
        resp = _client(InMemoryEnterpriseMemory()).post(
            "/hooks/cf", content=body, headers=_headers(body)
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "ignored"

    def test_memory_failure_is_a_503_so_the_sender_retries(self) -> None:
        class BrokenMemory(InMemoryEnterpriseMemory):
            async def upsert_batch(self, documents: Any) -> None:
                raise RuntimeError("cognee is down")

        body = _envelope([_object("a.txt", "hello there")])
        resp = _client(BrokenMemory()).post("/hooks/cf", content=body, headers=_headers(body))
        assert resp.status_code == 503

    def test_not_an_envelope_is_a_400(self) -> None:
        body = b'{"hello":"world"}'
        resp = _client(InMemoryEnterpriseMemory()).post(
            "/hooks/cf", content=body, headers=_headers(body)
        )
        assert resp.status_code == 400


class TestMapping:
    def test_s3_fields_map_through_the_lane_mapping(self) -> None:
        envelope = EventEnvelope.model_validate_json(
            _envelope([_object("dir/report.txt", "body text")])
        )
        records = records_from_envelope(envelope, spec=S3_SPEC, connector_version="0.1.0")
        assert len(records) == 1
        rec = records[0]
        assert rec.doc_id == "dir/report.txt"
        assert rec.cursor_value == "2026-07-01T00:00:00Z"
        assert rec.body == "body text"
        assert rec.body_mime == "text/plain"
        assert rec.citation_fields["url"] == "dir/report.txt"
        assert rec.tenant == TENANT
        assert rec.corpus == "objects"

    def test_declared_data_classes_are_read_index_aligned(self) -> None:
        """A pipeline's ``classify`` verdict travels with the records (P5)."""
        envelope = EventEnvelope.model_validate_json(
            _envelope(
                [_object("a.txt", "one"), _object("b.txt", "two")],
                data_classes=["pii", None],
            )
        )
        records = records_from_envelope(
            envelope, spec=S3_SPEC, connector_version="0.1.0"
        )
        assert [r.declared_data_class for r in records] == [DataClass.PII, None]

    def test_a_malformed_declared_class_degrades_to_local_classification(self) -> None:
        """This is a remote payload, so a bad value must not fail the batch.

        A lost signal costs one document a possibly-weaker label; an exception
        costs every document in the delivery.
        """
        envelope = EventEnvelope.model_validate_json(
            _envelope(
                [_object("a.txt", "one"), _object("b.txt", "two")],
                # Unknown value, then a short list, then a non-string.
                data_classes=["ultra-secret"],
            )
        )
        records = records_from_envelope(
            envelope, spec=S3_SPEC, connector_version="0.1.0"
        )
        assert [r.declared_data_class for r in records] == [None, None]

        envelope = EventEnvelope.model_validate_json(
            _envelope([_object("a.txt", "one")], data_classes=[{"not": "a string"}])
        )
        records = records_from_envelope(
            envelope, spec=S3_SPEC, connector_version="0.1.0"
        )
        assert records[0].declared_data_class is None

    def test_no_declared_classes_leaves_records_unlabelled(self) -> None:
        envelope = EventEnvelope.model_validate_json(
            _envelope([_object("a.txt", "one")])
        )
        records = records_from_envelope(
            envelope, spec=S3_SPEC, connector_version="0.1.0"
        )
        assert records[0].declared_data_class is None

    def test_non_dict_records_are_dropped(self) -> None:
        envelope = EventEnvelope(
            tenant_id=TENANT,
            connection_id="c1",
            connector="aws-s3",
            capability="sync_objects",
            payload={"status": "ok", "records": ["not-a-dict", _object("a.txt", "hi")]},
        )
        records = records_from_envelope(envelope, spec=S3_SPEC, connector_version="0.1.0")
        assert [r.doc_id for r in records] == ["a.txt"]
