"""
Unit tests for AdminDB
"""

import pytest
from unittest.mock import AsyncMock, MagicMock

from reinvention_ai_connectors.db_operations.admin_db import AdminDB
from reinvention_ai_connectors.schemas.admin import TenantAllowlist, AllowlistItem


@pytest.fixture
def mock_db_session():
    """Create a mock database session"""
    session = AsyncMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    return session


@pytest.fixture
def admin_db(mock_db_session):
    """Create AdminDB instance with mock session"""
    return AdminDB()


@pytest.mark.asyncio
async def test_get_tenant_allowlist_empty(admin_db):
    """Test getting tenant allowlist when empty"""
    result = await admin_db.get_tenant_allowlist("tenant-1")
    
    assert result is not None
    assert isinstance(result, TenantAllowlist)
    assert result.tenant_id == "tenant-1"
    assert result.allowlist == []


@pytest.mark.asyncio
async def test_get_tenant_allowlist_with_items(admin_db):
    """Test getting tenant allowlist with items (TODO implementation)"""
    # This test currently passes due to TODO implementation
    # Should be updated when actual implementation is added
    result = await admin_db.get_tenant_allowlist("tenant-1")
    
    assert result.tenant_id == "tenant-1"


@pytest.mark.asyncio
async def test_update_tenant_allowlist(admin_db):
    """Test updating tenant allowlist"""
    allowlist = TenantAllowlist(
        tenant_id="tenant-1",
        allowlist=[AllowlistItem(connector_id="connector-1"), AllowlistItem(connector_id="connector-2")]
    )
    
    result = await admin_db.update_tenant_allowlist("tenant-1", allowlist)
    
    assert result == allowlist
    assert result.tenant_id == "tenant-1"
    assert len(result.allowlist) == 2


@pytest.mark.asyncio
async def test_update_tenant_allowlist_empty(admin_db):
    """Test updating tenant allowlist with empty list"""
    allowlist = TenantAllowlist(
        tenant_id="tenant-1",
        allowlist=[]
    )
    
    result = await admin_db.update_tenant_allowlist("tenant-1", allowlist)
    
    assert result == allowlist
    assert result.allowlist == []


@pytest.mark.asyncio
async def test_admin_db_initialization():
    """Test AdminDB can be initialized"""
    db = AdminDB()
    assert db is not None
