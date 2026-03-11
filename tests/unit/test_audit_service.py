"""
Unit tests for AuditService
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime

from reinvention_ai_connectors.services.audit_service import AuditService
from reinvention_ai_connectors.schemas.invoke import (
    InvokeRequest, 
    InvokeResponse,
    Region,
    Classification,
    Status,
    ExecutionMetadata
)


@pytest.fixture
def audit_service():
    """Create AuditService instance"""
    return AuditService()


@pytest.fixture
def sample_request():
    """Create sample invoke request"""
    return InvokeRequest(
        idempotency_key="key-123",
        tenant_id="tenant-1",
        region=Region.US_EAST,
        classification=Classification.PUBLIC,
        trace_id="trace-123",
        invocation_id="inv-123",
        connector_id="conn-123",
        operation="test_operation",
        input={}
    )


@pytest.fixture
def sample_response():
    """Create sample invoke response"""
    return InvokeResponse(
        invocation_id="inv-123",
        trace_id="trace-123",
        status=Status.SUCCESS,
        connector_execution_metadata=ExecutionMetadata(
            connector_id="conn-123",
            connector_version="1.0.0",
            operation="test_operation",
            region="US-EAST",
            started_at=datetime.now(),
            completed_at=datetime.now(),
            duration_ms=100,
            external_call_count=1
        ),
        payload_size_bytes=100,
        policy_decision_id="policy-123"
    )


def test_audit_service_initialization(audit_service):
    """Test AuditService initialization"""
    assert audit_service is not None
    assert audit_service.kafka_service is not None


@pytest.mark.asyncio
async def test_publish_invocation_event(audit_service, sample_request, sample_response):
    """Test publishing invocation audit event"""
    with patch.object(audit_service.kafka_service, 'publish', new=AsyncMock()) as mock_publish:
        await audit_service.publish_invocation_event(sample_request, sample_response)
        
        mock_publish.assert_called_once()
        call_args = mock_publish.call_args
        assert call_args[0][0] == "connector.invoked"
        event = call_args[0][1]
        assert event["invocation_id"] == "inv-123"
        assert event["tenant_id"] == "tenant-1"


@pytest.mark.asyncio
async def test_publish_invocation_event_success(audit_service, sample_request, sample_response):
    """Test publishing successful invocation"""
    sample_response.status = Status.SUCCESS
    
    with patch.object(audit_service.kafka_service, 'publish', new=AsyncMock()) as mock_publish:
        await audit_service.publish_invocation_event(sample_request, sample_response)
        
        event = mock_publish.call_args[0][1]
        assert "success" in event["event_type"].lower()


@pytest.mark.asyncio
async def test_publish_invocation_event_failure(audit_service, sample_request):
    """Test publishing failed invocation"""
    failed_response = InvokeResponse(
        invocation_id="inv-123",
        trace_id="trace-123",
        status=Status.FAILURE,
        connector_execution_metadata=ExecutionMetadata(
            connector_id="conn-123",
            connector_version="1.0.0",
            operation="test_operation",
            region="US-EAST",
            started_at=datetime.now(),
            completed_at=datetime.now(),
            duration_ms=50,
            external_call_count=0
        ),
        payload_size_bytes=0,
        policy_decision_id="policy-123"
    )
    
    with patch.object(audit_service.kafka_service, 'publish', new=AsyncMock()) as mock_publish:
        await audit_service.publish_invocation_event(sample_request, failed_response)
        
        event = mock_publish.call_args[0][1]
        assert "connector.failure" in event["event_type"]


@pytest.mark.asyncio
async def test_publish_invocation_event_denied(audit_service, sample_request):
    """Test publishing denied invocation"""
    denied_response = InvokeResponse(
        invocation_id="inv-123",
        trace_id="trace-123",
        status=Status.DENIED,
        connector_execution_metadata=ExecutionMetadata(
            connector_id="conn-123",
            connector_version="1.0.0",
            operation="test_operation",
            region="US-EAST",
            started_at=datetime.now(),
            completed_at=datetime.now(),
            duration_ms=10,
            external_call_count=0
        ),
        payload_size_bytes=0,
        policy_decision_id="policy-123"
    )
    
    with patch.object(audit_service.kafka_service, 'publish', new=AsyncMock()) as mock_publish:
        await audit_service.publish_invocation_event(sample_request, denied_response)
        
        event = mock_publish.call_args[0][1]
        assert "connector.denied" in event["event_type"]
