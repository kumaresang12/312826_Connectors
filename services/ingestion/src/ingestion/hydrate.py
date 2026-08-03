"""On-demand body fetch — pull a document's bytes from the source of record.

Why this exists
---------------
The event plane is a *bounded* transport, by design. A connector run's records
reach a webhook subscriber through Kafka, and the ``:execute`` path refuses any
buffered result over ``CF_WORKER_MAX_RESULT_BYTES`` (4 MiB) precisely so a run
cannot produce a message the broker will reject. Carrying document bytes down
that path therefore makes object size decide whether a document can be
ingested at all — and the limit applies to the whole *batch*, not per document,
so one large object also blocks its neighbours.

This module inverts the flow. The event carries provenance and document ids;
the consumer fetches each body straight from the source by invoking the
connector's own :attr:`~cf_core.ingestion.IngestionSpec.fetch_capability`
**in process**. No broker, no HTTP envelope, one document held at a time. Size
stops being a property the event plane has to survive.

Reusing the connector rather than re-reading the store here is deliberate:
credential brokering (STS/Vault), region and endpoint handling, and the
AWS→SDK error taxonomy stay in the connector where they are already tested,
and this module stays connector-agnostic — anything that declares a
``fetch_capability`` works with no code here to change.

What still bounds a single document
-----------------------------------
``max_bytes``, because the fetch materialises one document in memory to hand
its bytes to the extractor (PDF and DOCX extraction both need the whole file).
It defaults to ``CF_INGEST_BODY_MAX_BYTES`` — the same knob the streaming lane
uses, so both paths agree on what "too big" means. An object over the cap is
:class:`BodyTooLarge` rather than silently truncated: a clipped PDF is corrupt,
and a clipped text document is a lie by omission.
"""

from __future__ import annotations

import base64
import binascii
import logging
import mimetypes
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cf_core import ConnectionConfig, SecretRef
from cf_core.ingestion import IngestionSpec
from cf_sdk import ConnectorPlugin, NullSpan, RunContext, SecretResolver

from ingestion.bootstrap import (
    ConnectionInfo,
    control_plane_url,
    discover_plugins,
    fetch_connections,
)
from ingestion.connector_source import DEFAULT_BODY_MAX_BYTES
from ingestion.mime import BINARY_MIME, is_parseable, normalize_body_mime, requires_bytes
from ingestion.record import IngestedRecord

log = logging.getLogger(__name__)

#: How long a resolved connection is trusted before being re-read from the
#: control plane. Connection config changes rarely; a short TTL keeps a
#: rotated secret ref or a re-pointed bucket from going unnoticed for long
#: without making a control-plane call per delivery.
DEFAULT_CONNECTION_TTL_SECONDS = 300

#: Ceiling for the RunContext deadline handed to the fetch. Generous because a
#: large object over a slow link is legitimate; the caller's own request
#: timeout is the real bound.
DEFAULT_FETCH_TIMEOUT_SECONDS = 900


def body_max_bytes_default() -> int:
    """Per-document byte cap, from ``CF_INGEST_BODY_MAX_BYTES``."""
    raw = os.getenv("CF_INGEST_BODY_MAX_BYTES")
    if not raw:
        return DEFAULT_BODY_MAX_BYTES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_BODY_MAX_BYTES
    return value if value > 0 else DEFAULT_BODY_MAX_BYTES


class BodyTooLarge(Exception):
    """A document exceeded the per-document fetch cap."""


class BodyUnavailable(Exception):
    """The body could not be fetched (no connection, no plugin, bad payload)."""


@dataclass(frozen=True, slots=True)
class FetchedBody:
    """One document's bytes as returned by a ``fetch_capability`` record."""

    data: bytes
    content_type: str = ""
    truncated: bool = False


def needs_body(record: IngestedRecord) -> bool:
    """True when ``record`` arrived without usable content.

    Two cases. A metadata-only delivery has no body at all — the producing run
    was not asked to hydrate one. A *truncated* body is worse than none: the
    producing run capped it, so the bytes present are a prefix of the document
    and must be replaced by a full read rather than parsed as-is.
    """
    if bool(record.raw.get("truncated")):
        return True
    if record.body_bytes:
        return False
    return not record.body.strip()


