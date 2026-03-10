"""
Unit tests for Admin API endpoints.
"""

import pytest
from unittest.mock import patch, MagicMock, AsyncMock
from fastapi.testclient import TestClient

from reinvention_ai_connectors.main import app
from reinvention_ai_connectors.schemas.admin import TenantAllowlist, AllowlistItem
from reinvention_ai_connectors.services.auth_service import get_current_tenant, require_admin_role


async def mock_get_current_tenant():
    return "tenant-admin"


async def mock_require_admin_role():
    return None


def _override_deps():
    app.dependency_overrides[get_current_tenant] = mock_get_current_tenant
    app.dependency_overrides[require_admin_role] = mock_require_admin_role


class TestAdminAllowlistAPI:
    """Tests for GET/PUT /v1/tenants/{tenant_id}/connectorPolicy."""

    def test_get_tenant_allowlist_returns_200_when_found(self):
        """When allowlist exists, API returns 200."""
        allowlist = TenantAllowlist(
            tenant_id="tenant-1",
            allowlist=[
                AllowlistItem(connector_id="conn-1", connector_version="1.0", operations=["op1"]),
            ],
        )
        mock_admin_svc = MagicMock()
        mock_admin_svc.get_tenant_allowlist = AsyncMock(return_value=allowlist)

        with patch("reinvention_ai_connectors.api_endpoints.admin.AdminService", return_value=mock_admin_svc):
            try:
                _override_deps()
                client = TestClient(app)
                response = client.get("/v1/tenants/tenant-1/connectorPolicy")
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 200
        data = response.json()
        assert data["tenant_id"] == "tenant-1"
        assert len(data["allowlist"]) == 1
        assert data["allowlist"][0]["connector_id"] == "conn-1"

    def test_get_tenant_allowlist_returns_404_when_not_found(self):
        """When allowlist does not exist, API returns 404."""
        mock_admin_svc = MagicMock()
        mock_admin_svc.get_tenant_allowlist = AsyncMock(return_value=None)

        with patch("reinvention_ai_connectors.api_endpoints.admin.AdminService", return_value=mock_admin_svc):
            try:
                _override_deps()
                client = TestClient(app)
                response = client.get("/v1/tenants/tenant-1/connectorPolicy")
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 404
        assert "not found" in response.json().get("detail", "").lower()

    def test_update_tenant_allowlist_returns_200(self):
        """When update succeeds, API returns 200 and updated allowlist."""
        payload = {
            "tenant_id": "tenant-1",
            "allowlist": [
                {"connector_id": "conn-1", "connector_version": "1.0", "operations": ["op1"]},
            ],
        }
        updated = TenantAllowlist(**payload)
        mock_admin_svc = MagicMock()
        mock_admin_svc.update_tenant_allowlist = AsyncMock(return_value=updated)

        with patch("reinvention_ai_connectors.api_endpoints.admin.AdminService", return_value=mock_admin_svc):
            try:
                _override_deps()
                client = TestClient(app)
                response = client.put("/v1/tenants/tenant-1/connectorPolicy", json=payload)
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 200
        data = response.json()
        assert data["tenant_id"] == "tenant-1"
        assert len(data["allowlist"]) == 1
