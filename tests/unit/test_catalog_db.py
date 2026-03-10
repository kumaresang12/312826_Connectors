"""
Unit tests for CatalogDB
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime

from reinvention_ai_connectors.db_operations.catalog_db import CatalogDB
from reinvention_ai_connectors.schemas.catalog import (
    ConnectorDescriptor,
    OperationDescriptor,
    ConnectorSearchFilters
)
from reinvention_ai_connectors.data_models.catalog_models import (
    Connector,
    Operation,
    TenantAllowlist
)
from reinvention_ai_connectors.data_models.audit_models import InvocationAudit
from reinvention_ai_connectors.data_models.enums import (
    ConnectorStatus,
    ProviderType,
    AuthType,
    PIIHandling,
    OperationType,
    TransportType
)


@pytest.fixture
def mock_db_session():
    """Create a mock database session"""
    session = AsyncMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.execute = AsyncMock()
    return session


@pytest.fixture
def catalog_db(mock_db_session):
    """Create CatalogDB instance with mock session"""
    return CatalogDB(mock_db_session)


@pytest.fixture
def sample_connector_descriptor():
    """Create sample connector descriptor"""
    return ConnectorDescriptor(
        connector_id="test-connector",
        version="1.0.0",
        connector_name="Test Connector",
        connector_type=ProviderType.API,
        transport_type=TransportType.HTTPS,
        provider="test-provider",
        provider_type=ProviderType.API,
        status=ConnectorStatus.ACTIVE,
        regions_supported=["US-EAST"],
        base_url="https://api.test.com",
        auth_type=AuthType.API_KEY,
        auth_config={},
        description="Test connector",
        data_classification_support=["Public", "Internal"],
        pii_handling=PIIHandling.SUPPORTED,
        operations=[
            OperationDescriptor(
                operation_id="test-op",
                operation_name="Test Operation",
                operation_version="1.0.0",
                operation_type=OperationType.READ,
                request_schema={},
                response_schema={},
                description="Test operation description",
                idempotent=True,
                long_running=False,
                timeout_seconds=30,
                filtering_required=False
            )
        ]
    )


@pytest.mark.asyncio
async def test_create_connector_success(catalog_db, mock_db_session, sample_connector_descriptor):
    """Test successful connector creation"""
    # Mock get_connector_by_id_version to return None (no duplicate)
    with patch.object(catalog_db, 'get_connector_by_id_version', new=AsyncMock(return_value=None)):
        result = await catalog_db.create_connector(sample_connector_descriptor, "admin")
        
        assert result is not None
        assert isinstance(result, Connector)
        mock_db_session.add.assert_called()
        mock_db_session.commit.assert_called()


@pytest.mark.asyncio
async def test_create_connector_duplicate(catalog_db, mock_db_session, sample_connector_descriptor):
    """Test connector creation with duplicate ID and version"""
    # Mock get_connector_by_id_version to return existing connector
    existing_connector = Connector(
        connector_id="test-connector",
        version="1.0.0",
        connector_name="Existing"
    )
    mock_result = MagicMock()
    mock_result.scalars = MagicMock(return_value=MagicMock(first=MagicMock(return_value=existing_connector)))
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    with pytest.raises(ValueError, match="already exists"):
        await catalog_db.create_connector(sample_connector_descriptor, "admin")


@pytest.mark.asyncio
async def test_get_connector_by_id_version(catalog_db, mock_db_session):
    """Test retrieving connector by ID and version"""
    mock_connector = Connector(connector_id="test", version="1.0.0")
    mock_result = MagicMock()
    mock_result.scalars = MagicMock(return_value=MagicMock(first=MagicMock(return_value=mock_connector)))
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.get_connector_by_id_version("test", "1.0.0")
    
    assert result is not None
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_search_connectors(catalog_db, mock_db_session):
    """Test searching connectors with filters"""
    mock_result = MagicMock()
    mock_result.scalars = MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    filters = ConnectorSearchFilters(
        status=ConnectorStatus.ACTIVE,
        provider_type=ProviderType.API
    )
    
    result = await catalog_db.search_connectors(filters)
    
    assert isinstance(result, list)
    mock_db_session.execute.assert_called()


@pytest.mark.asyncio
async def test_list_connectors_no_filters(catalog_db, mock_db_session):
    """Test listing connectors without filters"""
    mock_connector = Connector(connector_id="test", version="1.0.0", connector_name="Test")
    mock_result = MagicMock()
    mock_result.scalars = MagicMock(return_value=MagicMock(all=MagicMock(return_value=[mock_connector])))
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.list_connectors()
    
    assert len(result) == 1
    assert result[0].connector_id == "test"
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_list_connectors_with_provider_filter(catalog_db, mock_db_session):
    """Test listing connectors filtered by provider"""
    mock_result = MagicMock()
    mock_result.scalars = MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.list_connectors(provider="test-provider")
    
    assert isinstance(result, list)
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_list_connectors_with_status_filter(catalog_db, mock_db_session):
    """Test listing connectors filtered by status"""
    mock_result = MagicMock()
    mock_result.scalars = MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.list_connectors(status="active")
    
    assert isinstance(result, list)
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_list_connectors_with_pagination(catalog_db, mock_db_session):
    """Test listing connectors with pagination"""
    mock_result = MagicMock()
    mock_result.scalars = MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.list_connectors(limit=10, offset=20)
    
    assert isinstance(result, list)
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_connector_by_id_with_version(catalog_db, mock_db_session):
    """Test get_connector_by_id when version is specified"""
    mock_connector = Connector(connector_id="test", version="1.0.0")
    
    # Mock get_connector_by_id_version
    with patch.object(catalog_db, 'get_connector_by_id_version', new=AsyncMock(return_value=mock_connector)):
        result = await catalog_db.get_connector_by_id("test", "1.0.0")
        
        assert result is not None
        assert result.connector_id == "test"
        assert result.version == "1.0.0"


@pytest.mark.asyncio
async def test_get_connector_by_id_latest_active(catalog_db, mock_db_session):
    """Test get_connector_by_id without version returns latest active"""
    mock_connector = Connector(connector_id="test", version="2.0.0")
    mock_result = MagicMock()
    mock_result.scalar_one_or_none = MagicMock(return_value=mock_connector)
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.get_connector_by_id("test")
    
    assert result is not None
    assert result.connector_id == "test"
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_connector_by_id_not_found(catalog_db, mock_db_session):
    """Test get_connector_by_id when connector doesn't exist"""
    mock_result = MagicMock()
    mock_result.scalar_one_or_none = MagicMock(return_value=None)
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.get_connector_by_id("nonexistent")
    
    assert result is None
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_deprecate_connector_version_success(catalog_db, mock_db_session):
    """Test successful deprecation of connector version"""
    mock_connector = Connector(
        connector_id="test",
        version="1.0.0",
        connector_name="Test",
        status="active"
    )
    retirement_date = datetime(2025, 12, 31)
    
    with patch.object(catalog_db, 'get_connector_by_id_version', new=AsyncMock(return_value=mock_connector)):
        result = await catalog_db.deprecate_connector_version(
            "test", "1.0.0", retirement_date,
            "https://migration.guide", "Outdated", "admin"
        )
        
        assert result is not None
        assert result.status == "deprecated"
        assert result.deprecated_at is not None
        mock_db_session.add.assert_called()
        mock_db_session.commit.assert_called_once()


