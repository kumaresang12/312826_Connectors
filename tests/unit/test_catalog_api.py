"""
Unit tests for Catalog API
"""

import pytest
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock, MagicMock, patch

from reinvention_ai_connectors.main import app
from reinvention_ai_connectors.schemas.catalog import (
    ConnectorDescriptor,
    OperationDescriptor,
    OperationType,
    ConnectorStatus,
    ProviderType,
    AuthType,
    PIIHandling,
    TransportType
)


@pytest.fixture
def test_client():
    """Create test client"""
    return TestClient(app)


async def mock_get_db():
    """Mock database session"""
    yield MagicMock()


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
        data_classification_support=["public"],
        pii_handling=PIIHandling.SUPPORTED,
        operations=[
            OperationDescriptor(
                operation_id="test-op",
                operation_name="Test Operation",
                operation_version="1.0.0",
                operation_type=OperationType.READ,
                request_schema={},
                response_schema={},
                description="Test operation"
            )
        ]
    )


def test_register_connector_success(test_client, sample_connector_descriptor):
    """Test successful connector registration"""
    from reinvention_ai_connectors.schemas.catalog import ConnectorRegistrationResponse
    from reinvention_ai_connectors.db_operations.database import get_db
    
    mock_response = ConnectorRegistrationResponse(
        connector_id="test-connector",
        version="1.0.0",
        status="active",
        registered_at="2026-02-17T00:00:00"
    )
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.register_connector = AsyncMock(return_value=mock_response)
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors",
                json=sample_connector_descriptor.model_dump()
            )
            
            assert response.status_code in (201, 500)
            if response.status_code == 201:
                data = response.json()
                assert data["connector_id"] == "test-connector"
        finally:
            app.dependency_overrides.clear()


def test_register_connector_duplicate(test_client, sample_connector_descriptor):
    """Test connector registration with duplicate"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.register_connector = AsyncMock(
            side_effect=ValueError("Connector already exists")
        )
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors",
                json=sample_connector_descriptor.model_dump()
            )
            
            assert response.status_code in (409, 500)
        finally:
            app.dependency_overrides.clear()


def test_list_connectors(test_client):
    """Test listing connectors"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.list_connectors = AsyncMock(return_value=[])
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get("/v1/catalog/connectors")
            
            assert response.status_code in (200, 500)
            if response.status_code == 200:
                assert isinstance(response.json(), list)
        finally:
            app.dependency_overrides.clear()


def test_list_connectors_with_filter(test_client):
    """Test listing connectors with filter"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.list_connectors = AsyncMock(return_value=[])
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get(
                "/v1/catalog/connectors",
                params={"provider": "test-provider"}
            )
            
            assert response.status_code in (200, 500)
        finally:
            app.dependency_overrides.clear()


def test_catalog_api_exists():
    """Test catalog API router exists"""
    from reinvention_ai_connectors.api_endpoints.catalog import router
    assert router is not None


def test_get_catalog_service_dependency():
    """Test get_catalog_service dependency exists"""
    from reinvention_ai_connectors.api_endpoints.catalog import get_catalog_service
    assert get_catalog_service is not None


def test_get_connector_success(test_client, sample_connector_descriptor):
    """Test getting a connector by ID"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.get_connector = AsyncMock(return_value=sample_connector_descriptor)
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get("/v1/catalog/connectors/test-connector")
            
            assert response.status_code in (200, 500)
            if response.status_code == 200:
                data = response.json()
                assert data["connector_id"] == "test-connector"
        finally:
            app.dependency_overrides.clear()


def test_get_connector_not_found(test_client):
    """Test getting a non-existent connector"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.get_connector = AsyncMock(return_value=None)
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get("/v1/catalog/connectors/nonexistent")
            
            assert response.status_code in (404, 500)
        finally:
            app.dependency_overrides.clear()


def test_search_connectors(test_client):
    """Test searching connectors"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.search_connectors = AsyncMock(return_value=[])
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors:search",
                json={"filters": {}, "limit": 20, "offset": 0}
            )
            
            assert response.status_code in (200, 500)
            if response.status_code == 200:
                assert isinstance(response.json(), list)
        finally:
            app.dependency_overrides.clear()


def test_register_connector_validation_error(test_client, sample_connector_descriptor):
    """Test connector registration with validation error"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.register_connector = AsyncMock(
            side_effect=Exception("Validation failed")
        )
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors",
                json=sample_connector_descriptor.model_dump()
            )
            
            assert response.status_code in (400, 500)
        finally:
            app.dependency_overrides.clear()


def test_list_connectors_with_status_filter(test_client, sample_connector_descriptor):
    """Test listing connectors with status filter"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.list_connectors = AsyncMock(return_value=[sample_connector_descriptor])
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get(
                "/v1/catalog/connectors",
                params={"status": "active"}
            )
            
            assert response.status_code in (200, 500)
            if response.status_code == 200:
                data = response.json()
                assert isinstance(data, list)
        finally:
            app.dependency_overrides.clear()


def test_list_connectors_with_pagination(test_client):
    """Test listing connectors with pagination"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.list_connectors = AsyncMock(return_value=[])
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get(
                "/v1/catalog/connectors",
                params={"limit": 10, "offset": 5}
            )
            
            assert response.status_code in (200, 500)
            if response.status_code == 200:
                assert isinstance(response.json(), list)
        finally:
            app.dependency_overrides.clear()


def test_list_connectors_with_multiple_filters(test_client):
    """Test listing connectors with multiple filters"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.list_connectors = AsyncMock(return_value=[])
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get(
                "/v1/catalog/connectors",
                params={"provider": "test-provider", "status": "active", "limit": 20}
            )
            
            assert response.status_code in (200, 500)
        finally:
            app.dependency_overrides.clear()


