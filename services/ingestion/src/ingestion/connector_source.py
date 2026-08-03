"""Connector → ingestion `Source` adapter (Workstream C wiring).

Bridges the connector **9-method runtime contract** to the ingestion
:class:`~ingestion.source.Source` protocol so a connector's document-producing
capability feeds Enterprise Memory **through the streaming ingestion path**
(never the buffering ``:execute``). This is what turns A-P1's durable
orchestration from a skeleton into a real pipeline: register one of these per
``(connector, corpus)`` and the Temporal workflow drives it page-by-page with
per-page cursor heartbeats.

How it maps
-----------
A connector declares one :class:`~cf_core.ingestion.IngestionSpec` per corpus
in its ``ConnectorPackage.ingestion``. Given a spec + a resolved
``ConnectionConfig`` (values + ``vault://`` refs) + a :class:`SecretResolver`,
this adapter:

1. builds a :class:`RunContext` (secrets + checkpoint + far-future deadline),
2. calls ``plugin.plan(config, spec.capability, …)``,
3. iterates ``plugin.execute(...)`` — the connector owns its own pagination —
   and **batches** the flat record stream into :class:`~ingestion.source.Page`
   objects sized by ``page_size``,
4. maps each raw source record → :class:`~ingestion.record.IngestedRecord`
   using the spec's ``body_field`` / ``cursor_field`` / ``acl_field`` /
   ``citation`` field names,
5. sets each page's ``next_cursor`` to the max ``cursor_field`` value in the
   page — the monotonic checkpoint the workflow persists.

Delta filtering (v1)
--------------------
``since`` is applied **adapter-side**: records whose cursor value is ``<=
since`` are skipped. This is connector-agnostic and always correct, at the cost
of re-reading already-seen pages from the source. A connector that can push the
filter down (a server-side ``updated_at > since`` query) is a later
optimisation — the ``since`` is also forwarded in the plan ``input`` so such a
connector can honour it without an adapter change.
"""

from __future__ import annotations

import base64
import binascii
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cf_core import ConnectionConfig
from cf_core.ingestion import IngestionSpec
from cf_core.residency import DataClass
from cf_sdk import (
    CheckpointHandle,
    ConnectorPlugin,
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    NullSpan,
    RunContext,
    SecretResolver,
)

from ingestion.acl import AclScope
from ingestion.durable import IngestionRegistry, IngestRequest
from ingestion.mime import normalize_body_mime, requires_bytes
from ingestion.record import IngestedRecord
from ingestion.source import Page, Source

#: Default records per emitted Page. Bounds the in-flight batch so a single
#: page never grows unbounded regardless of the source's own page size.
DEFAULT_PAGE_SIZE = 200

#: Default run ceiling for the driving RunContext. A backfill can be long;
#: the real deadline discipline lives in the Temporal activity timeout, so
#: this is just a sane upper bound for connectors that honour the deadline.
DEFAULT_RUN_TIMEOUT_SECONDS = 12 * 3600

#: Per-object body byte cap the adapter asks a metadata-first connector to
#: hydrate (passed as the ``max_bytes`` plan hint). This must be large enough to
#: fetch a *whole* PDF/DOCX — a truncated binary is corrupt and fails text
#: extraction — so it is deliberately far above the connector's own 1 MiB
#: single-object default. 64 MiB comfortably fits large PDFs (e.g. a ~30 MiB
#: product user guide). Tunable via ``CF_INGEST_BODY_MAX_BYTES``.
DEFAULT_BODY_MAX_BYTES = 64 * 1024 * 1024


def _body_max_bytes_default() -> int:
    raw = os.getenv("CF_INGEST_BODY_MAX_BYTES")
    if not raw:
        return DEFAULT_BODY_MAX_BYTES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_BODY_MAX_BYTES
    return value if value > 0 else DEFAULT_BODY_MAX_BYTES


def _coerce_cursor(raw: dict[str, Any], field: str) -> str | None:
    value = raw.get(field)
    if value is None:
        return None
    return str(value)


