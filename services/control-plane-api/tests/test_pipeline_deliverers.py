"""Pipeline plane P2 — the memory-sink transport.

The engine (``test_pipeline_sinks.py``) proves resolution and fan-out with
fake deliverers. This file pins the one real transport P2 ships: a signed
``EventEnvelope`` POSTed to ``ingestion-webhook-sink``, which is what makes
a pipeline's memory write run the *same* governed pipeline as the ingestion
lane.

What matters here is the contract with that receiver, because a mismatch
fails at run time in a way unit tests of either side alone would miss:

* the signature is over the **exact bytes sent** (the receiver verifies
  before parsing, so a re-serialised variant would not match);
* the envelope carries the fields the receiver keys on (``connector`` +
  ``capability`` resolve the ``IngestionSpec``, ``connection_id`` hydrates
  bodies);
* the pipeline's ``corpus`` reaches it as the per-pipeline override;
* the receiver's non-error "nothing ingested" reply (``200 ignored``) is
  not silently reported as a success.
"""

from __future__ import annotations

import hmac
import json
from hashlib import sha256
from typing import Any

import pytest
from control_plane_api.pipeline_deliverers import (
    DEFAULT_SINK_PATH,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    SignedEnvelopeDeliverer,
    build_resolver,
)
from control_plane_api.pipeline_sinks import SinkContext, fan_out
from control_plane_api.records import (
    ConnectorInstanceRecord,
    PipelineRecord,
    RunRecord,
)

SECRET = b"cf-local-webhook-sink-secret-0000000000"
RECORDS = [{"key": "ingest/a.txt"}, {"key": "ingest/b.txt"}]


