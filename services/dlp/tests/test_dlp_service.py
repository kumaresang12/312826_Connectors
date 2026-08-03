"""HTTP-level tests for services.dlp."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from cf_dlp import Action, DlpProfile, PROFILE_STRICT
from cf_core.residency import DataClass
from dlp import Settings, create_app


@pytest.fixture()
def client() -> TestClient:
    app = create_app(settings=Settings())
    return TestClient(app)


def test_healthz(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_readyz_lists_profiles(client: TestClient) -> None:
    r = client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready"
    assert body["default_profile"] == "strict"
    assert set(body["profiles"]) >= {"strict", "permissive", "shadow"}


def test_scan_clean_payload_returns_allow(client: TestClient) -> None:
    r = client.post(
        "/v1/scan",
        json={"tenant": "acme", "payload": "hello world"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["action"] == "allow"
    assert body["hits"] == []
    assert body["redacted"] == "hello world"
    assert body["profile_used"] == "strict"


def test_scan_pii_payload_returns_redact(client: TestClient) -> None:
    r = client.post(
        "/v1/scan",
        json={"tenant": "acme", "payload": "email jane@example.com"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["action"] == "redact"
    assert "[EMAIL]" in body["redacted"]
    assert "jane@example.com" not in body["redacted"]
    assert "pii" in body["data_classes"]


def test_scan_phi_payload_returns_refuse(client: TestClient) -> None:
    r = client.post(
        "/v1/scan",
        json={"tenant": "acme", "payload": "MRN: 1234567 hello"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["action"] == "refuse"
    assert body["redacted"] == ""
    assert "phi" in body["data_classes"]


def test_declared_class_forces_refuse_without_hits(client: TestClient) -> None:
    r = client.post(
        "/v1/scan",
        json={
            "tenant": "acme",
            "payload": "opaque blob",
            "declared": ["gxp"],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["action"] == "refuse"
    assert "gxp" in body["data_classes"]


def test_unknown_profile_returns_400(client: TestClient) -> None:
    r = client.post(
        "/v1/scan",
        json={"tenant": "acme", "payload": "x", "profile": "banana"},
    )
    assert r.status_code == 400
    assert "unknown DLP profile" in r.json()["detail"]


def test_require_tenant_rejects_missing_tenant() -> None:
    app = create_app(settings=Settings(require_tenant=True))
    client = TestClient(app)
    r = client.post("/v1/scan", json={"payload": "hi"})
    assert r.status_code == 400
    assert r.json()["detail"] == "tenant is required"


def test_tenant_override_selects_profile() -> None:
    app = create_app(
        settings=Settings(default_profile="strict"),
        tenant_overrides={"dev-tenant": "permissive"},
    )
    client = TestClient(app)
    r = client.post(
        "/v1/scan",
        json={"tenant": "dev-tenant", "payload": "MRN: 1234567"},
    )
    assert r.status_code == 200
    body = r.json()
    # Permissive redacts even PHI rather than refusing.
    assert body["action"] == "redact"
    assert body["profile_used"] == "permissive"


def test_request_profile_beats_tenant_override() -> None:
    app = create_app(
        settings=Settings(default_profile="strict"),
        tenant_overrides={"dev-tenant": "permissive"},
    )
    client = TestClient(app)
    r = client.post(
        "/v1/scan",
        json={
            "tenant": "dev-tenant",
            "payload": "MRN: 1234567",
            "profile": "strict",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["action"] == "refuse"
    assert body["profile_used"] == "strict"


def test_custom_profile_map_is_honoured() -> None:
    custom = DlpProfile(
        name="loose_phi",
        actions={DataClass.PHI: Action.REDACT},
        default=Action.ALLOW,
    )
    app = create_app(
        settings=Settings(default_profile="loose_phi"),
        profiles={"loose_phi": custom},
    )
    client = TestClient(app)
    r = client.post(
        "/v1/scan", json={"tenant": "t", "payload": "MRN: 1234567"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["action"] == "redact"
    assert body["profile_used"] == "loose_phi"


def test_create_app_rejects_default_profile_missing() -> None:
    with pytest.raises(ValueError, match="default_profile"):
        create_app(
            settings=Settings(default_profile="ghost"),
            profiles={"strict": PROFILE_STRICT},
        )
