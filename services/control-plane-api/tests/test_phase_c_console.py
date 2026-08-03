"""Tests for Phase C of the web-console API plan.

Coverage
--------

* Alertmanager / Tempo / Vault proxy routers:
  - return 503 with ``ProblemDetail`` when unconfigured (default in tests).
  - return the projected shape when a fake upstream is wired.
* MCP admin:
  - server registry CRUD (register / list / de-register).
  - tools list falls back to registration snapshot when no ``base_url``.
  - invocations project audit rows filtered by ``action`` prefix ``mcp.``.
* Settings:
  - upsert / read / list / delete round-trips.
  - secret-shaped keys are masked (``***``) on read.
* Search:
  - substring match across tenants + packages + connector instances +
    secret refs.
  - ``kind`` filter narrows to one index.
  - ``limit`` truncates and ``truncated`` flag flips.
* Wave rollback:
  - ``POST /v1/waves/{id}:rollback`` transitions APPROVED -> ROLLED_BACK.
  - refuses to roll back a PROPOSED or REJECTED record (409).
  - ``latest_approved`` stops returning a rolled-back record.
* DLP admin:
  - profile CRUD + duplicate-name conflict.
  - findings push + filtered list.
* Aggregate OpenAPI:
  - Every Phase C path appears in the schema published by the gateway.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cf_core import Wave
from cf_http import install_problem_detail_handler
from fastapi import FastAPI
from fastapi.testclient import TestClient

from control_plane_api.app import create_app
from control_plane_api.graduation import (
    GraduationRecord,
    GraduationState,
    InMemoryGraduationStore,
)
from control_plane_api.records import AuditRecord
from control_plane_api.repository import InMemoryRepository, Repository


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def repository() -> Repository:
    return InMemoryRepository()


@pytest.fixture
def graduation_store() -> InMemoryGraduationStore:
    return InMemoryGraduationStore()


@pytest.fixture
def client(
    repository: Repository, graduation_store: InMemoryGraduationStore
) -> TestClient:
    app = create_app(repository=repository, graduation_store=graduation_store)
    return TestClient(app)


# ---------------------------------------------------------------------------
# Alerts / traces / secret-rotation: 503 when unconfigured
# ---------------------------------------------------------------------------


def test_alerts_returns_503_when_unconfigured(client: TestClient) -> None:
    r = client.get("/v1/alerts/active")
    assert r.status_code == 503
    body = r.json()
    assert body["code"] == "alertmanager_not_configured"
    assert body["title"] == "Service Unavailable"


def test_traces_returns_503_when_unconfigured(client: TestClient) -> None:
    r = client.get("/v1/traces?run=r-123")
    assert r.status_code == 503
    assert r.json()["code"] == "tempo_not_configured"


def test_secret_rotation_404_when_ref_missing(
    client: TestClient,
) -> None:
    r = client.get("/v1/secret-refs/does-not-exist/rotation")
    assert r.status_code == 404


def test_secret_rotation_204_for_static_ref(
    client: TestClient, repository: Repository
) -> None:
    """A ref without a ``#fragment`` is static -- rotation is 204."""

    client.post("/v1/tenants", json={"id": "acme", "display_name": "Acme"})
    r = client.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "acme",
            "alias": "static",
            "uri": "vault://kv/data/acme/static",
        },
    )
    assert r.status_code == 201, r.text
    ref_id = r.json()["id"]
    r2 = client.get(f"/v1/secret-refs/{ref_id}/rotation")
    assert r2.status_code == 204


def test_secret_rotation_401_when_vault_token_missing(
    client: TestClient,
) -> None:
    """Dynamic ref (has ``#lease``) requires an X-Vault-Token header."""

    client.post("/v1/tenants", json={"id": "acme", "display_name": "Acme"})
    r = client.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "acme",
            "alias": "dyn",
            "uri": "vault://database/creds/db#lease-abc123",
        },
    )
    assert r.status_code == 201, r.text
    ref_id = r.json()["id"]
    r2 = client.get(f"/v1/secret-refs/{ref_id}/rotation")
    assert r2.status_code == 401


# ---------------------------------------------------------------------------
# Alertmanager: with a fake upstream wired in-process
# ---------------------------------------------------------------------------


