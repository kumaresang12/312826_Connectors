"""Cognee memory-backend tests (offline, fake Cognee over MockTransport).

`FakeCognee` models just enough of the server to make the *semantics* the
port promises observable: replace-on-reupsert, eviction on an empty chunk
set, and one dataset per (tenant, corpus). Those are the three places an
append-only external API and our replace-oriented port disagree, so they
are where a regression would silently corrupt a corpus rather than fail.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cf_core.residency import DataClass
from ingestion.acl import AclScope
from ingestion.cognee_memory import (
    CogneeEnterpriseMemory,
    CogneeError,
    dataset_name,
    document_stem,
    render_document,
)
from ingestion.memory import DocumentUpsert
from ingestion.record import Citation, IngestedChunk


def _chunk(
    *,
    tenant: str = "acme-eu",
    corpus: str = "objects",
    doc_id: str = "reports/q3.txt",
    order: int = 0,
    text: str = "quarterly revenue was up",
    principals: tuple[str, ...] = ("group:finance",),
) -> IngestedChunk:
    return IngestedChunk(
        tenant=tenant,
        corpus=corpus,
        doc_id=doc_id,
        chunk_id=f"{doc_id}#{order}",
        order=order,
        text=text,
        tokens=len(text.split()),
        citation=Citation(
            url=f"s3://bucket/{doc_id}",
            title="Q3 report",
            updated_at=datetime(2026, 7, 1, tzinfo=UTC),
            source_connector="aws-s3",
            source_version="0.1.0",
        ),
        acl=AclScope.from_iterable(principals),
        data_class=DataClass.CONFIDENTIAL,
    )


def _form_field(content: bytes, field: str) -> str:
    pattern = ('name="' + field + '"\r\n\r\n(.*?)\r\n--').encode()
    found = re.search(pattern, content, re.S)
    return found.group(1).decode() if found else ""


def _file_part(content: bytes) -> tuple[str, str]:
    found = re.search(
        rb'filename="([^"]+)"\r\nContent-Type: [^\r]+\r\n\r\n(.*?)\r\n--',
        content,
        re.S,
    )
    assert found is not None, "add call carried no file part"
    return found.group(1).decode(), found.group(2).decode()


class FakeCognee:
    """Minimal Cognee server: datasets, data items, add/delete/cognify."""

    def __init__(self, *, report_extension: bool = False) -> None:
        self.datasets: dict[str, str] = {}
        self.items: dict[str, dict[str, str]] = {}
        self.calls: list[tuple[str, str]] = []
        self.added: list[tuple[str, str, str]] = []
        self.deleted: list[tuple[str, str]] = []
        self.cognified: list[list[str]] = []
        self.logins = 0
        self.fail_add = 0
        self.fail_cognify = False
        self.require_bearer: str | None = None
        self._report_extension = report_extension
        self._seq = 0

    def _next(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def dataset_id_for(self, name: str) -> str:
        for ds_id, ds_name in self.datasets.items():
            if ds_name == name:
                return ds_id
        raise AssertionError(f"no dataset named {name!r}")

    def names_in(self, name: str) -> list[str]:
        return sorted(self.items.get(self.dataset_id_for(name), {}).values())

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))

        if path == "/api/v1/auth/login":
            self.logins += 1
            return httpx.Response(200, json={"access_token": f"tok{self.logins}"})

        if self.require_bearer is not None:
            expected = f"Bearer {self.require_bearer}"
            if request.headers.get("Authorization") != expected:
                return httpx.Response(401, json={"detail": "token expired"})

        for route in (self._route_datasets, self._route_data, self._route_pipeline):
            resp = route(request)
            if resp is not None:
                return resp
        return httpx.Response(404, text=f"unrouted {request.method} {path}")

    def _route_datasets(self, request: httpx.Request) -> httpx.Response | None:
        if request.url.path != "/api/v1/datasets":
            return None
        if request.method == "GET":
            return httpx.Response(
                200,
                json=[{"id": i, "name": n} for i, n in self.datasets.items()],
            )
        name = json.loads(request.content)["name"]
        ds_id = self._next("ds")
        self.datasets[ds_id] = name
        self.items[ds_id] = {}
        return httpx.Response(200, json={"id": ds_id, "name": name})

    def _route_data(self, request: httpx.Request) -> httpx.Response | None:
        parts = request.url.path.strip("/").split("/")
        if len(parts) < 5 or parts[2] != "datasets" or parts[4] != "data":
            return None
        if len(parts) == 5:
            rows: list[dict[str, Any]] = []
            for data_id, filename in self.items.get(parts[3], {}).items():
                stem = filename.rsplit(".", 1)[0]
                rows.append(
                    {
                        "id": data_id,
                        "name": filename if self._report_extension else stem,
                        "extension": ".txt",
                    }
                )
            return httpx.Response(200, json=rows)
        ds_id, data_id = parts[3], parts[5]
        self.deleted.append((ds_id, data_id))
        existed = self.items.get(ds_id, {}).pop(data_id, None)
        return httpx.Response(200 if existed else 404, json={})

    def _route_pipeline(self, request: httpx.Request) -> httpx.Response | None:
        path = request.url.path
        if path == "/api/v1/add":
            if self.fail_add > 0:
                self.fail_add -= 1
                return httpx.Response(500, text="add exploded")
            ds_id = _form_field(request.content, "datasetId")
            filename, body = _file_part(request.content)
            data_id = self._next("data")
            self.items.setdefault(ds_id, {})[data_id] = filename
            self.added.append((ds_id, filename, body))
            return httpx.Response(200, json={"id": data_id})
        if path == "/api/v1/cognify":
            if self.fail_cognify:
                return httpx.Response(409, text="pipeline already running")
            self.cognified.append(list(json.loads(request.content)["datasetIds"]))
            return httpx.Response(200, json={"pipeline_run_id": self._next("run")})
        if path == "/api/v1/search":
            return httpx.Response(200, json={"result": "an answer"})
        return None


# -- naming ------------------------------------------------------------


def test_dataset_name_separates_tenants() -> None:
    a = dataset_name("acme-eu", "objects")
    b = dataset_name("beta-us", "objects")
    assert a != b
    assert a.startswith("cf_acme_eu__objects__")


def test_dataset_name_survives_slug_collisions() -> None:
    # "a-b"/"c" and "a_b"/"c" slug to the same readable prefix. If the name
    # were just the slug, two tenants would share one dataset — the digest
    # is what makes this function a usable isolation boundary.
    first = dataset_name("a-b", "c")
    second = dataset_name("a_b", "c")
    assert first != second

    # Same for a corpus name that could absorb the separator.
    assert dataset_name("a", "b__c") != dataset_name("a__b", "c")


def test_document_stem_is_deterministic_and_path_safe() -> None:
    stem = document_stem("reports/2026/q3 final.txt")
    assert stem == document_stem("reports/2026/q3 final.txt")
    assert stem != document_stem("reports/2026/q4 final.txt")
    assert re.fullmatch(r"cfdoc-[0-9a-f]{32}", stem)


def test_render_document_carries_provenance_but_not_acl() -> None:
    text = render_document(
        [
            _chunk(order=1, text="second part"),
            _chunk(order=0, text="first part"),
        ]
    )
    assert "Title: Q3 report" in text
    assert "Source: s3://bucket/reports/q3.txt" in text
    assert "Connector: aws-s3 0.1.0" in text
    assert "Classification: confidential" in text
    # Chunk order is restored regardless of input order.
    assert text.index("first part") < text.index("second part")
    # ACL principals are internal identifiers and this text is fed to an
    # LLM for entity extraction.
    assert "group:finance" not in text


# -- write path --------------------------------------------------------


@pytest.mark.asyncio
async def test_upsert_creates_dataset_adds_document_and_cognifies() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        await mem.upsert_chunks(
            tenant="acme-eu",
            corpus="objects",
            doc_id="reports/q3.txt",
            chunks=[_chunk()],
        )

    name = dataset_name("acme-eu", "objects")
    assert fake.names_in(name) == [f"{document_stem('reports/q3.txt')}.txt"]
    ds_id, _filename, body = fake.added[0]
    assert ds_id == fake.dataset_id_for(name)
    assert "quarterly revenue was up" in body
    assert fake.cognified == [[ds_id]]


@pytest.mark.asyncio
async def test_reupsert_replaces_rather_than_appends() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        for text in ("first version", "second version"):
            await mem.upsert_chunks(
                tenant="acme-eu",
                corpus="objects",
                doc_id="reports/q3.txt",
                chunks=[_chunk(text=text)],
            )

    name = dataset_name("acme-eu", "objects")
    # One item, not two: the delta re-ingest replaced the document.
    assert len(fake.names_in(name)) == 1
    assert len(fake.deleted) == 1
    assert "second version" in fake.added[-1][2]

    # Delete must precede add — the reverse ordering would leave a window
    # where both versions are searchable, and a crash inside it would make
    # that permanent.
    ordered = [c for c in fake.calls if c[0] == "DELETE" or c[1] == "/api/v1/add"]
    assert [c[0] for c in ordered] == ["POST", "DELETE", "POST"]


@pytest.mark.asyncio
async def test_reupsert_matches_items_reported_with_extension() -> None:
    # Cognee reports a data item's `name` with or without the extension
    # depending on how it was ingested; missing the match would silently
    # turn every re-ingest into an append.
    fake = FakeCognee(report_extension=True)
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        for text in ("v1", "v2"):
            await mem.upsert_chunks(
                tenant="acme-eu",
                corpus="objects",
                doc_id="reports/q3.txt",
                chunks=[_chunk(text=text)],
            )

    assert len(fake.names_in(dataset_name("acme-eu", "objects"))) == 1


@pytest.mark.asyncio
async def test_empty_chunks_evicts_the_document() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        await mem.upsert_chunks(
            tenant="acme-eu",
            corpus="objects",
            doc_id="reports/q3.txt",
            chunks=[_chunk()],
        )
        # Every chunk refused by DLP on the re-ingest → eviction, not no-op.
        await mem.upsert_batch(
            [DocumentUpsert(tenant="acme-eu", corpus="objects", doc_id="reports/q3.txt")]
        )

    assert fake.names_in(dataset_name("acme-eu", "objects")) == []
    assert len(fake.added) == 1


@pytest.mark.asyncio
async def test_eviction_only_does_not_cognify() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        await mem.upsert_batch(
            [DocumentUpsert(tenant="acme-eu", corpus="objects", doc_id="gone.txt")]
        )
    # Nothing was added, so there is no graph work to pay an LLM for.
    assert fake.cognified == []


@pytest.mark.asyncio
async def test_batch_groups_by_dataset_and_cognifies_once_each() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        await mem.upsert_batch(
            [
                DocumentUpsert(
                    tenant="acme-eu",
                    corpus="objects",
                    doc_id="a.txt",
                    chunks=(_chunk(doc_id="a.txt"),),
                ),
                DocumentUpsert(
                    tenant="acme-eu",
                    corpus="objects",
                    doc_id="b.txt",
                    chunks=(_chunk(doc_id="b.txt"),),
                ),
                DocumentUpsert(
                    tenant="beta-us",
                    corpus="objects",
                    doc_id="a.txt",
                    chunks=(_chunk(tenant="beta-us", doc_id="a.txt"),),
                ),
            ]
        )

    acme = dataset_name("acme-eu", "objects")
    beta = dataset_name("beta-us", "objects")
    assert len(fake.names_in(acme)) == 2
    assert len(fake.names_in(beta)) == 1
    # One cognify per touched dataset, not one per document.
    assert sorted(fake.cognified) == sorted(
        [[fake.dataset_id_for(acme)], [fake.dataset_id_for(beta)]]
    )


@pytest.mark.asyncio
async def test_same_doc_id_in_two_tenants_stays_separate() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        for tenant in ("acme-eu", "beta-us"):
            await mem.upsert_chunks(
                tenant=tenant,
                corpus="objects",
                doc_id="shared.txt",
                chunks=[_chunk(tenant=tenant, doc_id="shared.txt")],
            )

    assert len(fake.datasets) == 2
    assert fake.deleted == []  # neither tenant's write touched the other's


@pytest.mark.asyncio
async def test_dataset_is_resolved_once_and_reused() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        for doc in ("a.txt", "b.txt", "c.txt"):
            await mem.upsert_chunks(
                tenant="acme-eu",
                corpus="objects",
                doc_id=doc,
                chunks=[_chunk(doc_id=doc)],
            )

    creates = [c for c in fake.calls if c == ("POST", "/api/v1/datasets")]
    assert len(creates) == 1
    assert len([c for c in fake.calls if c == ("GET", "/api/v1/datasets")]) == 1


@pytest.mark.asyncio
async def test_chunk_coordinates_must_match_the_upsert_key() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        with pytest.raises(ValueError, match="must match upsert key"):
            await mem.upsert_chunks(
                tenant="acme-eu",
                corpus="objects",
                doc_id="reports/q3.txt",
                chunks=[_chunk(tenant="beta-us")],
            )
    # Rejected before any write — a mismatch must not half-land.
    assert fake.added == []


# -- failure handling --------------------------------------------------


@pytest.mark.asyncio
async def test_add_failure_raises_so_temporal_retries_the_page() -> None:
    fake = FakeCognee()
    fake.fail_add = 1
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        with pytest.raises(CogneeError, match="cognee add"):
            await mem.upsert_chunks(
                tenant="acme-eu",
                corpus="objects",
                doc_id="reports/q3.txt",
                chunks=[_chunk()],
            )


@pytest.mark.asyncio
async def test_cognify_failure_is_not_fatal() -> None:
    # `add` already succeeded, so the documents are durable in Cognee. A
    # missing LLM key or a concurrent pipeline must not strand the page.
    fake = FakeCognee()
    fake.fail_cognify = True
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        await mem.upsert_chunks(
            tenant="acme-eu",
            corpus="objects",
            doc_id="reports/q3.txt",
            chunks=[_chunk()],
        )
    assert len(fake.added) == 1


@pytest.mark.asyncio
async def test_expired_token_triggers_one_relogin_and_retry() -> None:
    fake = FakeCognee()
    # Only the second-issued token is accepted, so the first call 401s.
    fake.require_bearer = "tok2"
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory(
            "http://cognee",
            client=client,
            email="svc@example.com",
            password="pw",
        )
        await mem.upsert_chunks(
            tenant="acme-eu",
            corpus="objects",
            doc_id="reports/q3.txt",
            chunks=[_chunk()],
        )

    assert fake.logins == 2
    assert len(fake.added) == 1


@pytest.mark.asyncio
async def test_api_key_is_sent_and_never_logs_in() -> None:
    fake = FakeCognee()
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("X-Api-Key"))
        return fake.handle(request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client, api_key="ck_1")
        await mem.upsert_chunks(
            tenant="acme-eu",
            corpus="objects",
            doc_id="reports/q3.txt",
            chunks=[_chunk()],
        )

    assert fake.logins == 0
    assert set(seen) == {"ck_1"}


@pytest.mark.asyncio
async def test_cognify_can_be_disabled() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client, cognify=False)
        await mem.upsert_chunks(
            tenant="acme-eu",
            corpus="objects",
            doc_id="reports/q3.txt",
            chunks=[_chunk()],
        )
    assert fake.added != []
    assert fake.cognified == []


# -- read path ---------------------------------------------------------


@pytest.mark.asyncio
async def test_search_refuses_rather_than_faking_provenance() -> None:
    fake = FakeCognee()
    async with fake.client() as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        with pytest.raises(NotImplementedError, match="POST /api/v1/search"):
            await mem.search(tenant="acme-eu", query="revenue", caller_principals=frozenset())


@pytest.mark.asyncio
async def test_search_raw_scopes_the_query_to_the_corpus_dataset() -> None:
    fake = FakeCognee()
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/search":
            bodies.append(json.loads(request.content))
        return fake.handle(request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        mem = CogneeEnterpriseMemory("http://cognee", client=client)
        out = await mem.search_raw(tenant="acme-eu", corpus="objects", query="revenue?")

    assert out == {"result": "an answer"}
    assert bodies[0]["datasets"] == [dataset_name("acme-eu", "objects")]
