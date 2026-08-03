"""``EnterpriseMemoryPort`` -- the vector-store boundary.

Real Enterprise Memory lives outside this repo (routed via LiteLLM
per residency policy). The service defines a tight protocol here and
ships an :class:`InMemoryEnterpriseMemory` implementation for tests
and integration harnesses.

The protocol has three verbs:

* :meth:`upsert_chunks` -- insert/replace all chunks belonging to a
  single document. Called per-document; the ingestion workflow deletes
  the document's prior chunks in the same call to keep the store
  idempotent on delta re-ingestion.
* :meth:`upsert_batch` -- insert/replace many documents in one call
  (A-P4). The throughput path collects a page's surviving chunks and
  flushes them in batches so a real backend can amortise the embed +
  vector-write round-trip (routed via LiteLLM) over many documents
  instead of paying it once per document. Each :class:`DocumentUpsert`
  in the batch has the same replace-semantics as :meth:`upsert_chunks`.
* :meth:`search` -- retrieve chunks visible to the caller's principals.
  The retrieval side (agents, northbound query APIs) calls this with
  the caller's normalised principal bag; the port implements the
  ACL intersection test.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from ingestion.acl import AclScope, principals_intersect
from ingestion.record import IngestedChunk


@dataclass(frozen=True, slots=True)
class DocumentUpsert:
    """One document's worth of chunks to (idempotently) replace.

    The unit of :meth:`EnterpriseMemoryPort.upsert_batch`. An empty
    ``chunks`` tuple is meaningful — it evicts the document's prior
    chunks (delta correctness when every chunk was refused by DLP).
    """

    tenant: str
    corpus: str
    doc_id: str
    chunks: tuple[IngestedChunk, ...] = field(default_factory=tuple)


@runtime_checkable
class EnterpriseMemoryPort(Protocol):
    """Vector-store contract."""

    async def upsert_chunks(
        self,
        *,
        tenant: str,
        corpus: str,
        doc_id: str,
        chunks: Iterable[IngestedChunk],
    ) -> None:
        """Replace every prior chunk for (tenant, corpus, doc_id) with *chunks*."""

    async def upsert_batch(self, documents: Sequence[DocumentUpsert]) -> None:
        """Replace many documents in one call (A-P4 batched throughput).

        Semantically equivalent to calling :meth:`upsert_chunks` once per
        document, but exposed as a single verb so a real backend can batch
        the embed + write. Implementations MAY parallelise internally; the
        caller already bounds how many batches are in flight at once.
        """

    async def search(
        self,
        *,
        tenant: str,
        query: str,
        caller_principals: frozenset[str],
        limit: int = 10,
    ) -> list[IngestedChunk]:
        """Return chunks matching *query* that the caller may see.

        The port is responsible for ACL enforcement -- the retrieval
        side never sees a chunk it shouldn't. Ranking is
        implementation-defined; the in-memory fake uses substring
        containment so tests stay deterministic without an embedding
        model.
        """


class InMemoryEnterpriseMemory:
    """In-memory fake -- deterministic and fast, for tests only.

    Keys chunks by ``(tenant, corpus, doc_id)`` so upserts are atomic
    per-document. Ranking is a simple substring score; ACL filtering
    is the real thing (:func:`~ingestion.acl.principals_intersect`).
    """

    def __init__(self) -> None:
        # (tenant, corpus, doc_id) -> ordered list of chunks
        self._store: dict[tuple[str, str, str], list[IngestedChunk]] = {}

    def _apply(
        self,
        *,
        tenant: str,
        corpus: str,
        doc_id: str,
        chunks: Iterable[IngestedChunk],
    ) -> None:
        key = (tenant, corpus, doc_id)
        ordered = sorted(chunks, key=lambda c: c.order)
        # Validate the caller isn't crossing keys.
        for ch in ordered:
            if ch.tenant != tenant or ch.corpus != corpus or ch.doc_id != doc_id:
                raise ValueError(
                    "IngestedChunk.tenant/corpus/doc_id must match upsert key"
                )
        self._store[key] = ordered

    async def upsert_chunks(
        self,
        *,
        tenant: str,
        corpus: str,
        doc_id: str,
        chunks: Iterable[IngestedChunk],
    ) -> None:
        self._apply(tenant=tenant, corpus=corpus, doc_id=doc_id, chunks=chunks)

    async def upsert_batch(self, documents: Sequence[DocumentUpsert]) -> None:
        for doc in documents:
            self._apply(
                tenant=doc.tenant,
                corpus=doc.corpus,
                doc_id=doc.doc_id,
                chunks=doc.chunks,
            )

    async def search(
        self,
        *,
        tenant: str,
        query: str,
        caller_principals: frozenset[str],
        limit: int = 10,
    ) -> list[IngestedChunk]:
        q = query.lower().strip()
        results: list[tuple[int, IngestedChunk]] = []
        for (t, _corpus, _doc_id), chunks in self._store.items():
            if t != tenant:
                continue
            for ch in chunks:
                if not principals_intersect(ch.acl, caller_principals):
                    continue
                if not q or q in ch.text.lower():
                    # Score by count of query hits -- deterministic and
                    # good enough for test assertions.
                    score = ch.text.lower().count(q) if q else 1
                    results.append((score, ch))
        results.sort(key=lambda pair: (-pair[0], pair[1].order))
        return [ch for _score, ch in results[:limit]]

    # -- helpers for tests ---------------------------------------------

    def all_chunks(self) -> list[IngestedChunk]:
        out: list[IngestedChunk] = []
        for chunks in self._store.values():
            out.extend(chunks)
        return out

    def document_count(self) -> int:
        return len(self._store)


def _acl_for(chunk: IngestedChunk) -> AclScope:
    # Small indirection kept in case future implementations need to
    # override ACL resolution (e.g. re-hydrate from a stored bag).
    return chunk.acl


__all__ = ["DocumentUpsert", "EnterpriseMemoryPort", "InMemoryEnterpriseMemory"]