def resolve_body_mime(*, doc_id: str, content_type: str, spec: IngestionSpec) -> str:
    """Pick the parser MIME for a fetched body.

    ``content_type`` first, since the store is the authority. When that
    normalises to binary the document id gets a say: object stores serve
    anything uploaded without an explicit type as ``application/octet-stream``,
    and skipping a perfectly extractable PDF because of a lazy upload would be
    a poor outcome. Document ids in these corpora are keys or paths, so their
    extension is real evidence.
    """
    mime = normalize_body_mime(content_type, fallback=spec.body_mime)
    if mime != BINARY_MIME:
        return mime
    guessed, _ = mimetypes.guess_type(doc_id)
    if guessed:
        return normalize_body_mime(guessed, fallback=spec.body_mime)
    return mime


def apply_body(
    record: IngestedRecord, *, fetched: FetchedBody, spec: IngestionSpec
) -> IngestedRecord:
    """Return ``record`` carrying ``fetched``'s content, typed for the parser.

    Mirrors what the connector→ingestion adapter does for an inline body:
    extractable binaries travel as :attr:`IngestedRecord.body_bytes`, text is
    decoded (``errors="replace"`` so one stray byte cannot fail a document),
    and anything else is left empty with a binary MIME for the workflow to
    record-and-skip.
    """
    mime = resolve_body_mime(doc_id=record.doc_id, content_type=fetched.content_type, spec=spec)
    if requires_bytes(mime):
        update: dict[str, Any] = {"body": "", "body_bytes": fetched.data, "body_mime": mime}
    elif is_parseable(mime):
        update = {
            "body": fetched.data.decode("utf-8", errors="replace"),
            "body_bytes": None,
            "body_mime": mime,
        }
    else:
        update = {"body": "", "body_bytes": None, "body_mime": mime}
    return record.model_copy(update=update)


