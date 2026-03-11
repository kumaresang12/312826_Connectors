import pytest
from unittest.mock import AsyncMock, MagicMock
from datetime import datetime

from reinvention_ai_connectors.services.catalog_service import CatalogService
from reinvention_ai_connectors.schemas.catalog import (
    ConnectorDescriptor,
    OperationDescriptor,
    ConnectorRegistrationResponse,
    ConnectorSearchRequest,
    DeprecateVersionRequest,
    DeprecateVersionResponse,
    ProviderType,
    TransportType,
    AuthType,
    PIIHandling,
    OperationType,
)

# -----------------------
# Helpers (FIXED)
# -----------------------

def make_operation():
    return OperationDescriptor(
        operation_id="op1",
        operation_name="Read Data",
        operation_version="1.0.0",
        operation_type=OperationType.READ,
        request_schema={"type": "object"},
        response_schema={"type": "object"},
        description="test operation",
    )


def make_connector(operations=None):
    return ConnectorDescriptor(
        connector_id="test-connector",
        connector_name="Test Connector",
        version="1.0.0",
        connector_type=ProviderType.MCP,
        transport_type=TransportType.HTTPS,
        provider="TestProvider",
        provider_type=ProviderType.MCP,
        operations=[make_operation()] if operations is None else operations,
        regions_supported=["US-EAST"],
        auth_type=AuthType.NONE,
        description="Test",
        data_classification_support=["Public"],
        pii_handling=PIIHandling.NOT_SUPPORTED,
    )


# -----------------------
# Initialization
# -----------------------

def test_catalog_service_init():
    service = CatalogService(db=MagicMock())
    assert service.catalog_db is not None


# -----------------------
# register_connector
# -----------------------

@pytest.mark.asyncio
async def test_register_connector_success():
    connector = make_connector()

    mock_db = MagicMock()
    mock_db.create_connector = AsyncMock(
        return_value=MagicMock(
            connector_id="c1",
            version="1.0",
            status="active",
            created_at=datetime.utcnow(),
        )
    )

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    result = await service.register_connector(connector)

    assert isinstance(result, ConnectorRegistrationResponse)
    assert result.connector_id == "c1"


@pytest.mark.asyncio
async def test_register_connector_missing_operations():
    connector = make_connector(operations=[])

    service = CatalogService(db=MagicMock())
    service.catalog_db = MagicMock()  # prevent real DB call

    with pytest.raises(ValueError, match="at least one operation"):
        await service.register_connector(connector)


@pytest.mark.asyncio
async def test_register_connector_duplicate():
    connector = make_connector()

    mock_db = MagicMock()
    mock_db.create_connector = AsyncMock(
        side_effect=ValueError("Duplicate connector")
    )

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    with pytest.raises(ValueError):
        await service.register_connector(connector)


@pytest.mark.asyncio
async def test_register_connector_unexpected_exception():
    connector = make_connector()

    mock_db = MagicMock()
    mock_db.create_connector = AsyncMock(
        side_effect=Exception("DB down")
    )

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    with pytest.raises(Exception, match="DB down"):
        await service.register_connector(connector)


# -----------------------
# list_connectors
# -----------------------

@pytest.mark.asyncio
async def test_list_connectors_empty():
    mock_db = MagicMock()
    mock_db.list_connectors = AsyncMock(return_value=[])
    mock_db.connector_to_descriptor = MagicMock()

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    assert await service.list_connectors() == []


@pytest.mark.asyncio
async def test_list_connectors_with_filters():
    mock_db = MagicMock()
    mock_db.list_connectors = AsyncMock(return_value=[MagicMock()])
    mock_db.connector_to_descriptor = MagicMock(return_value="descriptor")

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    result = await service.list_connectors(provider="AWS", status="active")
    assert result == ["descriptor"]


# -----------------------
# get_connector
# -----------------------

@pytest.mark.asyncio
async def test_get_connector_found():
    mock_db = MagicMock()
    mock_db.get_connector_by_id = AsyncMock(return_value=MagicMock())
    mock_db.connector_to_descriptor = MagicMock(return_value="descriptor")

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    assert await service.get_connector("c1") == "descriptor"


@pytest.mark.asyncio
async def test_get_connector_not_found():
    mock_db = MagicMock()
    mock_db.get_connector_by_id = AsyncMock(return_value=None)

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    assert await service.get_connector("c1") is None


# -----------------------
# search_connectors
# -----------------------

@pytest.mark.asyncio
async def test_search_connectors_success():
    mock_db = MagicMock()
    mock_db.search_connectors = AsyncMock(return_value=[MagicMock()])
    mock_db.connector_to_descriptor = MagicMock(return_value="descriptor")

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    req = ConnectorSearchRequest(filters={}, limit=10, offset=0)
    assert await service.search_connectors(req) == ["descriptor"]


@pytest.mark.asyncio
async def test_search_connectors_empty():
    mock_db = MagicMock()
    mock_db.search_connectors = AsyncMock(return_value=[])
    mock_db.connector_to_descriptor = MagicMock()

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    req = ConnectorSearchRequest(filters={}, limit=10, offset=0)
    assert await service.search_connectors(req) == []


# -----------------------
# deprecate_version
# -----------------------

@pytest.mark.asyncio
async def test_deprecate_version_success():
    req = DeprecateVersionRequest(
        version="1.0",
        retirement_date=datetime(2026, 12, 31),
    )

    mock_db = MagicMock()
    mock_db.get_connector_by_id_version = AsyncMock(
        return_value=MagicMock(status="active")
    )
    mock_db.deprecate_connector_version = AsyncMock(
        return_value=MagicMock(
            connector_id="c1",
            version="1.0",
            status="deprecated",
            deprecated_at=datetime.utcnow(),
            retirement_date=req.retirement_date,
            migration_guide_url=None,
        )
    )

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    result = await service.deprecate_version("c1", req)
    assert isinstance(result, DeprecateVersionResponse)


@pytest.mark.asyncio
async def test_deprecate_version_not_found():
    mock_db = MagicMock()
    mock_db.get_connector_by_id_version = AsyncMock(return_value=None)

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    req = DeprecateVersionRequest(
        version="1.0",
        retirement_date=datetime(2026, 12, 31),
    )

    assert await service.deprecate_version("c1", req) is None


@pytest.mark.asyncio
async def test_deprecate_version_already_deprecated():
    mock_db = MagicMock()
    mock_db.get_connector_by_id_version = AsyncMock(
        return_value=MagicMock(status="deprecated")
    )

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    req = DeprecateVersionRequest(
        version="1.0",
        retirement_date=datetime(2026, 12, 31),
    )

    with pytest.raises(ValueError, match="already deprecated"):
        await service.deprecate_version("c1", req)


@pytest.mark.asyncio
async def test_deprecate_version_retired():
    mock_db = MagicMock()
    mock_db.get_connector_by_id_version = AsyncMock(
        return_value=MagicMock(status="retired")
    )

    service = CatalogService(db=MagicMock())
    service.catalog_db = mock_db

    req = DeprecateVersionRequest(
        version="1.0",
        retirement_date=datetime(2026, 12, 31),
    )

    with pytest.raises(ValueError, match="is retired"):
        await service.deprecate_version("c1", req)
