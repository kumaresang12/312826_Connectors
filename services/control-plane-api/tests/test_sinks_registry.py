"""Tests for the sink registry (``GET /v1/sinks/types``) — Pipeline plane P0.

Proves the sink-type catalogue described in ``docs/connectors/pipelines.md`` (P0)
and ``docs/connectors/sink.md`` §3–4:

1. The endpoint lists the sink types, including the five available today.
2. Each entry has the ``SinkType`` shape (kind, governed, status, config_schema,
   secret_fields, runtime).
3. ``kind`` / ``status`` query filters narrow the catalogue.
4. Governance invariant: memory/bridge are governed, stream/push are raw.
5. OpenAPI advertises the path for the generated console SDK.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from control_plane_api.app import create_app


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def test_lists_available_sink_types(client: TestClient) -> None:
    r = client.get("/v1/sinks/types")
    assert r.status_code == 200, r.text
    ids = {s["id"] for s in r.json()}
    # The five wired today (sink.md §3). A regression here is a canary.
    assert {
        "cognee",
        "inmemory",
        "event-topic",
        "outbound-webhook",
        "webhook-memory",
    } <= ids


def test_entries_have_the_sink_type_shape(client: TestClient) -> None:
    body = {s["id"]: s for s in client.get("/v1/sinks/types").json()}
    cognee = body["cognee"]
    assert cognee["kind"] == "memory"
    assert cognee["governed"] is True
    assert cognee["status"] == "available"
    assert cognee["runtime"] == "memory_backend"
    assert "api_key" in cognee["secret_fields"]
    # config_schema is a JSON-Schema object requiring the corpus.
    assert cognee["config_schema"]["type"] == "object"
    assert "corpus" in cognee["config_schema"]["required"]


def test_connection_write_is_in_the_palette(client: TestClient) -> None:
    """P6: the canvas builds its sink palette from this endpoint.

    ``connection.write`` used to be accepted by the pipelines router while
    being absent from the catalogue, which made it unreachable from the
    console — a sink you can only configure by hand-writing JSON is not a
    sink the product has.
    """

    body = {s["id"]: s for s in client.get("/v1/sinks/types").json()}
    entry = body["connection.write"]
    assert entry["status"] == "available"
    assert entry["kind"] == "push"
    assert entry["runtime"] == "connection_write"
    required = entry["config_schema"]["required"]
    assert "connection_id" in required
    assert "capability" in required


def test_kind_filter(client: TestClient) -> None:
    r = client.get("/v1/sinks/types", params={"kind": "memory"})
    assert r.status_code == 200
    kinds = {s["kind"] for s in r.json()}
    assert kinds == {"memory"}


def test_status_filter(client: TestClient) -> None:
    r = client.get("/v1/sinks/types", params={"status": "available"})
    assert r.status_code == 200
    statuses = {s["status"] for s in r.json()}
    assert statuses == {"available"}
    # cognee is available; snowflake is planned and must be excluded.
    ids = {s["id"] for s in r.json()}
    assert "cognee" in ids
    assert "snowflake" not in ids


def test_governance_invariant(client: TestClient) -> None:
    for s in client.get("/v1/sinks/types").json():
        if s["kind"] in ("memory", "bridge"):
            assert s["governed"] is True, f"{s['id']} must be governed"
        if s["kind"] in ("stream", "push"):
            assert s["governed"] is False, f"{s['id']} must be raw"


def test_openapi_advertises_the_path(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    assert "/v1/sinks/types" in schema["paths"]
    assert "get" in schema["paths"]["/v1/sinks/types"]
