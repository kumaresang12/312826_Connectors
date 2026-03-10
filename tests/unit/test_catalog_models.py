"""
Unit tests for catalog models
"""

import pytest
from datetime import datetime

from reinvention_ai_connectors.data_models.catalog_models import Connector, Operation
from reinvention_ai_connectors.data_models.enums import (
    ConnectorStatus,
    ProviderType,
    AuthType,
    PIIHandling,
    OperationType
)


def test_connector_creation():
    """Test Connector model can be instantiated"""
    connector = Connector(
        connector_id="test-connector",
        version="1.0.0",
        connector_name="Test Connector",
        connector_type="rest",
        transport_type="https",
        provider="test-provider",
        provider_type=ProviderType.API.value,
        status=ConnectorStatus.ACTIVE.value,
        regions_supported=["us-east-1", "us-west-2"],
        auth_type=AuthType.API_KEY.value,
        description="Test connector description",
        data_classification_support=["public", "internal"],
        pii_handling=PIIHandling.SUPPORTED.value
    )
    
    assert connector.connector_id == "test-connector"
    assert connector.version == "1.0.0"
    assert connector.connector_name == "Test Connector"
    assert connector.status == ConnectorStatus.ACTIVE.value


def test_connector_repr():
    """Test Connector __repr__ method"""
    connector = Connector(
        connector_id="test-connector",
        version="1.0.0",
        connector_name="Test Connector",
        connector_type="rest",
        transport_type="https",
        provider="test-provider",
        provider_type=ProviderType.API.value,
        status=ConnectorStatus.ACTIVE.value,
        regions_supported=["us-east-1"],
        auth_type=AuthType.API_KEY.value,
        description="Test",
        data_classification_support=["public"],
        pii_handling=PIIHandling.SUPPORTED.value
    )
    
    repr_str = repr(connector)
    assert "test-connector" in repr_str
    assert "1.0.0" in repr_str
    assert "Test Connector" in repr_str


def test_connector_with_auth_config():
    """Test Connector with auth configuration"""
    connector = Connector(
        connector_id="test-connector",
        version="1.0.0",
        connector_name="Test Connector",
        connector_type="rest",
        transport_type="https",
        provider="test-provider",
        provider_type=ProviderType.API.value,
        status=ConnectorStatus.ACTIVE.value,
        regions_supported=["us-east-1"],
        auth_type=AuthType.OAUTH2.value,
        auth_config={"client_id": "test", "scopes": ["read", "write"]},
        description="Test",
        data_classification_support=["public"],
        pii_handling=PIIHandling.SUPPORTED.value
    )
    
    assert connector.auth_config is not None
    assert connector.auth_config["client_id"] == "test"


def test_connector_deprecated():
    """Test Connector with deprecated status"""
    connector = Connector(
        connector_id="test-connector",
        version="1.0.0",
        connector_name="Test Connector",
        connector_type="rest",
        transport_type="https",
        provider="test-provider",
        provider_type=ProviderType.API.value,
        status=ConnectorStatus.DEPRECATED.value,
        deprecated_at=datetime.now(),
        regions_supported=["us-east-1"],
        auth_type=AuthType.API_KEY.value,
        description="Test",
        data_classification_support=["public"],
        pii_handling=PIIHandling.SUPPORTED.value
    )
    
    assert connector.status == ConnectorStatus.DEPRECATED.value
    assert connector.deprecated_at is not None


def test_connector_tablename():
    """Test Connector table name"""
    assert Connector.__tablename__ == "connectors"


def test_operation_creation():
    """Test Operation model can be instantiated"""
    operation = Operation(
        operation_id="test-operation",
        connector_id="test-connector",
        connector_version="1.0.0",
        operation_name="Test Operation",
        operation_version="1.0.0",
        operation_type=OperationType.READ.value,
        request_schema={},
        response_schema={},
        idempotent=True,
        long_running=False,
        timeout_seconds=30,
        filtering_required=False,
        description="Test operation"
    )
    
    assert operation.operation_id == "test-operation"
    assert operation.connector_id == "test-connector"
    assert operation.operation_type == OperationType.READ.value


def test_operation_with_rate_limit():
    """Test Operation with rate limiting"""
    operation = Operation(
        operation_id="test-operation",
        connector_id="test-connector",
        connector_version="1.0.0",
        operation_name="Test Operation",
        operation_version="1.0.0",
        operation_type=OperationType.WRITE.value,
        request_schema={},
        response_schema={},
        idempotent=False,
        long_running=False,
        timeout_seconds=60,
        filtering_required=True,
        rate_limit_per_minute=100,
        description="Test operation"
    )
    
    assert operation.rate_limit_per_minute == 100
    assert operation.filtering_required is True


def test_operation_long_running():
    """Test Operation with long running flag"""
    operation = Operation(
        operation_id="test-operation",
        connector_id="test-connector",
        connector_version="1.0.0",
        operation_name="Test Operation",
        operation_version="1.0.0",
        operation_type=OperationType.WRITE.value,
        request_schema={},
        response_schema={},
        idempotent=True,
        long_running=True,
        timeout_seconds=300,
        filtering_required=False,
        description="Long running operation"
    )
    
    assert operation.long_running is True
    assert operation.timeout_seconds == 300


def test_operation_tablename():
    """Test Operation table name"""
    assert Operation.__tablename__ == "operations"