def body_mime_for(raw: dict[str, Any], *, spec: IngestionSpec) -> str:
    """Resolve a record's parser MIME from the spec's field names.

    Static ``body_mime`` unless the spec names a ``mime_field`` and the
    record carries it — then the transport content-type is normalised to a
    parser MIME (or flagged :data:`~ingestion.mime.BINARY_MIME` for the
    workflow to skip). Falls back to the static ``body_mime`` when absent.
    """
    if not spec.mime_field:
        return spec.body_mime
    raw_ct = raw.get(spec.mime_field)
    if raw_ct is None:
        return spec.body_mime
    return normalize_body_mime(str(raw_ct), fallback=spec.body_mime)


def acl_for(raw: dict[str, Any], *, spec: IngestionSpec) -> AclScope:
    """Derive a record's readability scope from the spec's ``acl_field``."""
    # No per-document ACL field ⇒ inherit tenant scope only (public
    # inside the tenant). With a field, derive a single namespaced
    # principal from its value; richer per-source ACL normalisation
    # (SharePoint SIDs, ServiceNow role sys_ids) is a later refinement.
    acl_field = spec.acl_field
    if not acl_field:
        return AclScope(public=True)
    value = raw.get(acl_field)
    if value is None or str(value).strip() == "":
        return AclScope(public=True)
    return AclScope(principals=frozenset({f"{acl_field}:{value}"}))


def record_from_raw(
    raw: dict[str, Any],
    *,
    spec: IngestionSpec,
    tenant: str,
    connector: str,
    connector_version: str,
    cursor: str | None = None,
    index: int = 0,
    doc_id_field: str = "id",
    declared_data_class: DataClass | None = None,
) -> IngestedRecord:
    """Map one raw source record to an :class:`IngestedRecord`.

    Module-level rather than a method because two callers need *identical*
    mapping: this adapter, which streams records straight off a connector,
    and :mod:`ingestion.webhook_sink`, which receives the same records
    second-hand in a webhook envelope. Any drift between the two would show
    up as the same S3 object producing different documents depending on
    which path carried it, so there is exactly one implementation.
    """
    doc_id = str(raw.get(doc_id_field) or "").strip()
    if not doc_id:
        # Stable-ish fallback so delta upserts still key deterministically
        # when the source omits the id field for a record.
        doc_id = f"{spec.corpus}:{cursor or index}"

    body = raw.get(spec.body_field)
    body_mime = body_mime_for(raw, spec=spec)
    cit = spec.citation
    citation_fields: dict[str, Any] = {
        "url": raw.get(cit.url, ""),
        "title": raw.get(cit.title, ""),
        "updated_at": raw.get(cit.updated_at),
    }
    # Extractable binary (PDF/DOCX): the connector base64-ships the object's
    # bytes in ``body_field``. Decode them onto ``body_bytes`` so the
    # workflow extracts text; keep the string ``body`` empty. A malformed
    # base64 payload degrades to an empty binary record (workflow skips it),
    # never an exception that fails the page.
    body_bytes: bytes | None = None
    body_str = "" if body is None else str(body)
    if requires_bytes(body_mime):
        try:
            body_bytes = base64.b64decode(body_str, validate=True)
        except (binascii.Error, ValueError):
            body_bytes = None
        body_str = ""

    return IngestedRecord(
        tenant=tenant,
        connector=connector,
        connector_version=connector_version,
        corpus=spec.corpus,
        doc_id=doc_id,
        body=body_str,
        body_mime=body_mime,
        body_bytes=body_bytes,
        cursor_value=cursor,
        acl=acl_for(raw, spec=spec),
        citation_fields=citation_fields,
        raw=dict(raw),
        declared_data_class=declared_data_class,
    )


