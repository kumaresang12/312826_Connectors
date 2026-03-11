"""
Unit tests for admin schemas
"""

import pytest
from pydantic import ValidationError

from reinvention_ai_connectors.schemas.admin import AllowlistItem, TenantAllowlist


def test_allowlist_item_creation():
    """Test AllowlistItem can be created"""
    item = AllowlistItem(
        connector_id="test-connector",
        connector_version="1.0.0",
        operations=["read", "write"]
    )
    
    assert item.connector_id == "test-connector"
    assert item.connector_version == "1.0.0"
    assert len(item.operations) == 2


def test_allowlist_item_without_version():
    """Test AllowlistItem without version"""
    item = AllowlistItem(connector_id="test-connector")
    
    assert item.connector_id == "test-connector"
    assert item.connector_version is None
    assert item.operations is None


def test_allowlist_item_with_restrictions():
    """Test AllowlistItem with restrictions"""
    item = AllowlistItem(
        connector_id="test-connector",
        restrictions={"max_rate": 100, "regions": ["us-east-1"]}
    )
    
    assert item.restrictions is not None
    assert item.restrictions["max_rate"] == 100


def test_tenant_allowlist_creation():
    """Test TenantAllowlist can be created"""
    allowlist = TenantAllowlist(
        tenant_id="tenant-1",
        allowlist=[
            AllowlistItem(connector_id="conn-1"),
            AllowlistItem(connector_id="conn-2", operations=["read"])
        ]
    )
    
    assert allowlist.tenant_id == "tenant-1"
    assert len(allowlist.allowlist) == 2


def test_tenant_allowlist_empty():
    """Test TenantAllowlist with empty allowlist"""
    allowlist = TenantAllowlist(tenant_id="tenant-1")
    
    assert allowlist.tenant_id == "tenant-1"
    assert allowlist.allowlist == []


def test_tenant_allowlist_default_factory():
    """Test TenantAllowlist default factory for allowlist"""
    allowlist = TenantAllowlist(tenant_id="tenant-1")
    
    # Should have empty list, not None
    assert isinstance(allowlist.allowlist, list)
    assert len(allowlist.allowlist) == 0


def test_allowlist_item_json_serialization():
    """Test AllowlistItem can be serialized to JSON"""
    item = AllowlistItem(
        connector_id="test-connector",
        connector_version="1.0.0",
        operations=["read"]
    )
    
    json_data = item.model_dump()
    
    assert json_data["connector_id"] == "test-connector"
    assert json_data["connector_version"] == "1.0.0"
    assert "read" in json_data["operations"]


def test_tenant_allowlist_json_serialization():
    """Test TenantAllowlist can be serialized to JSON"""
    allowlist = TenantAllowlist(
        tenant_id="tenant-1",
        allowlist=[AllowlistItem(connector_id="conn-1")]
    )
    
    json_data = allowlist.model_dump()
    
    assert json_data["tenant_id"] == "tenant-1"
    assert len(json_data["allowlist"]) == 1
    assert json_data["allowlist"][0]["connector_id"] == "conn-1"


def test_tenant_allowlist_requires_tenant_id():
    """Test TenantAllowlist requires tenant_id"""
    with pytest.raises(ValidationError):
        TenantAllowlist(allowlist=[])


def test_allowlist_item_requires_connector_id():
    """Test AllowlistItem requires connector_id"""
    with pytest.raises(ValidationError):
        AllowlistItem()
