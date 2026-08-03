"""Concrete sink transports for the pipeline fan-out — Pipeline plane, P2.

:mod:`control_plane_api.pipeline_sinks` owns *which* sink a step refers to
and how outcomes roll up; this module owns *how* each one is actually
written to. Keeping them apart is what lets the engine be tested without a
broker or a memory backend.

Every transport here **composes an existing service** rather than
re-implementing it (``docs/connectors/pipelines.md`` §4).

The governed memory path
------------------------
The chunk · DLP · classify · cite · ACL · upsert pipeline lives in the
``ingestion`` service, not here — and it must stay there. Re-implementing
even part of it in the control plane would mean a pipeline's memory write
was governed differently from the ingestion lane's, which is exactly the
guarantee ``sink.md`` makes it must not be.

So a memory sink delivers by handing records to
``ingestion-webhook-sink`` as a signed :class:`~cf_core.events.EventEnvelope`
— the same receiver, wire shape, and HMAC scheme the northbound webhook
plane already uses (``services/ingestion/src/ingestion/webhook_sink.py``).
The receiver then runs the *identical* governed pipeline the Temporal lane
runs, including fetching document bodies the envelope did not carry.

What P2 changes about it
------------------------
That lane already worked, but only as a **process-global** arrangement: a
hand-made webhook subscription pointed at the receiver, and the corpus came
from the connector's ``IngestionSpec`` plus a global
``CF_INGEST_SINK_CORPUS_SUFFIX``. A pipeline's own ``config.corpus`` was
ignored, so two pipelines over one connector could not write to different
corpora.

P2 sends the pipeline's corpus in the envelope payload, and the receiver
honours it as an override. That is what "retire the process-global memory
backend for flows" means in practice: the *pipeline* decides where its
records land.
"""

from __future__ import annotations

import hmac
import logging
import time
from hashlib import sha256
from typing import Any

from control_plane_api.pipeline_sinks import SinkContext

logger = logging.getLogger(__name__)

#: Header names the ingestion receiver verifies. Must match
#: ``ingestion.webhook_sink`` (and ``northbound_webhooks.signing``, which is
#: the scheme's reference implementation).
SIGNATURE_HEADER = "X-CF-Signature"
TIMESTAMP_HEADER = "X-CF-Timestamp"
EVENT_ID_HEADER = "X-CF-Event-Id"
SIGNATURE_VERSION = "v1"

#: First non-success HTTP status. The receiver answers 2xx for every outcome
#: it understood (including ``ignored``), so anything at or above this is a
#: transport-level failure for the sink rather than a delivery verdict.
_HTTP_REDIRECT = 300

#: Default path the ingestion webhook sink listens on.
DEFAULT_SINK_PATH = "/hooks/cf"


def sign(secret: bytes, body: bytes, timestamp: int) -> str:
    """``v1=HMAC-SHA256(secret, f"{ts}." + body)``, hex.

    The timestamp is inside the MAC so a captured body cannot be replayed
    once the receiver's skew window closes. A local implementation on
    purpose: the receiver documents the scheme as its contract, and reaching
    into another service's signing module would couple two services that are
    otherwise independent.
    """

    mac = hmac.new(secret, f"{timestamp}.".encode() + body, sha256).hexdigest()
    return f"{SIGNATURE_VERSION}={mac}"


def build_envelope(ctx: SinkContext, *, corpus: str | None = None) -> dict[str, Any]:
    """Build the ``EventEnvelope`` body for one delivery.

    Constructed as a plain dict rather than importing ``cf_core.events`` so
    the control plane keeps its dependency surface unchanged; the receiver
    validates it, and the JSON contract is small and stable (the same
    reasoning ``run_results_consumer`` applies to ``RunResult``).

    ``payload.status`` is ``ok`` because a fan-out only happens for a
    succeeded run — the receiver skips any other status. ``payload.corpus``
    is the per-pipeline override.

    ``payload.data_classes`` (P5) is index-aligned with ``payload.records``
    and carries the pipeline's ``classify`` verdicts. It exists because the
    receiver re-runs the full governed transform, and by then the pipeline's
    ``dlp`` step has already redacted the regex evidence — so the receiver's
    own scan would find nothing and label a PII document ``internal``.
    Sending the verdict lets the receiver merge it as one more signal
    (strictest wins), which makes the two lanes agree instead of the second
    one quietly overruling the first.
    """

    payload: dict[str, Any] = {"status": "ok", "records": ctx.records}
    if corpus:
        payload["corpus"] = corpus
    if any(ctx.data_classes):
        payload["data_classes"] = list(ctx.data_classes)
    return {
        "type": "cf.event.v1",
        "id": ctx.source_run.id,
        "tenant_id": ctx.tenant_id,
        # The receiver hydrates missing bodies through the *connection*, so
        # this must be the connection's name, matching how the northbound
        # plane addresses it.
        "connection_id": ctx.instance.name if ctx.instance else "",
        "connector": ctx.connector,
        "capability": ctx.source_run.capability,
        "payload": payload,
        "trace_id": ctx.source_run.id,
        "idempotency_key": ctx.source_run.id,
    }


