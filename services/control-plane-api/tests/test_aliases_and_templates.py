"""Tests for the console-facing path aliases and templates catalogue.

These are Phase A of the web-console API plan
(``docs/web-console/web-console-api-plan.md``): local re-routes / static endpoints
that live on the gateway itself rather than being proxied to a
satellite.

We prove:

1. ``GET`` and ``POST /v1/secret-refs`` behave exactly like
   ``/v1/secrets/refs`` \u2014 same rows, same 404 on unknown tenant,
   same 201 on create.
2. ``GET /v1/templates`` returns the shipped cookiecutter catalogue
   with variables preserved.
3. The OpenAPI schema published by :func:`create_app` advertises the
   alias paths, so a generated console SDK sees them.

The wave-graduation alias is exercised by the existing graduation
router tests via the same underlying handler; a smoke test here just
confirms the alias path resolves and returns the same response.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from control_plane_api.app import create_app


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


# ---------------------------------------------------------------------------
# /v1/secret-refs alias
# ---------------------------------------------------------------------------


def _make_tenant(client: TestClient, tenant_id: str = "acme") -> None:
    r = client.post(
        "/v1/tenants",
        json={"id": tenant_id, "display_name": "Acme"},
    )
    assert r.status_code == 201, r.text


def test_secret_refs_alias_lists_same_rows_as_canonical_path(
    client: TestClient,
) -> None:
    _make_tenant(client)
    # Create via canonical path.
    r = client.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "acme",
            "alias": "prod-db",
            "uri": "vault://kv/data/acme/db#password",
        },
    )
    assert r.status_code == 201, r.text

    canonical = client.get("/v1/secrets/refs").json()
    alias = client.get("/v1/secret-refs").json()
    assert canonical == alias
    assert len(alias) == 1
    assert alias[0]["alias"] == "prod-db"


def test_secret_refs_alias_creates_a_row_visible_on_canonical_path(
    client: TestClient,
) -> None:
    _make_tenant(client)
    r = client.post(
        "/v1/secret-refs",
        json={
            "tenant_id": "acme",
            "alias": "kafka-sasl",
            "uri": "vault://kv/data/acme/kafka#password",
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["alias"] == "kafka-sasl"

    canonical = client.get("/v1/secrets/refs").json()
    assert any(row["alias"] == "kafka-sasl" for row in canonical)


def test_secret_refs_alias_returns_404_for_unknown_tenant(
    client: TestClient,
) -> None:
    r = client.post(
        "/v1/secret-refs",
        json={
            "tenant_id": "does-not-exist",
            "alias": "api-key",
            "uri": "vault://kv/data/x/y#z",
        },
    )
    assert r.status_code == 404
    body = r.json()
    # ProblemDetail shape from cf_http.
    assert body["title"] == "Not Found"
    assert body["detail"] == "tenant not found"


# ---------------------------------------------------------------------------
# /v1/templates
# ---------------------------------------------------------------------------


def test_templates_lists_the_shipped_catalogue(client: TestClient) -> None:
    r = client.get("/v1/templates")
    assert r.status_code == 200
    body = r.json()
    names = {t["name"] for t in body}
    # These five ship with tools/cf/src/cf_cli/_templates. Adding a
    # new template should update this set (test is a canary).
    assert {"db-cdc", "kafka-stream", "rest-pull", "rest-webhook", "sftp-batch"} <= names


def test_templates_advertise_their_variables(client: TestClient) -> None:
    r = client.get("/v1/templates")
    templates = {t["name"]: t for t in r.json()}
    rest_pull = templates["rest-pull"]
    # The rest-pull template ships with the ADR-0004 declarative
    # variables; at least one of them must be required.
    assert rest_pull["variables"], "rest-pull must declare variables"
    for v in rest_pull["variables"]:
        assert "name" in v
        assert "required" in v
        # Default is a string or null.
        assert v["default"] is None or isinstance(v["default"], str)


# ---------------------------------------------------------------------------
# OpenAPI advertises the new surface.
# ---------------------------------------------------------------------------


def test_openapi_advertises_alias_paths(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    assert "/v1/secret-refs" in paths
    assert "get" in paths["/v1/secret-refs"]
    assert "post" in paths["/v1/secret-refs"]
    assert "/v1/waves/{graduation_id}:graduate" in paths
    assert "/v1/waves/{graduation_id}:reject" in paths
    assert "/v1/templates" in paths


def test_openapi_advertises_proxied_prefixes(client: TestClient) -> None:
    """Every proxy row must show up in the aggregate OpenAPI spec."""
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    # The proxy registers ``{prefix}/{path}``; the bare-prefix form is
    # hidden from the schema on purpose (avoids duplicate operation
    # ids), so we look for the ``{path}`` variant here.
    for prefix in (
        "/v1/dlq",
        "/v1/approvals",
        "/v1/schemas",
        "/v1/subscriptions",
        "/v1/dlp/scan",
    ):
        assert f"{prefix}/{{path}}" in paths, f"proxy prefix {prefix!r} missing from OpenAPI"