class FakeResponse:
    def __init__(self, status_code: int, payload: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text or json.dumps(payload or {})

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class FakeClient:
    """Captures the request the deliverer would have sent."""

    def __init__(self, response: FakeResponse) -> None:
        self._response = response
        self.url: str | None = None
        self.content: bytes | None = None
        self.headers: dict[str, str] = {}

    async def post(self, url: str, *, content: bytes, headers: dict, timeout: float):
        self.url = url
        self.content = content
        self.headers = headers
        return self._response


def _ctx(*, data_classes: list[str | None] | None = None, **config: Any) -> SinkContext:
    return SinkContext(
        config=config,
        records=RECORDS,
        data_classes=data_classes or [None] * len(RECORDS),
        pipeline=PipelineRecord(
            tenant_id="acme-eu",
            name="s3-to-cognee",
            source={"connection_id": "i1", "capability": "sync_objects"},
            sinks=[{"sink_type": "cognee", "config": config}],
        ),
        source_run=RunRecord(
            id="run-1",
            tenant_id="acme-eu",
            instance_id="i1",
            capability="sync_objects",
            status="succeeded",
            records=RECORDS,
        ),
        instance=ConnectorInstanceRecord(
            id="i1",
            tenant_id="acme-eu",
            name="acme-s3-accenture",
            package_name="aws-s3",
            package_version="1.0.0",
        ),
    )


@pytest.mark.asyncio
async def test_delivery_is_signed_over_the_exact_bytes_sent() -> None:
    client = FakeClient(FakeResponse(200, {"status": "ingested", "chunks_upserted": 7}))
    deliverer = SignedEnvelopeDeliverer(
        url=f"http://sink:8093{DEFAULT_SINK_PATH}", secret=SECRET, client=client
    )

    count = await deliverer.deliver(_ctx(corpus="acme-eu/s3"))

    assert count == 7
    body = client.content
    assert body is not None
    ts = client.headers[TIMESTAMP_HEADER]
    expected = hmac.new(SECRET, f"{ts}.".encode() + body, sha256).hexdigest()
    # Verified the way the receiver does it: over the bytes on the wire.
    assert client.headers[SIGNATURE_HEADER] == f"v1={expected}"


@pytest.mark.asyncio
async def test_envelope_carries_what_the_receiver_keys_on() -> None:
    client = FakeClient(FakeResponse(200, {"status": "ingested", "chunks_upserted": 3}))
    deliverer = SignedEnvelopeDeliverer(
        url="http://sink:8093/hooks/cf", secret=SECRET, client=client
    )

    await deliverer.deliver(_ctx(corpus="acme-eu/s3"))

    envelope = json.loads(client.content or b"{}")
    assert envelope["type"] == "cf.event.v1"
    assert envelope["tenant_id"] == "acme-eu"
    # The spec is resolved from (connector, capability) — package name, not
    # the connection name.
    assert envelope["connector"] == "aws-s3"
    assert envelope["capability"] == "sync_objects"
    # Bodies are hydrated through the connection.
    assert envelope["connection_id"] == "acme-s3-accenture"
    # Only a succeeded run is fanned out, and the receiver skips any other.
    assert envelope["payload"]["status"] == "ok"
    assert envelope["payload"]["records"] == RECORDS
    # The per-pipeline corpus override (P2).
    assert envelope["payload"]["corpus"] == "acme-eu/s3"


@pytest.mark.asyncio
async def test_no_corpus_configured_sends_no_override() -> None:
    """The receiver then falls back to the connector's declared corpus."""

    client = FakeClient(FakeResponse(200, {"status": "ingested"}))
    deliverer = SignedEnvelopeDeliverer(
        url="http://sink:8093/hooks/cf", secret=SECRET, client=client
    )

    await deliverer.deliver(_ctx())

    envelope = json.loads(client.content or b"{}")
    assert "corpus" not in envelope["payload"]


@pytest.mark.asyncio
async def test_envelope_carries_the_pipelines_classification(  # P5
) -> None:
    """The receiver re-runs the governed transform over possibly-redacted text.

    Without the verdict travelling with the records, its own scan would find
    nothing and label a PII document ``internal`` — the second lane quietly
    overruling the first.
    """

    client = FakeClient(FakeResponse(200, {"status": "ingested", "chunks_upserted": 2}))
    deliverer = SignedEnvelopeDeliverer(
        url="http://sink:8093/hooks/cf", secret=SECRET, client=client
    )

    await deliverer.deliver(_ctx(corpus="acme-eu/s3", data_classes=["pii", "internal"]))

    payload = json.loads(client.content or b"{}")["payload"]
    assert payload["data_classes"] == ["pii", "internal"]
    # Index-aligned with the records the same envelope carries.
    assert len(payload["data_classes"]) == len(payload["records"])


@pytest.mark.asyncio
async def test_no_classify_step_sends_no_data_classes() -> None:
    """So the receiver classifies locally, exactly as it did before P5."""

    client = FakeClient(FakeResponse(200, {"status": "ingested"}))
    deliverer = SignedEnvelopeDeliverer(
        url="http://sink:8093/hooks/cf", secret=SECRET, client=client
    )

    await deliverer.deliver(_ctx(corpus="c"))

    assert "data_classes" not in json.loads(client.content or b"{}")["payload"]


@pytest.mark.asyncio
async def test_non_2xx_raises_so_the_engine_records_a_failure() -> None:
    client = FakeClient(FakeResponse(503, None, text="ingest failed: cognee down"))
    deliverer = SignedEnvelopeDeliverer(
        url="http://sink:8093/hooks/cf", secret=SECRET, client=client
    )

    with pytest.raises(RuntimeError, match="503"):
        await deliverer.deliver(_ctx(corpus="c"))


@pytest.mark.asyncio
async def test_receiver_ignoring_a_delivery_is_not_reported_as_success() -> None:
    """``200 ignored`` means nothing landed — usually a misconfigured sink."""

    client = FakeClient(
        FakeResponse(200, {"status": "ignored", "reason": "no ingestion corpus"})
    )
    deliverer = SignedEnvelopeDeliverer(
        url="http://sink:8093/hooks/cf", secret=SECRET, client=client
    )

    with pytest.raises(RuntimeError, match="no ingestion corpus"):
        await deliverer.deliver(_ctx(corpus="c"))


@pytest.mark.asyncio
async def test_accepted_202_is_a_success() -> None:
    """The receiver owns a delivery too big to finish inside the request."""

    client = FakeClient(
        FakeResponse(202, {"status": "accepted", "documents_expected": 2})
    )
    deliverer = SignedEnvelopeDeliverer(
        url="http://sink:8093/hooks/cf", secret=SECRET, client=client
    )

    assert await deliverer.deliver(_ctx(corpus="c")) == 2


# ---------------------------------------------------------------------------
# Resolver wiring
# ---------------------------------------------------------------------------


def test_resolver_is_none_without_a_configured_receiver() -> None:
    assert build_resolver(
        memory_sink_url=None, memory_sink_secret=None, client=None
    ) is None
    assert build_resolver(
        memory_sink_url="http://sink:8093", memory_sink_secret=None, client=None
    ) is None


def test_resolver_appends_the_receiver_path_once() -> None:
    resolver = build_resolver(
        memory_sink_url="http://sink:8093/",
        memory_sink_secret="s",
        client=None,
    )
    assert resolver is not None
    deliverer = resolver.resolve("cognee")
    assert deliverer is not None
    assert deliverer._url == f"http://sink:8093{DEFAULT_SINK_PATH}"

    already = build_resolver(
        memory_sink_url=f"http://sink:8093{DEFAULT_SINK_PATH}",
        memory_sink_secret="s",
        client=None,
    )
    assert already is not None
    assert already.resolve("cognee")._url == f"http://sink:8093{DEFAULT_SINK_PATH}"


def test_all_memory_sinks_resolve_but_unwired_types_do_not() -> None:
    resolver = build_resolver(
        memory_sink_url="http://sink:8093", memory_sink_secret="s", client=None
    )
    assert resolver is not None
    for wired in ("cognee", "inmemory", "webhook-memory"):
        assert resolver.resolve(wired) is not None
    # Registry types whose transport is deliberately out of P2 scope.
    for unwired in ("outbound-webhook", "event-topic", "pgvector"):
        assert resolver.resolve(unwired) is None


@pytest.mark.asyncio
async def test_fan_out_through_the_real_resolver_delivers_to_the_receiver() -> None:
    """End-to-end within the process: engine + transport together."""

    client = FakeClient(FakeResponse(200, {"status": "ingested", "chunks_upserted": 5}))
    resolver = build_resolver(
        memory_sink_url="http://sink:8093", memory_sink_secret=SECRET.decode(),
        client=client,
    )
    assert resolver is not None
    ctx = _ctx(corpus="acme-eu/s3")

    outcomes, _ = await fan_out(
        pipeline=ctx.pipeline,
        source_run=ctx.source_run,
        resolver=resolver,
        instance=ctx.instance,
    )

    assert [(o.sink_type, o.status, o.count) for o in outcomes] == [
        ("cognee", "ok", 5)
    ]
    assert client.url == f"http://sink:8093{DEFAULT_SINK_PATH}"
