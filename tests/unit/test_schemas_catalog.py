"""
Unit tests for catalog schemas
"""

import pytest
from pydantic import ValidationError

from reinvention_ai_connectors.schemas.catalog import (
    ConnectorStatus,
    ProviderType,
    AuthType,
    PIIHandling,
    OperationType,
    TransportType,
    OperationDescriptor,
    ConnectorDescriptor
)


def test_operation_descriptor_creation():
    """Test OperationDescriptor can be created"""
    operation = OperationDescriptor(
        operation_id="test_op",
        operation_name="Test Operation",
        operation_version="1.0.0",
        operation_type=OperationType.READ,
        request_schema={},
        response_schema={},
        description="Test operation"
    )
    
    assert operation.operation_id == "test_op"
    assert operation.operation_type == OperationType.READ
    assert operation.idempotent is False
    assert operation.timeout_seconds == 30


def test_operation_descriptor_with_filtering():
    """Test OperationDescriptor with filtering"""
    operation = OperationDescriptor(
        operation_id="test_op",
        operation_name="Test Operation",
        operation_version="1.0.0",
        operation_type=OperationType.WRITE,
        request_schema={},
        response_schema={},
        description="Test",
        filtering_required=True,
        default_filtering_rules=[{"type": "pii", "action": "redact"}]
    )
    
    assert operation.filtering_required is True
    assert len(operation.default_filtering_rules) == 1


def test_operation_descriptor_timeout_validation():
    """Test OperationDescriptor timeout validation"""
    # Should raise error for timeout > 300
    with pytest.raises(ValidationError):
        OperationDescriptor(
            operation_id="test_op",
            operation_name="Test",
            operation_version="1.0.0",
            operation_type=OperationType.READ,
            request_schema={},
            response_schema={},
            description="Test",
            timeout_seconds=500
        )


def test_operation_descriptor_rate_limit():
    """Test OperationDescriptor with rate limit"""
    operation = OperationDescriptor(
        operation_id="test_op",
        operation_name="Test",
        operation_version="1.0.0",
        operation_type=OperationType.READ,
        request_schema={},
        response_schema={},
        description="Test",
        rate_limit_per_minute=100
    )
    
    assert operation.rate_limit_per_minute == 100


def test_operation_descriptor_long_running():
    """Test OperationDescriptor long running operation"""
    operation = OperationDescriptor(
        operation_id="test_op",
        operation_name="Test",
        operation_version="1.0.0",
        operation_type=OperationType.WRITE,
        request_schema={},
        response_schema={},
        description="Test",
        long_running=True,
        timeout_seconds=300
    )
    
    assert operation.long_running is True
    assert operation.timeout_seconds == 300


def test_operation_descriptor_with_examples():
    """Test OperationDescriptor with example data"""
    operation = OperationDescriptor(
        operation_id="test_op",
        operation_name="Test",
        operation_version="1.0.0",
        operation_type=OperationType.READ,
        request_schema={},
        response_schema={},
        description="Test",
        example_request={"param": "value"},
        example_response={"result": "success"}
    )
    
    assert operation.example_request is not None
    assert operation.example_response is not None


def test_connector_status_enum():
    """Test ConnectorStatus enum values"""
    assert ConnectorStatus.ACTIVE.value == "active"
    assert ConnectorStatus.DEPRECATED.value == "deprecated"
    assert ConnectorStatus.RETIRED.value == "retired"


def test_provider_type_enum():
    """Test ProviderType enum values"""
    assert ProviderType.SAAS.value == "saas"
    assert ProviderType.API.value == "api"
    assert ProviderType.MCP.value == "mcp"
    assert ProviderType.CUSTOM.value == "custom"


def test_auth_type_enum():
    """Test AuthType enum values"""
    assert AuthType.OAUTH2.value == "oauth2"
    assert AuthType.API_KEY.value == "api_key"
    assert AuthType.BASIC.value == "basic"
    assert AuthType.NONE.value == "none"


def test_transport_type_enum():
    """Test TransportType enum values"""
    assert TransportType.HTTPS.value == "https"
    assert TransportType.SSE.value == "sse"
    assert TransportType.STREAMABLE_HTTP.value == "streamable-http"
    assert TransportType.WEB_SOCKETS.value == "web-sockets"


def test_operation_type_enum():
    """Test OperationType enum values"""
    assert OperationType.READ.value == "read"
    assert OperationType.WRITE.value == "write"
    assert OperationType.DELETE.value == "delete"


def test_operation_descriptor_json_serialization():
    """Test OperationDescriptor JSON serialization"""
    operation = OperationDescriptor(
        operation_id="test_op",
        operation_name="Test",
        operation_version="1.0.0",
        operation_type=OperationType.READ,
        request_schema={},
        response_schema={},
        description="Test"
    )
    
    json_data = operation.model_dump()
    
    assert json_data["operation_id"] == "test_op"
    assert json_data["operation_type"] == "read"


def test_operation_descriptor_requires_id():
    """Test OperationDescriptor requires operation_id"""
    with pytest.raises(ValidationError):
        OperationDescriptor(
            operation_name="Test",
            operation_version="1.0.0",
            operation_type=OperationType.READ,
            request_schema={},
            response_schema={},
            description="Test"
        )
