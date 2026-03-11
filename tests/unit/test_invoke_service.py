"""
Unit tests for InvokeService.
"""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from datetime import datetime

from reinvention_ai_connectors.services.invoke_service import InvokeService
from reinvention_ai_connectors.schemas.invoke import (
    InvokeRequest,
    InvokeResponse,
    ExecutionMetadata,
    Region,
    Classification,
    Status,
)


def _make_invoke_request(
    operation: str = "get_weather",
    region: str = "US-EAST",
    connector_id: str = "conn-1",
    invocation_id: str = "inv-1",
    trace_id: str = "trace-1",
    tenant_id: str = "tenant-1",
):
    return InvokeRequest(
        idempotency_key="run-1-step-1-1",
        tenant_id=tenant_id,
        region=Region(region),
        classification=Classification.PUBLIC,
        trace_id=trace_id,
        invocation_id=invocation_id,
        connector_id=connector_id,
        operation=operation,
        input={},
    )


def _patch_invoke_service_deps():
    """Context manager to patch all InvokeService deps that require db."""
    return patch.multiple(
        "reinvention_ai_connectors.services.invoke_service",
        ConnectorAdapterService=MagicMock(return_value=MagicMock()),
        InvokeDB=MagicMock(return_value=MagicMock()),
        CatalogDB=MagicMock(return_value=MagicMock()),
    )


@pytest.mark.asyncio
async def test_invoke_service_init():
    """Test InvokeService initialization."""
    mock_db = MagicMock()
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    assert service is not None
    assert service.opa_service is not None
    assert service.invoke_db is not None
    assert service.catalog_db is not None


@pytest.mark.asyncio
async def test_get_invocation_delegates_to_db():
    """get_invocation delegates to invoke_db.get_invocation."""
    mock_db = MagicMock()
    mock_db.get_invocation = AsyncMock(return_value=None)

    with _patch_invoke_service_deps():
        service = InvokeService(db=MagicMock())
    service.invoke_db = mock_db

    result = await service.get_invocation("inv-1", "tenant-1")

    assert result is None
    mock_db.get_invocation.assert_called_once_with("inv-1", "tenant-1")


@pytest.mark.asyncio
async def test_invoke_with_cached_response():
    """Test invoke returns cached response when available."""
    mock_db = MagicMock()
    
    # Create cached response
    cached_response = InvokeResponse(
        status=Status.SUCCESS,
        invocation_id="inv-1",
        trace_id="trace-1",
        policy_decision_id="policy-1",
        payload={"cached": "data"},
        payload_size_bytes=100,
        connector_execution_metadata=ExecutionMetadata(
            connector_id="conn-1",
            connector_version="1.0.0",
            operation="test",
            region="US-EAST",
            started_at=datetime.utcnow(),
            completed_at=datetime.utcnow(),
            duration_ms=100,
            external_call_count=1
        )
    )
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    # Mock idempotency service to return cached response
    service.idempotency_service.get_cached_response = AsyncMock(return_value=cached_response)
    service.connector_adapter_service.invoke = AsyncMock()
    
    request = _make_invoke_request()
    result = await service.invoke(request, "tenant-1")
    
    assert result == cached_response
    assert result.payload == {"cached": "data"}
    # Verify connector adapter was NOT called
    service.connector_adapter_service.invoke.assert_not_called()


@pytest.mark.asyncio
async def test_invoke_without_cache_success():
    """Test invoke without cache performs full invocation."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    # Mock no cached response
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    
    # Mock successful connector invocation
    service.connector_adapter_service.invoke = AsyncMock(return_value={"result": "success"})
    
    request = _make_invoke_request()
    result = await service.invoke(request, "tenant-1")
    
    assert result.status == Status.SUCCESS
    assert result.payload == {"result": "success"}
    assert result.invocation_id == "inv-1"
    assert result.trace_id == "trace-1"
    
    # Verify connector adapter was called
    service.connector_adapter_service.invoke.assert_called_once()
    
    # Verify response was cached
    service.idempotency_service.cache_response.assert_called_once()


@pytest.mark.asyncio
async def test_invoke_handles_connector_exception():
    """Test invoke handles exceptions from connector adapter."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    # Mock no cached response
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    
    # Mock connector raising exception
    service.connector_adapter_service.invoke = AsyncMock(side_effect=Exception("Connection failed"))
    
    request = _make_invoke_request()
    result = await service.invoke(request, "tenant-1")
    
    assert result.status == Status.FAILURE
    assert "Connection failed" in str(result.payload.get("error", ""))
    assert result.invocation_id == "inv-1"
    assert result.connector_execution_metadata.external_call_count == 0