class ConnectorCorpusSource:
    """A :class:`~ingestion.source.Source` backed by a connector capability."""

    def __init__(
        self,
        *,
        plugin: ConnectorPlugin,
        connector: str,
        connector_version: str,
        tenant: str,
        config: ConnectionConfig,
        spec: IngestionSpec,
        doc_id_field: str = "id",
        secrets: SecretResolver | None = None,
        checkpoint: CheckpointHandle | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
        run_timeout_seconds: int = DEFAULT_RUN_TIMEOUT_SECONDS,
        body_max_bytes: int | None = None,
    ) -> None:
        self._plugin = plugin
        self._connector = connector
        self._connector_version = connector_version
        self._tenant = tenant
        self._config = config
        self._spec = spec
        self._doc_id_field = doc_id_field
        self._secrets = secrets or InMemorySecretResolver()
        self._checkpoint = checkpoint or InMemoryCheckpointHandle()
        self._page_size = max(1, page_size)
        self._run_timeout_seconds = run_timeout_seconds
        self._body_max_bytes = (
            body_max_bytes if body_max_bytes and body_max_bytes > 0 else _body_max_bytes_default()
        )

    async def pages(self, *, since: str | None) -> AsyncIterator[Page]:
        context = self._build_context()
        plan = await self._plugin.plan(
            self._config,
            self._spec.capability,
            # ``include_body`` tells a metadata-first connector (e.g. S3's
            # sync_objects, which pages object metadata) to hydrate each
            # record's body so the pipeline has content to chunk. Connectors
            # whose capability already returns bodies simply ignore the key.
            # ``max_bytes`` lifts the connector's small single-object default so
            # a whole PDF/DOCX is fetched (a truncated binary fails extraction).
            {
                "page_size": self._page_size,
                "since": since,
                "include_body": True,
                "max_bytes": self._body_max_bytes,
            },
        )

        batch: list[IngestedRecord] = []
        batch_max_cursor: str | None = None
        index = 0

        async for raw in self._plugin.execute(context, self._config, plan):
            if not isinstance(raw, dict):
                continue
            cursor = _coerce_cursor(raw, self._spec.cursor_field)
            # Adapter-side delta filter: skip anything at or before `since`.
            if since is not None and cursor is not None and cursor <= since:
                continue
            batch.append(self._to_record(raw, cursor=cursor, index=index))
            index += 1
            if cursor is not None and (batch_max_cursor is None or cursor > batch_max_cursor):
                batch_max_cursor = cursor
            if len(batch) >= self._page_size:
                yield Page(records=tuple(batch), next_cursor=batch_max_cursor)
                batch = []
                batch_max_cursor = None

        if batch:
            yield Page(records=tuple(batch), next_cursor=batch_max_cursor)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _build_context(self) -> RunContext:
        deadline = datetime.now(UTC) + timedelta(seconds=self._run_timeout_seconds)
        return RunContext(
            run_id=f"ingest-{self._connector}-{self._spec.corpus}",
            tenant=self._tenant,
            trace_id=f"ingest-{self._connector}-{self._spec.corpus}",
            idempotency_key=f"ingest:{self._tenant}:{self._connector}:{self._spec.corpus}",
            deadline=deadline,
            secrets=self._secrets,
            checkpoint=self._checkpoint,
            span=NullSpan(),
        )

    def _to_record(self, raw: dict[str, Any], *, cursor: str | None, index: int) -> IngestedRecord:
        return record_from_raw(
            raw,
            spec=self._spec,
            tenant=self._tenant,
            connector=self._connector,
            connector_version=self._connector_version,
            cursor=cursor,
            index=index,
            doc_id_field=self._doc_id_field,
        )


@dataclass(frozen=True, slots=True)
class _CorpusBinding:
    """One tenant's connection binding for a (connector, corpus) provider."""

    connection: str
    #: Control-plane instance id (UUID) of the bound connection. Reported as a
    #: run's ``instance_id`` so the console resolves the ingestion run to the
    #: same connection as the connector's ``:execute`` runs. Falls back to the
    #: human ``connection`` name when a caller (e.g. a test) omits it.
    connection_id: str
    config: ConnectionConfig
    secrets: SecretResolver
    doc_id_field: str
    page_size: int


