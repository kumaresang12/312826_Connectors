"""
Unit tests for AdminService
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from reinvention_ai_connectors.services.admin_service import AdminService
from reinvention_ai_connectors.schemas.admin import TenantAllowlist, AllowlistItem


@pytest.fixture
def admin_service():
    """Create AdminService instance"""
    return AdminService()


@pytest.mark.asyncio
async def test_get_tenant_allowlist(admin_service):
    """Test getting tenant allowlist"""
    with patch.object(admin_service.admin_db, 'get_tenant_allowlist', new=AsyncMock()) as mock_get:
        mock_get.return_value = TenantAllowlist(tenant_id="tenant-1", allowlist=[AllowlistItem(connector_id="conn-1")])
        
        result = await admin_service.get_tenant_allowlist("tenant-1", "admin-tenant")
        
        assert result.tenant_id == "tenant-1"
        assert len(result.allowlist) == 1
        assert result.allowlist[0].connector_id == "conn-1"
        mock_get.assert_called_once_with("tenant-1")


@pytest.mark.asyncio
async def test_get_tenant_allowlist_empty(admin_service):
    """Test getting empty tenant allowlist"""
    with patch.object(admin_service.admin_db, 'get_tenant_allowlist', new=AsyncMock()) as mock_get:
        mock_get.return_value = TenantAllowlist(tenant_id="tenant-1", allowlist=[])
        
        result = await admin_service.get_tenant_allowlist("tenant-1", "admin-tenant")
        
        assert result.tenant_id == "tenant-1"
        assert result.allowlist == []


@pytest.mark.asyncio
async def test_update_tenant_allowlist(admin_service):
    """Test updating tenant allowlist"""
    allowlist = TenantAllowlist(
        tenant_id="tenant-1",
        allowlist=[AllowlistItem(connector_id="conn-1"), AllowlistItem(connector_id="conn-2")]
    )
    
    with patch.object(admin_service.admin_db, 'update_tenant_allowlist', new=AsyncMock()) as mock_update:
        mock_update.return_value = allowlist
        
        result = await admin_service.update_tenant_allowlist(
            "tenant-1",
            allowlist,
            "admin-tenant"
        )
        
        assert result.tenant_id == "tenant-1"
        assert len(result.allowlist) == 2
        mock_update.assert_called_once_with("tenant-1", allowlist)


@pytest.mark.asyncio
async def test_update_tenant_allowlist_add_connector(admin_service):
    """Test adding connector to allowlist"""
    original = TenantAllowlist(tenant_id="tenant-1", allowlist=[AllowlistItem(connector_id="conn-1")])
    updated = TenantAllowlist(tenant_id="tenant-1", allowlist=[AllowlistItem(connector_id="conn-1"), AllowlistItem(connector_id="conn-2")])
    
    with patch.object(admin_service.admin_db, 'update_tenant_allowlist', new=AsyncMock()) as mock_update:
        mock_update.return_value = updated
        
        result = await admin_service.update_tenant_allowlist(
            "tenant-1",
            updated,
            "admin-tenant"
        )
        
        assert len(result.allowlist) == 2
        assert any(item.connector_id == "conn-2" for item in result.allowlist)


@pytest.mark.asyncio
async def test_update_tenant_allowlist_remove_connector(admin_service):
    """Test removing connector from allowlist"""
    updated = TenantAllowlist(tenant_id="tenant-1", allowlist=[])
    
    with patch.object(admin_service.admin_db, 'update_tenant_allowlist', new=AsyncMock()) as mock_update:
        mock_update.return_value = updated
        
        result = await admin_service.update_tenant_allowlist(
            "tenant-1",
            updated,
            "admin-tenant"
        )
        
        assert result.allowlist == []


def test_admin_service_initialization():
    """Test AdminService can be initialized"""
    service = AdminService()
    assert service is not None
    assert service.admin_db is not None