@pytest.mark.asyncio
async def test_invoke_with_different_connector_versions():
    """Test invoke with explicit connector version."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    service.connector_adapter_service.invoke = AsyncMock(return_value={"version": "2.0.0"})
    
    request = InvokeRequest(
        idempotency_key="key-1",
        tenant_id="tenant-1",
        region=Region.US_EAST,
        classification=Classification.PUBLIC,
        trace_id="trace-1",
        invocation_id="inv-1",
        connector_id="conn-1",
        connector_version="2.0.0",
        operation="test",
        input={}
    )
    
    result = await service.invoke(request, "tenant-1")
    
    assert result.status == Status.SUCCESS
    assert result.connector_execution_metadata.connector_version == "2.0.0"
    
    # Verify connector_version was passed
    call_kwargs = service.connector_adapter_service.invoke.call_args.kwargs
    assert call_kwargs.get("connector_version") == "2.0.0"


@pytest.mark.asyncio
async def test_invoke_calculates_duration():
    """Test invoke calculates execution duration correctly."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    service.connector_adapter_service.invoke = AsyncMock(return_value={"data": "test"})
    
    request = _make_invoke_request()
    result = await service.invoke(request, "tenant-1")
    
    assert result.status == Status.SUCCESS
    assert result.connector_execution_metadata.duration_ms >= 0
    assert result.connector_execution_metadata.started_at is not None
    assert result.connector_execution_metadata.completed_at is not None


@pytest.mark.asyncio
async def test_invoke_sets_external_call_count():
    """Test invoke sets external_call_count appropriately."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    service.connector_adapter_service.invoke = AsyncMock(return_value={"data": "test"})
    
    request = _make_invoke_request()
    result = await service.invoke(request, "tenant-1")
    
    # Successful invocation should have external_call_count = 1
    assert result.connector_execution_metadata.external_call_count == 1
    
    # Test failure case
    service.connector_adapter_service.invoke = AsyncMock(side_effect=Exception("Error"))
    result_fail = await service.invoke(request, "tenant-1")
    
    # Failed invocation should have external_call_count = 0
    assert result_fail.connector_execution_metadata.external_call_count == 0


@pytest.mark.asyncio
async def test_invoke_stream_with_cached_response():
    """Test invoke_stream returns cached chunks when available."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    # Mock cached response with chunks
    cached_response = InvokeResponse(
        status=Status.SUCCESS,
        invocation_id="inv-1",
        trace_id="trace-1",
        policy_decision_id="policy-1",
        payload={"chunks": [{"data": "chunk1"}, {"data": "chunk2"}]},
        payload_size_bytes=100,
        connector_execution_metadata=ExecutionMetadata(
            connector_id="conn-1",
            connector_version="1.0.0",
            operation="test",
            region="US-EAST",
            started_at=datetime.utcnow(),
            completed_at=datetime.utcnow(),
            duration_ms=100,
            external_call_count=1
        )
    )
    
    service.idempotency_service.get_cached_response = AsyncMock(return_value=cached_response)
    service.connector_adapter_service.invoke_stream = AsyncMock()
    
    request = _make_invoke_request()
    chunks = []
    async for chunk in service.invoke_stream(request, "tenant-1"):
        chunks.append(chunk)
    
    assert len(chunks) == 2
    assert chunks[0] == {"data": "chunk1"}
    assert chunks[1] == {"data": "chunk2"}
    
    # Verify connector adapter was NOT called
    service.connector_adapter_service.invoke_stream.assert_not_called()


@pytest.mark.asyncio
async def test_invoke_stream_without_cache_success():
    """Test invoke_stream without cache performs full streaming invocation."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    # Mock no cached response
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    
    # Mock streaming response from connector adapter
    async def mock_stream():
        yield {"chunk": 1, "data": "first"}
        yield {"chunk": 2, "data": "second"}
        yield {"chunk": 3, "data": "third"}
    
    service.connector_adapter_service.invoke_stream = MagicMock(return_value=mock_stream())
    
    request = _make_invoke_request()
    chunks = []
    async for chunk in service.invoke_stream(request, "tenant-1"):
        chunks.append(chunk)
    
    assert len(chunks) == 3
    assert chunks[0]["chunk"] == 1
    assert chunks[1]["chunk"] == 2
    assert chunks[2]["chunk"] == 3
    
    # Verify response was cached
    service.idempotency_service.cache_response.assert_called_once()


@pytest.mark.asyncio
async def test_invoke_stream_handles_exception():
    """Test invoke_stream handles exceptions from connector adapter."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    # Mock no cached response
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    
    # Mock connector raising exception
    async def mock_stream_error():
        yield {"chunk": 1}
        raise Exception("Streaming error")
    
    service.connector_adapter_service.invoke_stream = MagicMock(return_value=mock_stream_error())
    
    request = _make_invoke_request()
    chunks = []
    async for chunk in service.invoke_stream(request, "tenant-1"):
        chunks.append(chunk)
    
    # Should have received the first chunk and then an error chunk
    assert len(chunks) >= 1
    
    # Last chunk should be error
    last_chunk = chunks[-1]
    assert last_chunk.get("type") == "error"
    assert "error" in last_chunk
    assert "Streaming error" in str(last_chunk["error"]["message"])