class SignedEnvelopeDeliverer:
    """POSTs a signed ``EventEnvelope`` to an HTTP receiver.

    Shared by the memory sinks (which target ``ingestion-webhook-sink``) and
    any other receiver that speaks the platform's webhook contract.

    A non-2xx **raises**, which the engine turns into a ``failed`` outcome
    recorded in the pipeline run's DLQ. ``202`` is a success: the receiver
    accepted a delivery too large to finish inside the request and owns it
    from there (see the receiver's "why a delivery may outlive its own HTTP
    request").
    """

    def __init__(
        self,
        *,
        url: str,
        secret: bytes,
        client: Any,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._url = url
        self._secret = secret
        self._client = client
        self._timeout = timeout_seconds

    async def deliver(self, ctx: SinkContext) -> int:
        corpus = ctx.config.get("corpus")
        envelope = build_envelope(ctx, corpus=corpus)
        # Sign the exact bytes on the wire — never re-serialise a normalised
        # variant, or the MAC will not match what the receiver verifies.
        import json  # noqa: PLC0415 - stdlib, kept local to the send path

        body = json.dumps(envelope, separators=(",", ":")).encode()
        ts = int(time.time())
        resp = await self._client.post(
            self._url,
            content=body,
            headers={
                "Content-Type": "application/json",
                SIGNATURE_HEADER: sign(self._secret, body, ts),
                TIMESTAMP_HEADER: str(ts),
                EVENT_ID_HEADER: str(envelope["id"]),
            },
            timeout=self._timeout,
        )
        if resp.status_code >= _HTTP_REDIRECT:
            raise RuntimeError(
                f"sink receiver returned {resp.status_code}: {resp.text[:300]}"
            )
        body_json = _safe_json(resp)
        status = str(body_json.get("status", ""))
        if status == "ignored":
            # Well-formed but nothing was ingested (no ingestion corpus for
            # this capability, no usable records). Surfacing the reason as a
            # failure would be wrong — retrying cannot change it — but
            # silently reporting "ok" would hide a misconfigured pipeline.
            raise RuntimeError(f"receiver ignored the delivery: {body_json.get('reason')}")
        return int(body_json.get("chunks_upserted") or len(ctx.records))


def _safe_json(resp: Any) -> dict[str, Any]:
    try:
        data = resp.json()
    except Exception:  # pragma: no cover - non-JSON 2xx
        return {}
    return data if isinstance(data, dict) else {}


def build_resolver(
    *,
    memory_sink_url: str | None,
    memory_sink_secret: str | None,
    client: Any,
    write_deliverer: Any = None,
) -> Any:
    """Wire the sink types whose runtime exists into a resolver.

    Returns ``None`` only when *nothing* can be delivered, so the caller can
    leave fan-out disabled rather than resolving every sink to a skip. The two
    families are independent: a deployment may have the ``connection.write``
    lane (P4) without a memory receiver, or the reverse.

    Two registry types are still deliberately unwired:

    * ``outbound-webhook`` — ``northbound-webhooks`` exposes only
      subscription CRUD (no publish endpoint) and owns the per-subscription
      secret, so driving it means managing a subscription per pipeline sink,
      not a POST.
    * ``event-topic`` — needs a Kafka producer in the control plane; the API
      currently only *consumes*.

    Both stay in the registry and resolve to a ``skipped`` outcome with a
    reason, which is the honest report until their transport lands.
    """

    from control_plane_api.pipeline_sinks import SinkResolver  # noqa: PLC0415
    from control_plane_api.routers.sinks import CONNECTION_WRITE_SINK  # noqa: PLC0415

    resolver = SinkResolver()

    if memory_sink_url and memory_sink_secret:
        url = memory_sink_url.rstrip("/")
        if not url.endswith(DEFAULT_SINK_PATH):
            url = f"{url}{DEFAULT_SINK_PATH}"
        deliverer = SignedEnvelopeDeliverer(
            url=url, secret=memory_sink_secret.encode(), client=client
        )
        # All three governed memory sinks share one receiver; which backend it
        # writes to is the receiver's deployment concern, while *where* (the
        # corpus) now comes from the pipeline.
        for sink_type in ("cognee", "inmemory", "webhook-memory"):
            resolver.register(sink_type, deliverer)
        logger.info("pipeline sink fan-out enabled: memory sinks -> %s", url)
    else:
        logger.info(
            "pipeline memory sinks disabled: no receiver configured "
            "(set CF_CONTROL_MEMORY_SINK_URL + CF_CONTROL_MEMORY_SINK_SECRET)"
        )

    if write_deliverer is not None:
        resolver.register(CONNECTION_WRITE_SINK, write_deliverer)
        logger.info("pipeline sink fan-out enabled: %s", CONNECTION_WRITE_SINK)

    if not resolver.deliverers:
        logger.info("pipeline sink fan-out disabled: no sink runtime configured")
        return None
    return resolver


__all__ = [
    "DEFAULT_SINK_PATH",
    "EVENT_ID_HEADER",
    "SIGNATURE_HEADER",
    "SIGNATURE_VERSION",
    "TIMESTAMP_HEADER",
    "SignedEnvelopeDeliverer",
    "build_envelope",
    "build_resolver",
    "sign",
]
