"""
Unit tests for InvokeDB
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime

from reinvention_ai_connectors.db_operations.invoke_db import InvokeDB
from reinvention_ai_connectors.schemas.invoke import (
    InvokeRequest,
    InvokeResponse,
    Region,
    Classification,
    Status,
    ExecutionMetadata,
    RedactionSummary
)
from reinvention_ai_connectors.data_models.audit_models import InvocationAudit


@pytest.fixture
def mock_db_session():
    """Create a mock database session"""
    session = AsyncMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    return session


@pytest.fixture
def invoke_db(mock_db_session):
    """Create InvokeDB instance with mock session"""
    return InvokeDB(mock_db_session)


@pytest.fixture
def sample_invoke_request():
    """Create sample invoke request"""
    return InvokeRequest(
        idempotency_key="test-key-123",
        tenant_id="tenant-1",
        region=Region.US_EAST,
        classification=Classification.PUBLIC,
        trace_id="trace-123",
        invocation_id="inv-123",
        connector_id="conn-123",
        operation="test_operation",
        input={"param": "value"},
        run_id="run-123"
    )


@pytest.fixture
def sample_invoke_response():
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
        payload={"result": "success"},
        payload_size_bytes=100,
        policy_decision_id="policy-123"
    )


@pytest.mark.asyncio
async def test_save_invocation_success(invoke_db, mock_db_session, sample_invoke_request, sample_invoke_response):
    """Test successful invocation save"""
    result = await invoke_db.save_invocation(
        sample_invoke_request,
        sample_invoke_response,
        "tenant-1"
    )
    
    mock_db_session.add.assert_called_once()
    mock_db_session.commit.assert_called_once()
    assert isinstance(result, InvocationAudit)


@pytest.mark.asyncio
async def test_save_invocation_with_redaction(invoke_db, mock_db_session, sample_invoke_request):
    """Test invocation save with redaction summary"""
    response_with_redaction = InvokeResponse(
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
        payload={"result": "redacted"},
        payload_size_bytes=50,
        policy_decision_id="policy-123",
        redaction_summary=RedactionSummary(
            fields_redacted=["ssn", "credit_card"],
            content_truncated=True
        )
    )
    
    result = await invoke_db.save_invocation(
        sample_invoke_request,
        response_with_redaction,
        "tenant-1"
    )
    
    mock_db_session.add.assert_called_once()
    mock_db_session.commit.assert_called_once()


@pytest.mark.asyncio
async def test_save_invocation_denied_status(invoke_db, mock_db_session, sample_invoke_request):
    """Test invocation save with denied status"""
    denied_response = InvokeResponse(
        invocation_id="inv-123",
        trace_id="trace-123",
        status=Status.DENIED,
        reason_message="Policy denied",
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
    
    result = await invoke_db.save_invocation(
        sample_invoke_request,
        denied_response,
        "tenant-1"
    )
    
    mock_db_session.add.assert_called_once()
    mock_db_session.commit.assert_called_once()


@pytest.mark.asyncio
async def test_get_invocation(invoke_db, mock_db_session):
    """Test retrieving invocation by ID"""
    mock_result = MagicMock()
    mock_result.scalar_one_or_none = MagicMock(return_value=InvocationAudit(
        invocation_id="inv-123",
        tenant_id="tenant-1",
        connector_id="conn-123",
        operation="test_op",
        status="success",
        started_at=datetime.now(),
        completed_at=datetime.now(),
        duration_ms=100
    ))
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await invoke_db.get_invocation("inv-123", "tenant-1")
    
    assert result is not None
    mock_db_session.execute.assert_called_once()


@pytest.mark.asyncio
async def test_get_invocation_not_found(invoke_db, mock_db_session):
    """Test retrieving invocation that doesn't exist"""
    mock_result = MagicMock()
    mock_result.scalar_one_or_none = MagicMock(return_value=None)
    mock_db_session.execute = AsyncMock(return_value=mock_result)
    
    result = await invoke_db.get_invocation("inv-999", "tenant-1")
    
    assert result is None
    mock_db_session.execute.assert_called_once()