@pytest.mark.asyncio
async def test_deprecate_connector_version_not_found(catalog_db, mock_db_session):
    """Test deprecating a non-existent connector version"""
    retirement_date = datetime(2025, 12, 31)
    
    with patch.object(catalog_db, 'get_connector_by_id_version', new=AsyncMock(return_value=None)):
        result = await catalog_db.deprecate_connector_version(
            "nonexistent", "1.0.0", retirement_date,
            None, None, "admin"
        )
        
        assert result is None
        mock_db_session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_connector_to_descriptor(catalog_db):
    """Test converting Connector ORM to ConnectorDescriptor"""
    mock_operation = Operation(
        operation_id="test-op",
        operation_name="Test Op",
        operation_version="1.0.0",
        operation_type="read",
        request_schema={},
        response_schema={},
        idempotent=True,
        long_running=False,
        timeout_seconds=30,
        filtering_required=False,
        description="Test operation description"
    )
    
    mock_connector = Connector(
        connector_id="test",
        connector_name="Test Connector",
        version="1.0.0",
        connector_type="api",
        transport_type="https",
        provider="test-provider",
        provider_type="api",
        status="active",
        created_at=datetime.now(),
        regions_supported=["US-EAST"],
        base_url="https://api.test.com",
        auth_type="api_key",
        auth_config={},
        description="Test",
        data_classification_support=["Public"],
        pii_handling="supported"
    )
    mock_connector.operations = [mock_operation]
    
    descriptor = catalog_db.connector_to_descriptor(mock_connector)
    
    assert isinstance(descriptor, ConnectorDescriptor)
    assert descriptor.connector_id == "test"
    assert descriptor.connector_name == "Test Connector"
    assert descriptor.version == "1.0.0"
    assert len(descriptor.operations) == 1
    assert descriptor.operations[0].operation_id == "test-op"


