"""ASGI-level tests for :class:`cf_dlp.DlpMiddleware`."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cf_dlp import (
    PROFILE_PERMISSIVE,
    PROFILE_STRICT,
    DlpProfile,
    RegexScanner,
    install_dlp_middleware,
)


def _make_app(*, tenant_profile: dict[str, DlpProfile] | None = None) -> FastAPI:
    app = FastAPI()

    @app.get("/clean")
    def clean() -> dict[str, str]:
        return {"greeting": "hello"}

    @app.get("/pii")
    def pii() -> dict[str, str]:
        return {"greeting": "email jane@example.com"}

    @app.get("/phi")
    def phi() -> dict[str, str]:
        return {"note": "patient MRN: 1234567"}

    @app.get("/nested")
    def nested() -> dict[str, object]:
        return {
            "user": {"contact": "email jane@example.com"},
            "tags": ["safe", "email jane@example.com"],
            "extra": None,
            "count": 3,
        }

    @app.get("/binary")
    def binary() -> bytes:
        from fastapi import Response
        return Response(content=b"\x00\x01raw", media_type="application/octet-stream")

    def profile_for(tenant: str | None) -> DlpProfile:
        if tenant_profile and tenant in tenant_profile:
            return tenant_profile[tenant]
        return PROFILE_STRICT

    install_dlp_middleware(
        app,
        scanner=RegexScanner(),
        profile_for=profile_for,
    )
    return app


def test_clean_response_passes_through() -> None:
    client = TestClient(_make_app())
    r = client.get("/clean")
    assert r.status_code == 200
    assert r.json() == {"greeting": "hello"}


def test_pii_response_is_redacted() -> None:
    client = TestClient(_make_app())
    r = client.get("/pii")
    assert r.status_code == 200
    body = r.json()
    assert "jane@example.com" not in body["greeting"]
    assert "[EMAIL]" in body["greeting"]


def test_phi_response_is_refused_with_403() -> None:
    client = TestClient(_make_app())
    r = client.get("/phi")
    assert r.status_code == 403
    body = r.json()
    assert body["detail"] == "response refused by DLP policy"
    assert "phi" in body["dlp_reason"]


def test_nested_json_is_redacted_field_by_field() -> None:
    client = TestClient(_make_app())
    r = client.get("/nested")
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["contact"] == "email [EMAIL]"
    assert body["tags"] == ["safe", "email [EMAIL]"]
    assert body["extra"] is None
    assert body["count"] == 3


def test_permissive_tenant_never_refuses() -> None:
    client = TestClient(
        _make_app(tenant_profile={"dev": PROFILE_PERMISSIVE})
    )
    r = client.get("/phi", headers={"X-CF-Tenant": "dev"})
    # Permissive: even PHI is redacted, not refused.
    assert r.status_code == 200
    body = r.json()
    assert "MRN" not in body["note"] or "[MRN]" in body["note"]


def test_missing_tenant_header_falls_back_to_default_profile() -> None:
    client = TestClient(_make_app())
    r = client.get("/pii")  # no header
    assert r.status_code == 200
    assert "[EMAIL]" in r.json()["greeting"]


def test_non_json_response_is_passed_through() -> None:
    client = TestClient(_make_app())
    r = client.get("/binary")
    assert r.status_code == 200
    assert r.content == b"\x00\x01raw"
