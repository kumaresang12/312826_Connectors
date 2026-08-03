"""Cognee-backed :class:`~ingestion.memory.EnterpriseMemoryPort`.

Cognee (https://github.com/topoteretes/cognee) turns documents into a
knowledge graph. This module adapts it to the port so the corpus lane can
terminate in Cognee instead of the in-memory fake, without the workflow,
the Temporal schedules, DLP, or the classifier knowing anything about it.

Verb mapping
------------

* :meth:`CogneeEnterpriseMemory.upsert_batch` (and ``upsert_chunks``,
  which delegates to it) → ``DELETE`` the document's prior data item,
  then ``POST /api/v1/add`` with the rendered document, then one
  ``POST /api/v1/cognify`` per touched dataset.
* :meth:`CogneeEnterpriseMemory.search` → deliberately unimplemented;
  see the method docstring.

Three impedance mismatches are resolved here rather than papered over
(``docs/connectors/sink_webhook.md`` §5 has the full list):

* **Replace semantics.** ``add`` is append-only, so a document upsert is
  delete-then-add. Not atomic: a crash between the calls leaves the
  document *absent* rather than duplicated, which the next delta ingest
  repairs. The alternative failure mode — duplicated chunks — is not
  self-healing, so this ordering is the deliberate choice.
* **Tenant isolation.** Cognee has one flat dataset namespace, so
  tenancy is encoded into the dataset name by :func:`dataset_name`.
* **Empty-chunk eviction.** A ``DocumentUpsert`` with no chunks means
  every chunk was refused by DLP; the delete happens and the add is
  skipped, so previously-indexed content does not linger.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

import httpx

from ingestion.memory import DocumentUpsert
from ingestion.record import IngestedChunk

log = logging.getLogger("ingestion.cognee")

#: Compose service name; the worker reaches Cognee over the compose network.
DEFAULT_BASE_URL = "http://cognee:8000"

#: Cognee's own bootstrap defaults (single-user mode). Overridable via env.
DEFAULT_EMAIL = "default_user@example.com"
DEFAULT_PASSWORD = "default_password"

_DATASET_PREFIX = "cf"
_DOC_PREFIX = "cfdoc"
_SLUG_MAX = 40
_UNSAFE = re.compile(r"[^a-z0-9]+")


class CogneeError(RuntimeError):
    """A Cognee call failed in a way the caller must not ignore.

    Raised from the write path only. The ingest activity lets it escape so
    Temporal retries the page — an upsert that silently no-ops would
    advance the cursor past documents that never landed.
    """


def _slug(value: str) -> str:
    return _UNSAFE.sub("_", value.lower()).strip("_")[:_SLUG_MAX]


def dataset_name(tenant: str, corpus: str) -> str:
    """Cognee dataset name for a ``(tenant, corpus)`` pair.

    Cognee has a single flat dataset namespace, so tenancy has to be
    encoded into the name — which makes this function a security
    boundary, not a formatting helper. The readable ``tenant__corpus``
    part is lossy (slugged for Cognee's name rules), so a digest of the
    *exact* pair is appended: two different pairs cannot collapse onto
    one dataset even when their slugs collide.
    """
    digest = hashlib.sha256(f"{tenant}\x00{corpus}".encode()).hexdigest()[:12]
    return f"{_DATASET_PREFIX}_{_slug(tenant)}__{_slug(corpus)}__{digest}"


def document_stem(doc_id: str) -> str:
    """Deterministic Cognee data-item name for *doc_id*.

    ``doc_id`` is source-shaped — an S3 key with slashes, a ServiceNow
    ``sys_id``, a Confluence page id — so it is hashed rather than
    sanitised. The name has to survive a round trip through a multipart
    filename and back out of Cognee's ``name`` field, because that is how
    a re-ingest finds the document's prior item to delete.
    """
    return f"{_DOC_PREFIX}-{hashlib.sha256(doc_id.encode()).hexdigest()[:32]}"


def render_document(chunks: Sequence[IngestedChunk]) -> str:
    """Render one document's chunks into the text handed to Cognee.

    Cognee re-chunks whatever it is given, so our chunk boundaries are
    advisory; what matters is that the provenance the platform resolved
    (citation, classification) travels with the text instead of being
    dropped at the boundary.

    ACL principals are deliberately **not** included: this text is fed to
    an LLM for entity extraction, and internal user/group identifiers
    have no business in a prompt.
    """
    ordered = sorted(chunks, key=lambda c: c.order)
    first = ordered[0]
    cite = first.citation
    header = [
        f"Title: {cite.title}",
        f"Source: {cite.url}",
        f"Connector: {cite.source_connector} {cite.source_version}",
        f"Classification: {first.data_class}",
    ]
    if cite.updated_at is not None:
        header.append(f"Updated: {cite.updated_at.isoformat()}")
    body = "\n\n".join(c.text for c in ordered)
    return "\n".join(header) + "\n\n" + body + "\n"


def _validate(
    *, tenant: str, corpus: str, doc_id: str, chunks: Iterable[IngestedChunk]
) -> tuple[IngestedChunk, ...]:
    """Reject chunks whose own coordinates disagree with the upsert key.

    Same guard as :class:`~ingestion.memory.InMemoryEnterpriseMemory`, so
    a caller bug surfaces identically on both backends instead of only
    showing up as cross-tenant data in Cognee.
    """
    ordered = tuple(chunks)
    for ch in ordered:
        if ch.tenant != tenant or ch.corpus != corpus or ch.doc_id != doc_id:
            raise ValueError("IngestedChunk.tenant/corpus/doc_id must match upsert key")
    return ordered


class CogneeEnterpriseMemory:
    """Enterprise Memory backed by a Cognee server.

    Authenticates with an API key (``X-Api-Key``) when one is configured,
    otherwise by logging in as Cognee's single-user default and caching
    the JWT, re-logging in once on a 401/403 so an expired token is not a
    permanent failure.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        api_key: str | None = None,
        email: str | None = None,
        password: str | None = None,
        cognify: bool = True,
        timeout: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key or None
        self._email = email or None
        self._password = password or None
        self._cognify = cognify
        self._timeout = timeout
        self._client = client
        self._owned: httpx.AsyncClient | None = None
        self._bearer: str | None = None
        self._dataset_ids: dict[str, str] = {}
        self._dataset_lock = asyncio.Lock()

    # -- plumbing ------------------------------------------------------

    def _http(self) -> httpx.AsyncClient:
        if self._client is not None:
            return self._client
        if self._owned is None:
            self._owned = httpx.AsyncClient(timeout=self._timeout)
        return self._owned

    async def _auth_headers(self) -> dict[str, str]:
        if self._api_key:
            return {"X-Api-Key": self._api_key}
        if self._email and self._password:
            if self._bearer is None:
                await self._login()
            return {"Authorization": f"Bearer {self._bearer}"}
        # Cognee with ENABLE_BACKEND_ACCESS_CONTROL=false serves
        # unauthenticated calls as its default user.
        return {}

    async def _login(self) -> None:
        resp = await self._http().post(
            f"{self._base_url}/api/v1/auth/login",
            data={"username": self._email, "password": self._password},
        )
        if resp.is_error:
            raise CogneeError(f"cognee login failed: HTTP {resp.status_code} {resp.text[:200]}")
        token = resp.json().get("access_token")
        if not token:
            raise CogneeError("cognee login returned no access_token")
        self._bearer = str(token)

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = f"{self._base_url}{path}"
        headers = dict(kwargs.pop("headers", None) or {})
        headers.update(await self._auth_headers())
        resp = await self._http().request(method, url, headers=headers, **kwargs)
        expired = resp.status_code in (
            httpx.codes.UNAUTHORIZED,
            httpx.codes.FORBIDDEN,
        )
        if expired and self._bearer is not None and not self._api_key:
            self._bearer = None
            headers.update(await self._auth_headers())
            resp = await self._http().request(method, url, headers=headers, **kwargs)
        return resp

    # -- datasets ------------------------------------------------------

    async def _find_dataset(self, name: str) -> str | None:
        resp = await self._request("GET", "/api/v1/datasets")
        if resp.is_error:
            raise CogneeError(
                f"cognee list datasets failed: HTTP {resp.status_code} {resp.text[:200]}"
            )
        for row in resp.json() or ():
            if isinstance(row, dict) and row.get("name") == name:
                found = row.get("id")
                if found:
                    return str(found)
        return None

    async def _dataset_id(self, name: str) -> str:
        cached = self._dataset_ids.get(name)
        if cached is not None:
            return cached
        # Serialised: concurrent batches for the same corpus must not both
        # create the dataset (Cognee would end up with two same-named rows
        # and half our documents in each).
        async with self._dataset_lock:
            cached = self._dataset_ids.get(name)
            if cached is not None:
                return cached
            found = await self._find_dataset(name)
            if found is None:
                resp = await self._request("POST", "/api/v1/datasets", json={"name": name})
                if not resp.is_error:
                    body = resp.json()
                    found = str(body.get("id") or "") or None
                # Either the create raced another writer or it returned a
                # body we don't recognise; re-read rather than guess.
                if found is None:
                    found = await self._find_dataset(name)
            if found is None:
                raise CogneeError(f"cognee dataset {name!r} could not be resolved")
            self._dataset_ids[name] = found
            return found

    async def _items(self, dataset_id: str) -> dict[str, list[str]]:
        """Map data-item stem → ids for one dataset (``{}`` when empty)."""
        resp = await self._request("GET", f"/api/v1/datasets/{dataset_id}/data")
        if resp.status_code == httpx.codes.NOT_FOUND:
            return {}
        if resp.is_error:
            raise CogneeError(
                f"cognee list dataset data failed: HTTP {resp.status_code} {resp.text[:200]}"
            )
        out: dict[str, list[str]] = defaultdict(list)
        for row in resp.json() or ():
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "")
            data_id = row.get("id")
            if not name or not data_id:
                continue
            # Cognee may report the item with or without its extension.
            stem = name.rsplit(".", 1)[0] if "." in name else name
            out[stem].append(str(data_id))
        return dict(out)

    # -- write path ----------------------------------------------------

    async def _delete_item(self, dataset_id: str, data_id: str) -> None:
        resp = await self._request("DELETE", f"/api/v1/datasets/{dataset_id}/data/{data_id}")
        # 404 means someone already removed it — the post-state we wanted.
        if resp.is_error and resp.status_code != httpx.codes.NOT_FOUND:
            raise CogneeError(
                f"cognee delete data {data_id} failed: HTTP {resp.status_code} {resp.text[:200]}"
            )

    async def _add(self, dataset_id: str, stem: str, text: str) -> None:
        resp = await self._request(
            "POST",
            "/api/v1/add",
            files=[("data", (f"{stem}.txt", text.encode(), "text/plain"))],
            data={"datasetId": dataset_id, "run_in_background": "false"},
        )
        if resp.is_error:
            raise CogneeError(
                f"cognee add {stem} failed: HTTP {resp.status_code} {resp.text[:200]}"
            )

    async def _cognify_dataset(self, dataset_id: str, name: str) -> None:
        """Kick graph building for a dataset (best-effort, never fatal).

        ``add`` is the durability boundary — once it returns, the document
        is in Cognee. ``cognify`` is the LLM-backed graph build on top, so
        it fails for reasons that have nothing to do with our data (no
        ``LLM_API_KEY``, rate limit, or HTTP 409 because a build for this
        dataset is already running). Failing the ingest over that would
        strand a page that landed correctly.
        """
        resp = await self._request(
            "POST",
            "/api/v1/cognify",
            json={"datasetIds": [dataset_id], "runInBackground": True},
        )
        if resp.is_error:
            log.warning(
                "cognee cognify %s failed (ignored): HTTP %s %s",
                name,
                resp.status_code,
                resp.text[:200],
            )

    async def upsert_chunks(
        self,
        *,
        tenant: str,
        corpus: str,
        doc_id: str,
        chunks: Iterable[IngestedChunk],
    ) -> None:
        await self.upsert_batch(
            [
                DocumentUpsert(
                    tenant=tenant,
                    corpus=corpus,
                    doc_id=doc_id,
                    chunks=_validate(tenant=tenant, corpus=corpus, doc_id=doc_id, chunks=chunks),
                )
            ]
        )

    async def upsert_batch(self, documents: Sequence[DocumentUpsert]) -> None:
        grouped: dict[str, list[DocumentUpsert]] = defaultdict(list)
        for doc in documents:
            _validate(
                tenant=doc.tenant,
                corpus=doc.corpus,
                doc_id=doc.doc_id,
                chunks=doc.chunks,
            )
            grouped[dataset_name(doc.tenant, doc.corpus)].append(doc)

        for name, docs in grouped.items():
            dataset_id = await self._dataset_id(name)
            # One listing per dataset per batch. Documents are partitioned
            # across batches by doc_id, so a concurrent batch never touches
            # an item in this snapshot.
            existing = await self._items(dataset_id)
            touched = False
            for doc in docs:
                stem = document_stem(doc.doc_id)
                for data_id in existing.get(stem, ()):
                    await self._delete_item(dataset_id, data_id)
                chunks = tuple(doc.chunks)
                if not chunks:
                    continue
                await self._add(dataset_id, stem, render_document(chunks))
                touched = True
            if touched and self._cognify:
                await self._cognify_dataset(dataset_id, name)

    # -- read path -----------------------------------------------------

    async def search(
        self,
        *,
        tenant: str,
        query: str,
        caller_principals: frozenset[str],
        limit: int = 10,
    ) -> list[IngestedChunk]:
        """Not implemented — retrieval stays on Cognee's own API.

        The port contract is "return chunks this caller may see", and
        neither half of that survives the boundary. Cognee answers with
        generated text or its own re-chunked fragments, so the
        ``citation`` / ``chunk_id`` / ``order`` fields could only be
        fabricated; and it never received our ``AclScope``, so nothing
        here can enforce the principal intersection.

        Returning plausible-looking chunks with invented provenance and no
        ACL check would be worse than refusing, so this refuses. Query
        Cognee's ``POST /api/v1/search`` directly (see :meth:`search_raw`),
        where its own permission model applies.
        """
        raise NotImplementedError(
            "CogneeEnterpriseMemory does not serve the platform's search verb; "
            "query Cognee's own POST /api/v1/search instead "
            "(see docs/connectors/sink_webhook.md §5.3)"
        )

    async def search_raw(
        self,
        *,
        tenant: str,
        corpus: str,
        query: str,
        search_type: str = "GRAPH_COMPLETION",
        top_k: int = 5,
    ) -> Any:
        """Pass a query to Cognee and return its native response.

        Not part of the port — this exists so an operator can prove that
        ingested data actually landed in the graph, which is the one
        question the write path cannot answer about itself.
        """
        resp = await self._request(
            "POST",
            "/api/v1/search",
            json={
                "query": query,
                "searchType": search_type,
                "datasets": [dataset_name(tenant, corpus)],
                "topK": top_k,
            },
        )
        if resp.is_error:
            raise CogneeError(f"cognee search failed: HTTP {resp.status_code} {resp.text[:200]}")
        return resp.json()

    async def aclose(self) -> None:
        if self._owned is not None:
            await self._owned.aclose()
            self._owned = None


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_EMAIL",
    "DEFAULT_PASSWORD",
    "CogneeEnterpriseMemory",
    "CogneeError",
    "dataset_name",
    "document_stem",
    "render_document",
]