@pytest.mark.asyncio
async def test_get_tenant_quota_found(catalog_db, mock_db_session):
    """Test getting tenant quota when it exists"""
    mock_allowlist = TenantAllowlist(
        tenant_id="tenant1",
        connector_id="test",
        enabled=True,
        quotas={"daily_limit": 1000, "monthly_limit": 30000}
    )
    mock_result = MagicMock()
    mock_result.scalar_one_or_none = MagicMock(return_value=mock_allowlist)
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.get_tenant_quota("tenant1", "test")
    
    assert result is not None
    assert result["daily_limit"] == 1000
    assert result["monthly_limit"] == 30000
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_tenant_quota_not_found(catalog_db, mock_db_session):
    """Test getting tenant quota when it doesn't exist"""
    mock_result = MagicMock()
    mock_result.scalar_one_or_none = MagicMock(return_value=None)
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.get_tenant_quota("tenant1", "nonexistent")
    
    assert result is None
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_tenant_quota_disabled(catalog_db, mock_db_session):
    """Test getting tenant quota when tenant is disabled"""
    mock_allowlist = TenantAllowlist(
        tenant_id="tenant1",
        connector_id="test",
        enabled=False,
        quotas={"daily_limit": 1000}
    )
    mock_result = MagicMock()
    mock_result.scalar_one_or_none = MagicMock(return_value=mock_allowlist)
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.get_tenant_quota("tenant1", "test")
    
    assert result is None
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_invocation_count(catalog_db, mock_db_session):
    """Test getting invocation count for a tenant"""
    mock_result = MagicMock()
    mock_result.scalar_one = MagicMock(return_value=42)
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.get_invocation_count("tenant1", "test-conn", "1.0.0", "test-op")
    
    assert result == 42
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_invocation_count_no_version(catalog_db, mock_db_session):
    """Test getting invocation count without version filter"""
    mock_result = MagicMock()
    mock_result.scalar_one = MagicMock(return_value=100)
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.get_invocation_count("tenant1", "test-conn", None, "test-op")
    
    assert result == 100
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_invocation_count_zero(catalog_db, mock_db_session):
    """Test getting invocation count when count is zero"""
    mock_result = MagicMock()
    mock_result.scalar_one = MagicMock(return_value=0)
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await catalog_db.get_invocation_count("tenant1", "test-conn", "1.0.0", "test-op")
    
    assert result == 0
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_connector_and_operation_success(catalog_db, mock_db_session):
    """Test getting connector and operation successfully"""
    mock_connector = Connector(connector_id="test", version="1.0.0", status="active")
    mock_operation = Operation(
        operation_id="test-op",
        connector_id="test",
        connector_version="1.0.0"
    )
    
    # Mock the first query result for connector
    mock_connector_result = MagicMock()
    mock_connector_result.scalar_one_or_none = MagicMock(return_value=mock_connector)
    
    # Mock the second query result for operation
    mock_operation_result = MagicMock()
    mock_operation_result.scalar_one_or_none = MagicMock(return_value=mock_operation)
    
    # Setup execute to return different results for each call
    mock_db_session.execute = AsyncMock(side_effect=[mock_connector_result, mock_operation_result])
    
    # Mock get_db to yield our mock session
    async def mock_get_db():
        yield mock_db_session
    
    with patch('reinvention_ai_connectors.db_operations.catalog_db.get_db', mock_get_db):
        connector, operation = await catalog_db.get_connector_and_operation("test", "test-op")
        
        assert connector is not None
        assert connector.connector_id == "test"
        assert operation is not None
        assert operation.operation_id == "test-op"


@pytest.mark.asyncio
async def test_get_connector_and_operation_connector_not_found(catalog_db, mock_db_session):
    """Test getting connector and operation when connector not found"""
    # Mock connector query to return None
    mock_connector_result = MagicMock()
    mock_connector_result.scalar_one_or_none = MagicMock(return_value=None)
    
    mock_db_session.execute = AsyncMock(return_value=mock_connector_result)
    
    # Mock get_db to yield our mock session
    async def mock_get_db():
        yield mock_db_session
    
    with patch('reinvention_ai_connectors.db_operations.catalog_db.get_db', mock_get_db):
        connector, operation = await catalog_db.get_connector_and_operation("nonexistent", "test-op")
        
        assert connector is None
        assert operation is None