@pytest.mark.asyncio
async def test_invoke_stream_with_cached_non_chunk_payload():
    """Test invoke_stream with cached response that has non-chunk payload."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    # Mock cached response without chunks field
    cached_response = InvokeResponse(
        status=Status.SUCCESS,
        invocation_id="inv-1",
        trace_id="trace-1",
        policy_decision_id="policy-1",
        payload={"result": "single_response"},
        payload_size_bytes=100,
        connector_execution_metadata=ExecutionMetadata(
            connector_id="conn-1",
            connector_version="1.0.0",
            operation="test",
            region="US-EAST",
            started_at=datetime.utcnow(),
            completed_at=datetime.utcnow(),
            duration_ms=100,
            external_call_count=1
        )
    )
    
    service.idempotency_service.get_cached_response = AsyncMock(return_value=cached_response)
    
    request = _make_invoke_request()
    chunks = []
    async for chunk in service.invoke_stream(request, "tenant-1"):
        chunks.append(chunk)
    
    # Should yield the entire payload as a single chunk
    assert len(chunks) == 1
    assert chunks[0] == {"result": "single_response"}


@pytest.mark.asyncio
async def test_invoke_stream_collects_chunks_for_caching():
    """Test invoke_stream collects all chunks for caching."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    
    # Mock streaming response
    async def mock_stream():
        yield {"id": 1}
        yield {"id": 2}
        yield {"id": 3}
    
    service.connector_adapter_service.invoke_stream = MagicMock(return_value=mock_stream())
    
    request = _make_invoke_request()
    chunks = []
    async for chunk in service.invoke_stream(request, "tenant-1"):
        chunks.append(chunk)
    
    # Verify caching was called with collected chunks
    service.idempotency_service.cache_response.assert_called_once()
    call_args = service.idempotency_service.cache_response.call_args
    cached_response = call_args.kwargs["response"]
    
    assert cached_response.status == Status.SUCCESS
    assert cached_response.payload == {"chunks": [{"id": 1}, {"id": 2}, {"id": 3}]}


@pytest.mark.asyncio
async def test_invoke_stream_preserves_input_data():
    """Test invoke_stream creates a copy of input to avoid mutation."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    
    async def mock_stream():
        yield {"chunk": 1}
    
    service.connector_adapter_service.invoke_stream = MagicMock(return_value=mock_stream())
    
    original_input = {"key": "value", "nested": {"data": "test"}}
    request = InvokeRequest(
        idempotency_key="key-1",
        tenant_id="tenant-1",
        region=Region.US_EAST,
        classification=Classification.PUBLIC,
        trace_id="trace-1",
        invocation_id="inv-1",
        connector_id="conn-1",
        operation="test",
        input=original_input
    )
    
    chunks = []
    async for chunk in service.invoke_stream(request, "tenant-1"):
        chunks.append(chunk)
    
    # Verify the original input is preserved
    assert request.input == original_input


@pytest.mark.asyncio
async def test_invoke_stream_with_version():
    """Test invoke_stream with explicit connector version."""
    mock_db = MagicMock()
    
    with _patch_invoke_service_deps():
        service = InvokeService(db=mock_db)
    
    service.idempotency_service.get_cached_response = AsyncMock(return_value=None)
    service.idempotency_service.cache_response = AsyncMock()
    
    async def mock_stream():
        yield {"version": "2.0.0"}
    
    service.connector_adapter_service.invoke_stream = MagicMock(return_value=mock_stream())
    
    request = InvokeRequest(
        idempotency_key="key-1",
        tenant_id="tenant-1",
        region=Region.US_EAST,
        classification=Classification.PUBLIC,
        trace_id="trace-1",
        invocation_id="inv-1",
        connector_id="conn-1",
        connector_version="2.0.0",
        operation="test",
        input={}
    )
    
    chunks = []
    async for chunk in service.invoke_stream(request, "tenant-1"):
        chunks.append(chunk)
    
    # Verify connector_version was passed
    call_kwargs = service.connector_adapter_service.invoke_stream.call_args.kwargs
    assert call_kwargs.get("connector_version") == "2.0.0"
    
    # Verify cached response has correct version
    cached_response = service.idempotency_service.cache_response.call_args.kwargs["response"]
    assert cached_response.connector_execution_metadata.connector_version == "2.0.0"