class ConnectorSourceProvider:
    """A **tenant-aware** :class:`~ingestion.durable.SourceProvider`.

    The worker's :class:`~ingestion.durable.IngestionRegistry` keys entries by
    ``(connector, corpus)`` — *not* tenant — while an :class:`IngestRequest`
    carries the tenant. So one provider per ``(connector, corpus)`` holds a
    **binding per tenant** (each tenant's resolved `ConnectionConfig` + secret
    resolver), and :meth:`build` selects the binding matching
    ``request.tenant``. This lets two tenants' ServiceNow connections both feed
    the ``kb_knowledge`` corpus without colliding.

    A fresh plugin instance is built per :meth:`build` (via ``plugin_factory``)
    so mutable per-run plugin state never leaks across tenants or runs — the
    same isolation the runtime worker gives each ``run_once``.
    """

    def __init__(
        self,
        *,
        connector: str,
        connector_version: str,
        spec: IngestionSpec,
        plugin_factory: Callable[[], ConnectorPlugin],
    ) -> None:
        self._connector = connector
        self._connector_version = connector_version
        self._spec = spec
        self._plugin_factory = plugin_factory
        self._bindings: dict[str, _CorpusBinding] = {}

    def bind(
        self,
        *,
        tenant: str,
        connection: str,
        config: ConnectionConfig,
        connection_id: str | None = None,
        secrets: SecretResolver | None = None,
        doc_id_field: str | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        """Register (or replace) one tenant's connection for this corpus."""
        self._bindings[tenant] = _CorpusBinding(
            connection=connection,
            connection_id=connection_id or connection,
            config=config,
            secrets=secrets or InMemorySecretResolver(),
            doc_id_field=doc_id_field or self._spec.doc_id_field,
            page_size=page_size,
        )

    @property
    def tenants(self) -> tuple[str, ...]:
        return tuple(sorted(self._bindings))

    def connection_for(self, tenant: str) -> str | None:
        """Return the control-plane instance id bound for ``tenant`` (or ``None``).

        The Temporal activity reports this as the run's ``instance_id`` so the
        console links the ingestion run to its connection card.
        """
        binding = self._bindings.get(tenant)
        return binding.connection_id if binding is not None else None

    def build(self, request: IngestRequest) -> Source:
        binding = self._bindings.get(request.tenant)
        if binding is None:
            raise KeyError(
                f"no {self._connector}/{self._spec.corpus} connection registered "
                f"for tenant {request.tenant!r}"
            )
        return ConnectorCorpusSource(
            plugin=self._plugin_factory(),
            connector=self._connector,
            connector_version=self._connector_version,
            tenant=request.tenant,
            config=binding.config,
            spec=self._spec,
            doc_id_field=binding.doc_id_field,
            secrets=binding.secrets,
            page_size=binding.page_size,
        )


def register_connector_corpus(
    registry: IngestionRegistry,
    *,
    plugin: ConnectorPlugin,
    connector: str,
    connector_version: str,
    tenant: str,
    config: ConnectionConfig,
    spec: IngestionSpec,
    doc_id_field: str | None = None,
    secrets: SecretResolver | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> None:
    """Register one connector corpus for a single tenant into ``registry``.

    A single-connection convenience (used by tests and single-tenant callers):
    it wraps ``plugin`` in a one-shot factory, binds ``tenant``, and registers
    the provider + spec under ``(connector, spec.corpus)``. The live worker
    (``bootstrap.build_registry``) instead groups all tenants' connections into
    one provider per ``(connector, corpus)`` — call this only when you know the
    corpus has a single connection. ``doc_id_field`` defaults to the spec's
    self-declared ``doc_id_field``.
    """
    provider = ConnectorSourceProvider(
        connector=connector,
        connector_version=connector_version,
        spec=spec,
        plugin_factory=lambda: plugin,
    )
    provider.bind(
        tenant=tenant,
        connection=f"{connector}:{spec.corpus}",
        config=config,
        secrets=secrets,
        doc_id_field=doc_id_field,
        page_size=page_size,
    )
    registry.register(
        connector=connector,
        corpus=spec.corpus,
        provider=provider,
        spec=spec,
    )


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "DEFAULT_RUN_TIMEOUT_SECONDS",
    "ConnectorCorpusSource",
    "ConnectorSourceProvider",
    "acl_for",
    "body_mime_for",
    "record_from_raw",
    "register_connector_corpus",
]