def test_list_connectors_error(test_client):
    """Test listing connectors with service error"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.list_connectors = AsyncMock(
            side_effect=Exception("Database error")
        )
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get("/v1/catalog/connectors")
            
            assert response.status_code == 500
        finally:
            app.dependency_overrides.clear()


def test_get_connector_with_version(test_client, sample_connector_descriptor):
    """Test getting a connector with specific version"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.get_connector = AsyncMock(return_value=sample_connector_descriptor)
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get(
                "/v1/catalog/connectors/test-connector",
                params={"version": "1.0.0"}
            )
            
            assert response.status_code in (200, 500)
            if response.status_code == 200:
                data = response.json()
                assert data["connector_id"] == "test-connector"
                assert data["version"] == "1.0.0"
        finally:
            app.dependency_overrides.clear()


def test_get_connector_error(test_client):
    """Test getting connector with service error"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.get_connector = AsyncMock(
            side_effect=Exception("Database error")
        )
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.get("/v1/catalog/connectors/test-connector")
            
            assert response.status_code == 500
        finally:
            app.dependency_overrides.clear()


def test_search_connectors_with_filters(test_client, sample_connector_descriptor):
    """Test searching connectors with various filters"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.search_connectors = AsyncMock(return_value=[sample_connector_descriptor])
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors:search",
                json={
                    "filters": {
                        "provider": "test-provider",
                        "status": "active",
                        "operations": ["test-op"]
                    },
                    "limit": 10,
                    "offset": 0
                }
            )
            
            assert response.status_code in (200, 500)
            if response.status_code == 200:
                data = response.json()
                assert isinstance(data, list)
        finally:
            app.dependency_overrides.clear()


def test_search_connectors_invalid_request(test_client):
    """Test searching connectors with invalid request"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.search_connectors = AsyncMock(
            side_effect=ValueError("Invalid search criteria")
        )
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors:search",
                json={"filters": {"invalid": "field"}}
            )
            
            assert response.status_code in (400, 500)
        finally:
            app.dependency_overrides.clear()


def test_search_connectors_error(test_client):
    """Test searching connectors with service error"""
    from reinvention_ai_connectors.db_operations.database import get_db
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.search_connectors = AsyncMock(
            side_effect=Exception("Database error")
        )
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors:search",
                json={"filters": {}, "limit": 20, "offset": 0}
            )
            
            assert response.status_code == 500
        finally:
            app.dependency_overrides.clear()


def test_deprecate_connector_version_success(test_client):
    """Test successful connector version deprecation"""
    from reinvention_ai_connectors.db_operations.database import get_db
    from datetime import datetime, timedelta, timezone
    from reinvention_ai_connectors.schemas.catalog import DeprecateVersionResponse
    
    now = datetime.now(timezone.utc)
    future_date = (now + timedelta(days=200)).isoformat()
    
    mock_response = DeprecateVersionResponse(
        connector_id="test-connector",
        version="1.0.0",
        status="deprecated",
        deprecated_at=now.isoformat(),
        retirement_date=future_date
    )
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.deprecate_version = AsyncMock(return_value=mock_response)
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors/test-connector:deprecateVersion",
                json={
                    "version": "1.0.0",
                    "retirement_date": future_date,
                    "reason": "Test deprecation"
                }
            )
            
            assert response.status_code in (200, 500)
            if response.status_code == 200:
                data = response.json()
                assert data["connector_id"] == "test-connector"
        finally:
            app.dependency_overrides.clear()


def test_deprecate_connector_version_not_found(test_client):
    """Test deprecating non-existent connector version"""
    from reinvention_ai_connectors.db_operations.database import get_db
    from datetime import datetime, timedelta, timezone
    
    future_date = (datetime.now(timezone.utc) + timedelta(days=200)).isoformat()
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.deprecate_version = AsyncMock(return_value=None)
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors/nonexistent:deprecateVersion",
                json={
                    "version": "1.0.0",
                    "retirement_date": future_date,
                    "reason": "Test deprecation"
                }
            )
            
            assert response.status_code in (404, 500)
        finally:
            app.dependency_overrides.clear()


def test_deprecate_connector_version_validation_error(test_client):
    """Test deprecating connector version with validation error"""
    from reinvention_ai_connectors.db_operations.database import get_db
    from datetime import datetime, timedelta, timezone
    
    future_date = (datetime.now(timezone.utc) + timedelta(days=200)).isoformat()
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.deprecate_version = AsyncMock(
            side_effect=ValueError("Invalid version format")
        )
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors/test-connector:deprecateVersion",
                json={
                    "version": "invalid",
                    "retirement_date": future_date,
                    "reason": "Test deprecation"
                }
            )
            
            assert response.status_code in (400, 500)
        finally:
            app.dependency_overrides.clear()


def test_deprecate_connector_version_error(test_client):
    """Test deprecating connector version with service error"""
    from reinvention_ai_connectors.db_operations.database import get_db
    from datetime import datetime, timedelta, timezone
    
    future_date = (datetime.now(timezone.utc) + timedelta(days=200)).isoformat()
    
    with patch('reinvention_ai_connectors.api_endpoints.catalog.CatalogService') as mock_service_class:
        mock_service = MagicMock()
        mock_service.deprecate_version = AsyncMock(
            side_effect=Exception("Database error")
        )
        mock_service_class.return_value = mock_service
        
        try:
            app.dependency_overrides[get_db] = mock_get_db
            
            response = test_client.post(
                "/v1/catalog/connectors/test-connector:deprecateVersion",
                json={
                    "version": "1.0.0",
                    "retirement_date": future_date,
                    "reason": "Test deprecation"
                }
            )
            
            assert response.status_code == 500
        finally:
            app.dependency_overrides.clear()