class ConnectionResolver:
    """Resolves an event's ``connection_id`` to a usable ``ConnectionConfig``.

    An event names the connection that produced it, but not its configuration —
    the bucket, region, and ``vault://`` secret refs live in the control plane.
    This reads them back through the same ``GET /v1/connectors`` the ingestion
    worker uses at boot, cached per connection so a burst of deliveries costs
    one call rather than one per document.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        ttl_seconds: int = DEFAULT_CONNECTION_TTL_SECONDS,
        fetch: Any | None = None,
        clock: Any | None = None,
    ) -> None:
        self._base_url = base_url or control_plane_url()
        self._ttl = max(0, ttl_seconds)
        self._fetch = fetch or fetch_connections
        self._clock = clock or time.monotonic
        self._cache: dict[tuple[str, str, str], tuple[float, ConnectionConfig]] = {}

    async def resolve(self, *, tenant: str, connector: str, connection_id: str) -> ConnectionConfig:
        key = (tenant, connector, connection_id)
        hit = self._cache.get(key)
        now = self._clock()
        if hit is not None and hit[0] > now:
            return hit[1]

        rows: list[ConnectionInfo] = await self._fetch(
            self._base_url, tenant=tenant, package=connector
        )
        chosen = _pick_connection(rows, connection_id=connection_id)
        if chosen is None:
            raise BodyUnavailable(
                f"no active {connector} connection for tenant {tenant!r} whose id or "
                f"name is {connection_id!r} — cannot fetch bodies"
            )
        config = ConnectionConfig(
            connector=chosen.connector,
            connector_version=chosen.connector_version,
            tenant=chosen.tenant,
            values=dict(chosen.config_values),
            secret_refs={k: SecretRef(uri=v) for k, v in chosen.secret_refs.items()},
        )
        self._cache[key] = (now + self._ttl, config)
        return config


def _pick_connection(rows: list[ConnectionInfo], *, connection_id: str) -> ConnectionInfo | None:
    """Find the connection an event names, by either of its identifiers.

    ``EventEnvelope.connection_id`` is whatever the producing ``RunResult``
    carried, and on the results-bridge path that is the connection's *name*
    (``s3-karthik``), while the control plane keys the same connection by UUID.
    Both are legitimate identifiers for one connection, so both match —
    accepting only one would make the receiver work from one trigger path and
    silently not from another.
    """
    for row in rows:
        if connection_id in (row.id, row.name):
            return row
    # The bridge stamps a placeholder when a run predates connection tracking.
    # One candidate is then unambiguous; several are not, and guessing could
    # read another tenant-visible bucket than the one that fired the event.
    if len(rows) == 1:
        log.info(
            "connection %r not found; using the tenant's only %s connection %s",
            connection_id,
            rows[0].connector,
            rows[0].id,
        )
        return rows[0]
    return None


class BodyHydrator:
    """Fetches document bodies through a connector's ``fetch_capability``."""

    def __init__(
        self,
        *,
        connections: ConnectionResolver | None = None,
        plugins: dict[str, type[ConnectorPlugin]] | None = None,
        secrets: SecretResolver | None = None,
        max_bytes: int | None = None,
        timeout_seconds: int = DEFAULT_FETCH_TIMEOUT_SECONDS,
    ) -> None:
        self._connections = connections or ConnectionResolver()
        self._plugins = plugins if plugins is not None else discover_plugins()
        self._secrets = secrets
        self._max_bytes = max_bytes if max_bytes and max_bytes > 0 else body_max_bytes_default()
        self._timeout_seconds = timeout_seconds

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def supports(self, spec: IngestionSpec, connector: str) -> bool:
        """True when ``connector`` can serve a single document's bytes."""
        return bool(spec.fetch_capability) and connector in self._plugins

    async def fetch(
        self,
        *,
        spec: IngestionSpec,
        tenant: str,
        connector: str,
        connection_id: str,
        doc_id: str,
    ) -> FetchedBody:
        """Fetch one document's bytes. Raises on anything that isn't content."""
        capability = spec.fetch_capability
        if not capability:
            raise BodyUnavailable(f"{connector} declares no fetch_capability")
        plugin_cls = self._plugins.get(connector)
        if plugin_cls is None:
            raise BodyUnavailable(f"connector {connector} is not installed here")

        config = await self._connections.resolve(
            tenant=tenant, connector=connector, connection_id=connection_id
        )
        plugin = plugin_cls()
        # The capability is addressed by the same field the spec uses as the
        # document id, which is what makes this connector-agnostic: S3 keys its
        # get_object on ``key`` and declares ``doc_id_field="key"``.
        plan = await plugin.plan(
            config,
            capability,
            {spec.doc_id_field: doc_id, "max_bytes": self._max_bytes},
        )
        context = self._context(tenant=tenant, connector=connector, doc_id=doc_id)

        async for raw in plugin.execute(context, config, plan):
            if not isinstance(raw, dict):
                continue
            return self._to_body(raw, spec=spec, doc_id=doc_id)
        raise BodyUnavailable(f"{capability} returned no record for {doc_id!r}")

    async def hydrate(
        self,
        record: IngestedRecord,
        *,
        spec: IngestionSpec,
        connection_id: str,
    ) -> IngestedRecord:
        """Return ``record`` with its body fetched from the source."""
        fetched = await self.fetch(
            spec=spec,
            tenant=record.tenant,
            connector=record.connector,
            connection_id=connection_id,
            doc_id=record.doc_id,
        )
        return apply_body(record, fetched=fetched, spec=spec)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _to_body(self, raw: dict[str, Any], *, spec: IngestionSpec, doc_id: str) -> FetchedBody:
        if bool(raw.get("truncated")):
            raise BodyTooLarge(
                f"{doc_id!r} exceeds the {self._max_bytes} byte per-document cap; "
                "raise CF_INGEST_BODY_MAX_BYTES to ingest it (a truncated "
                "document would be corrupt)"
            )
        encoded = raw.get(spec.fetch_body_field)
        if encoded is None:
            raise BodyUnavailable(
                f"{spec.fetch_capability} record for {doc_id!r} has no "
                f"{spec.fetch_body_field!r} field"
            )
        try:
            data = base64.b64decode(str(encoded), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise BodyUnavailable(f"{doc_id!r} body is not valid base64: {exc}") from exc
        content_type = ""
        if spec.mime_field:
            content_type = str(raw.get(spec.mime_field) or "")
        return FetchedBody(data=data, content_type=content_type, truncated=False)

    def _context(self, *, tenant: str, connector: str, doc_id: str) -> RunContext:
        deadline = datetime.now(UTC) + timedelta(seconds=self._timeout_seconds)
        run_id = f"hydrate-{connector}"
        return RunContext(
            run_id=run_id,
            tenant=tenant,
            trace_id=run_id,
            idempotency_key=f"hydrate:{tenant}:{connector}:{doc_id}",
            deadline=deadline,
            secrets=self._secrets,
            # No checkpoint: a single-document read has no cursor to advance,
            # and passing one would let a fetch mutate the paging lane's
            # watermark.
            checkpoint=None,
            span=NullSpan(),
        )


__all__ = [
    "DEFAULT_CONNECTION_TTL_SECONDS",
    "DEFAULT_FETCH_TIMEOUT_SECONDS",
    "BodyHydrator",
    "BodyTooLarge",
    "BodyUnavailable",
    "ConnectionResolver",
    "FetchedBody",
    "apply_body",
    "body_max_bytes_default",
    "needs_body",
    "resolve_body_mime",
]