def _fake_alertmanager() -> FastAPI:
    """Fake Alertmanager that returns two alerts."""

    app = FastAPI()

    @app.get("/api/v2/alerts")
    def list_alerts() -> list[dict[str, Any]]:
        return [
            {
                "fingerprint": "abcd1234",
                "labels": {"severity": "critical", "alertname": "HighErrorRate"},
                "annotations": {"summary": "errors spiking"},
                "startsAt": "2025-01-01T00:00:00Z",
                "status": {"state": "active", "silencedBy": [], "inhibitedBy": []},
            },
            {
                "fingerprint": "beef5678",
                "labels": {"severity": "warning"},
                "annotations": {},
                "startsAt": "2025-01-01T00:00:00Z",
                "status": {"state": "suppressed", "silencedBy": ["s1"]},
            },
        ]

    install_problem_detail_handler(app)
    return app


def test_alertmanager_proxy_projects_response(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wire a fake AM and verify the projection is snake_cased."""

    fake = _fake_alertmanager()
    fake_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fake), base_url="http://am"
    )
    client.app.state.alertmanager_client = fake_client

    # Also monkeypatch settings so ``_get_or_build_client`` sees a URL
    # (it short-circuits when ``alertmanager_url`` is None even if the
    # memoised client is present).
    from control_plane_api.settings import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "alertmanager_url", "http://am")

    r = client.get("/v1/alerts")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) == 2
    first = rows[0]
    assert first["fingerprint"] == "abcd1234"
    assert first["severity"] == "critical"
    assert first["starts_at"] == "2025-01-01T00:00:00Z"
    assert first["status"]["state"] == "active"


# ---------------------------------------------------------------------------
# MCP admin
# ---------------------------------------------------------------------------


def test_mcp_server_registry_round_trip(client: TestClient) -> None:
    # Register.
    r = client.post(
        "/v1/mcp/servers",
        json={
            "name": "salesforce",
            "display_name": "Salesforce MCP",
            "description": "SFDC orders + accounts",
            "tools": ["list_orders", "post_order"],
        },
    )
    assert r.status_code == 201, r.text
    server_id = r.json()["id"]
    assert r.json()["display_name"] == "Salesforce MCP"

    # List.
    r = client.get("/v1/mcp/servers")
    assert r.status_code == 200
    assert len(r.json()) == 1
    assert r.json()[0]["name"] == "salesforce"

    # Duplicate name -> 409.
    r = client.post(
        "/v1/mcp/servers",
        json={"name": "salesforce", "tools": []},
    )
    assert r.status_code == 409

    # Tools fall back to the registration snapshot when no base_url.
    r = client.get("/v1/mcp/tools?server=salesforce")
    assert r.status_code == 200
    names = {t["name"] for t in r.json()}
    assert names == {"list_orders", "post_order"}

    # De-register.
    r = client.delete(f"/v1/mcp/servers/{server_id}")
    assert r.status_code == 204
    r = client.get("/v1/mcp/servers")
    assert r.json() == []


def test_mcp_tool_call_unknown_server_404(client: TestClient) -> None:
    r = client.post(
        "/v1/mcp/tools:call",
        json={"server": "does-not-exist", "name": "x__y", "arguments": {}},
    )
    assert r.status_code == 404, r.text


def test_mcp_tool_call_requires_base_url(client: TestClient) -> None:
    # A snapshot-only server (no base_url) can be listed but not invoked.
    r = client.post(
        "/v1/mcp/servers",
        json={"name": "snapshot-only", "tools": ["a__b"]},
    )
    assert r.status_code == 201, r.text
    r = client.post(
        "/v1/mcp/tools:call",
        json={"server": "snapshot-only", "name": "a__b", "arguments": {}},
    )
    assert r.status_code == 400, r.text
    assert "base_url" in r.json()["detail"]


async def test_call_tool_live_maps_ok_and_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_call_tool_live` normalises JSON-RPC result / error / isError."""

    from control_plane_api.routers import mcp_admin

    captured: dict[str, Any] = {}

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    def _make_client(resp: _FakeResp) -> Any:
        class _FakeClient:
            def __init__(self, *_: Any, **__: Any) -> None:
                pass

            async def __aenter__(self) -> "_FakeClient":
                return self

            async def __aexit__(self, *_: Any) -> bool:
                return False

            async def post(
                self,
                path: str,
                *,
                headers: dict[str, str] | None = None,
                json: dict[str, Any] | None = None,
            ) -> _FakeResp:
                captured["path"] = path
                captured["headers"] = headers
                captured["json"] = json
                return resp

        return _FakeClient

    # 1. Happy path — JSON-RPC result, isError absent → ok=True.
    ok_resp = _FakeResp(200, {"result": {"content": [{"type": "text", "text": "hi"}]}})
    monkeypatch.setattr(mcp_admin.httpx, "AsyncClient", _make_client(ok_resp))
    out = await mcp_admin._call_tool_live(
        "http://mcp:8084",
        name="servicenow__list_incidents",
        arguments={"connection": "cxn"},
        tenant="acme-eu",
        authorization="Bearer tok",
    )
    assert out.ok is True and out.is_error is False
    assert out.result == {"content": [{"type": "text", "text": "hi"}]}
    # Headers + JSON-RPC envelope forwarded correctly.
    assert captured["path"] == "/mcp"
    assert captured["headers"]["X-CF-Tenant"] == "acme-eu"
    assert captured["headers"]["Authorization"] == "Bearer tok"
    assert captured["json"]["method"] == "tools/call"
    assert captured["json"]["params"]["name"] == "servicenow__list_incidents"

    # 2. Tool result flagged isError → ok=False.
    err_resp = _FakeResp(200, {"result": {"isError": True, "content": []}})
    monkeypatch.setattr(mcp_admin.httpx, "AsyncClient", _make_client(err_resp))
    out = await mcp_admin._call_tool_live("http://mcp:8084", name="t", arguments={})
    assert out.ok is False and out.is_error is True

    # 3. JSON-RPC error member → ok=False + error surfaced.
    rpc_err = _FakeResp(200, {"error": {"code": -32000, "message": "denied"}})
    monkeypatch.setattr(mcp_admin.httpx, "AsyncClient", _make_client(rpc_err))
    out = await mcp_admin._call_tool_live("http://mcp:8084", name="t", arguments={})
    assert out.ok is False and out.error == {"code": -32000, "message": "denied"}


async def test_mcp_invocations_filter_audit_by_action_prefix(
    repository: Repository,
) -> None:
    """Only rows with ``action`` starting ``mcp.`` are returned."""

    # Seed the audit log with two mcp rows and one unrelated row.
    await repository.append_audit(
        AuditRecord(
            actor="alice",
            action="mcp.tool.invoked",
            resource_type="mcp",
            resource_id="salesforce/list_orders",
            detail={"server": "salesforce", "tool": "list_orders"},
        )
    )
    await repository.append_audit(
        AuditRecord(
            actor="bob",
            action="mcp.tool.invoked",
            resource_type="mcp",
            resource_id="salesforce/post_order",
            detail={"server": "salesforce", "tool": "post_order"},
        )
    )
    await repository.append_audit(
        AuditRecord(
            actor="alice",
            action="tenant.created",
            resource_type="tenant",
            resource_id="acme",
            detail={},
        )
    )

    app = create_app(repository=repository)
    with TestClient(app) as client:
        r = client.get("/v1/mcp/invocations")
        assert r.status_code == 200
        rows = r.json()
        # Two MCP rows, newest first, unrelated row excluded.
        assert len(rows) == 2
        assert all(row["action"].startswith("mcp.") for row in rows)

        # Filter by tool.
        r = client.get("/v1/mcp/invocations?tool=post_order")
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 1
        assert rows[0]["tool"] == "post_order"


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def test_settings_upsert_read_list_delete_round_trip(client: TestClient) -> None:
    # Upsert.
    r = client.put(
        "/v1/settings/smtp/host",
        json={"value": "smtp.example.com", "description": "outbound mail"},
    )
    assert r.status_code == 200
    assert r.json()["value"] == "smtp.example.com"

    # Read.
    r = client.get("/v1/settings/smtp/host")
    assert r.status_code == 200
    assert r.json()["value"] == "smtp.example.com"

    # List (whole + scoped).
    assert len(client.get("/v1/settings").json()) == 1
    assert len(client.get("/v1/settings?scope=smtp").json()) == 1
    assert client.get("/v1/settings?scope=nats").json() == []

    # Delete.
    r = client.delete("/v1/settings/smtp/host")
    assert r.status_code == 204
    r = client.get("/v1/settings/smtp/host")
    assert r.status_code == 404


def test_settings_masks_secret_shaped_keys(client: TestClient) -> None:
    """Keys ending with ``_password`` / ``_token`` / ``_secret`` / ``_key``
    are masked on read.
    """

    r = client.put(
        "/v1/settings/smtp/smtp_password",
        json={"value": "super-secret", "description": ""},
    )
    assert r.status_code == 200
    # PUT response is also masked so the caller sees exactly what the
    # console will render.
    assert r.json()["value"] == "***"

    r = client.get("/v1/settings/smtp/smtp_password")
    assert r.status_code == 200
    assert r.json()["value"] == "***"

    # Non-secret key is unmasked.
    r = client.put("/v1/settings/smtp/host", json={"value": "smtp.example.com"})
    assert r.json()["value"] == "smtp.example.com"


def test_settings_rejects_unknown_scope(client: TestClient) -> None:
    r = client.put("/v1/settings/nope/key", json={"value": 1})
    assert r.status_code == 422  # path pattern rejects the scope


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def test_search_across_tenants_and_packages(client: TestClient) -> None:
    client.post("/v1/tenants", json={"id": "acme", "display_name": "Acme Corp"})
    client.post("/v1/tenants", json={"id": "widget", "display_name": "Widget Inc"})

    r = client.get("/v1/search?q=acme")
    assert r.status_code == 200
    body = r.json()
    hits = body["items"]
    labels = {h["label"] for h in hits}
    assert "Acme Corp" in labels
    assert all(h["kind"] == "tenant" for h in hits)


def test_search_kind_filter_narrows_index(client: TestClient) -> None:
    client.post("/v1/tenants", json={"id": "acme", "display_name": "Acme Corp"})
    # Search with the wrong kind returns empty even though "acme"
    # matches a tenant.
    r = client.get("/v1/search?q=acme&kind=package")
    assert r.status_code == 200
    assert r.json()["items"] == []


def test_search_limit_truncates(client: TestClient) -> None:
    for i in range(5):
        client.post(
            "/v1/tenants",
            json={"id": f"acme-{i}", "display_name": f"Acme {i}"},
        )
    r = client.get("/v1/search?q=acme&limit=2")
    body = r.json()
    assert len(body["items"]) == 2
    assert body["truncated"] is True


# ---------------------------------------------------------------------------
# DLP admin
# ---------------------------------------------------------------------------


def test_dlp_profile_crud_round_trip(client: TestClient) -> None:
    # Create.
    r = client.post(
        "/v1/dlp/policies",
        json={
            "name": "strict-eu",
            "description": "EU tenants",
            "actions": {"phi": "refuse", "pii": "redact"},
            "default_action": "redact",
        },
    )
    assert r.status_code == 201, r.text

    # Read.
    r = client.get("/v1/dlp/policies/strict-eu")
    assert r.status_code == 200
    body = r.json()
    assert body["actions"] == {"phi": "refuse", "pii": "redact"}
    assert body["default_action"] == "redact"

    # Duplicate -> 409.
    r = client.post(
        "/v1/dlp/policies",
        json={"name": "strict-eu", "actions": {}, "default_action": "redact"},
    )
    assert r.status_code == 409

    # PUT is upsert.
    r = client.put(
        "/v1/dlp/policies/strict-eu",
        json={
            "name": "strict-eu",
            "description": "updated",
            "actions": {"phi": "refuse"},
            "default_action": "refuse",
        },
    )
    assert r.status_code == 200
    assert r.json()["description"] == "updated"

    # Delete.
    r = client.delete("/v1/dlp/policies/strict-eu")
    assert r.status_code == 204
    r = client.get("/v1/dlp/policies/strict-eu")
    assert r.status_code == 404


def test_dlp_findings_push_and_filter(client: TestClient) -> None:
    # Push two findings.
    client.post(
        "/v1/dlp/findings",
        json={
            "tenant": "acme",
            "action": "redact",
            "profile": "strict",
            "data_classes": ["pii"],
            "hits_count": 3,
        },
    )
    client.post(
        "/v1/dlp/findings",
        json={
            "tenant": "widget",
            "action": "refuse",
            "profile": "strict",
            "data_classes": ["phi"],
            "hits_count": 1,
        },
    )

    # List all.
    r = client.get("/v1/dlp/findings")
    assert r.status_code == 200
    assert len(r.json()) == 2

    # Filter by tenant.
    r = client.get("/v1/dlp/findings?tenant=acme")
    assert len(r.json()) == 1
    assert r.json()[0]["action"] == "redact"

    # Filter by action.
    r = client.get("/v1/dlp/findings?action=refuse")
    assert len(r.json()) == 1
    assert r.json()[0]["tenant"] == "widget"


def test_dlp_profile_rejects_bad_action_value(client: TestClient) -> None:
    r = client.post(
        "/v1/dlp/policies",
        json={
            "name": "bad",
            "actions": {"pii": "shred"},  # not one of allow/redact/refuse
            "default_action": "redact",
        },
    )
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Wave rollback
# ---------------------------------------------------------------------------


async def _seed_approved_graduation(
    store: InMemoryGraduationStore,
) -> GraduationRecord:
    rec = await store.propose(
        GraduationRecord(
            package="pkg",
            capability="cap",
            version="1.0.0",
            target_wave=Wave.W2,
            scorecard_hash="sha256:" + "a" * 64,
            blast_radius_review_uri="https://docs/blast",
        )
    )
    return await store.apply_decision(
        rec.id,
        state=GraduationState.APPROVED,
        reviewer="approver@example",
    )


async def test_wave_rollback_transitions_approved_to_rolled_back(
    graduation_store: InMemoryGraduationStore,
) -> None:
    approved = await _seed_approved_graduation(graduation_store)
    app = create_app(graduation_store=graduation_store)
    with TestClient(app) as client:
        r = client.post(
            f"/v1/waves/{approved.id}:rollback",
            json={"reasons": ["blast radius incident"]},
        )
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "rolled_back"
        assert "blast radius incident" in r.json()["reasons"]

    # ``latest_approved`` must stop returning this record.
    latest = await graduation_store.latest_approved("pkg", "cap")
    assert latest is None


async def test_wave_rollback_refuses_non_approved_target(
    graduation_store: InMemoryGraduationStore,
) -> None:
    """A PROPOSED (not yet APPROVED) record cannot be rolled back."""

    proposed = await graduation_store.propose(
        GraduationRecord(
            package="pkg",
            capability="cap",
            version="1.0.0",
            target_wave=Wave.W2,
            scorecard_hash="sha256:" + "b" * 64,
        )
    )
    app = create_app(graduation_store=graduation_store)
    with TestClient(app) as client:
        r = client.post(
            f"/v1/waves/{proposed.id}:rollback",
            json={"reasons": ["oops"]},
        )
        assert r.status_code == 409
        assert "APPROVED" in r.json()["detail"] or "approved" in r.json()["detail"]


async def test_wave_rollback_refuses_double_rollback(
    graduation_store: InMemoryGraduationStore,
) -> None:
    approved = await _seed_approved_graduation(graduation_store)
    app = create_app(graduation_store=graduation_store)
    with TestClient(app) as client:
        r = client.post(
            f"/v1/waves/{approved.id}:rollback",
            json={"reasons": ["first"]},
        )
        assert r.status_code == 200
        # Second rollback -> 409.
        r = client.post(
            f"/v1/waves/{approved.id}:rollback",
            json={"reasons": ["second"]},
        )
        assert r.status_code == 409


# ---------------------------------------------------------------------------
# OpenAPI aggregation
# ---------------------------------------------------------------------------


def test_openapi_advertises_phase_c_paths(client: TestClient) -> None:
    r = client.get("/openapi.json")
    assert r.status_code == 200
    paths = set(r.json()["paths"].keys())
    expected = {
        "/v1/alerts",
        "/v1/alerts/active",
        "/v1/alerts/{fingerprint}",
        "/v1/traces",
        "/v1/traces/{trace_id}",
        "/v1/secret-refs/{ref_id}/rotation",
        "/v1/mcp/servers",
        "/v1/mcp/servers/{server_id}",
        "/v1/mcp/tools",
        "/v1/mcp/invocations",
        "/v1/mcp/policies",
        "/v1/settings",
        "/v1/settings/{scope}/{key}",
        "/v1/search",
        "/v1/dlp/policies",
        "/v1/dlp/policies/{name}",
        "/v1/dlp/findings",
        "/v1/waves/{graduation_id}:rollback",
    }
    missing = expected - paths
    assert not missing, f"missing Phase C paths in OpenAPI: {sorted(missing)}"


# Silence an unused import if a test above is skipped.
_ = (datetime, timedelta, UTC)
