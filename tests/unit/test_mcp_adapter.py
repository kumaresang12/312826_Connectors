"""
Unit tests for MCPAdapter
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from contextlib import asynccontextmanager

from reinvention_ai_connectors.adapters.mcp_adapter import MCPAdapter
from reinvention_ai_connectors.schemas.catalog import TransportType


@pytest.fixture
def mcp_adapter():
    """Create MCPAdapter instance"""
    return MCPAdapter(
        base_url="https://mcp.test.com",
        connector_id="test-mcp",
        transport_type=TransportType.HTTPS
    )


def test_mcp_adapter_initialization():
    """Test MCPAdapter initialization"""
    adapter = MCPAdapter(
        base_url="https://mcp.test.com/",
        connector_id="test-mcp",
        transport_type=TransportType.HTTPS
    )
    
    assert adapter.base_url == "https://mcp.test.com"
    assert adapter.connector_id == "test-mcp"
    assert adapter.transport_type == TransportType.HTTPS


def test_endpoint_generation(mcp_adapter):
    """Test endpoint URL generation"""
    endpoint = mcp_adapter._endpoint()
    
    assert endpoint == "https://mcp.test.com"


def test_transport_label(mcp_adapter):
    """Test transport label generation"""
    label = mcp_adapter._transport_label()
    
    assert label == "https"


@pytest.mark.asyncio
async def test_invoke_operation_get_tools(mcp_adapter):
    """Test invoke_operation for get-tools"""
    mock_tool = MagicMock()
    mock_tool.model_dump = MagicMock(return_value={"name": "test_tool"})
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.list_tools = AsyncMock(return_value=[mock_tool])
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        result = await mcp_adapter.invoke_operation(
            operation="get-tools",
            input_data={},
            token="test_token"
        )
        
        assert result["status"] == "success"
        assert "tools" in result["data"]
        assert len(result["data"]["tools"]) == 1


@pytest.mark.asyncio
async def test_invoke_operation_standard_tool(mcp_adapter):
    """Test invoke_operation for standard tool"""
    mock_result = MagicMock()
    mock_content_block = MagicMock()
    mock_content_block.text = "tool output"
    mock_result.content = [mock_content_block]
    mock_result.data = None
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.call_tool = AsyncMock(return_value=mock_result)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        result = await mcp_adapter.invoke_operation(
            operation="test_tool",
            input_data={"param": "value"},
            token="test_token"
        )
        
        assert result["status"] == "success"
        assert result["data"] == "tool output"
        assert result["transport"] == "https"


@pytest.mark.asyncio
async def test_invoke_operation_with_data_result(mcp_adapter):
    """Test invoke_operation with data result"""
    mock_result = MagicMock()
    mock_result.content = []
    mock_result.data = {"result": "success"}
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.call_tool = AsyncMock(return_value=mock_result)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        result = await mcp_adapter.invoke_operation(
            operation="test_tool",
            input_data={},
            token="test_token"
        )
        
        assert result["status"] == "success"
        assert result["data"] == {"result": "success"}


@pytest.mark.asyncio
async def test_invoke_operation_multiple_content_blocks(mcp_adapter):
    """Test invoke_operation with multiple content blocks"""
    mock_result = MagicMock()
    block1 = MagicMock()
    block1.text = "output1"
    block2 = MagicMock()
    block2.text = "output2"
    mock_result.content = [block1, block2]
    mock_result.data = None
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.call_tool = AsyncMock(return_value=mock_result)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        result = await mcp_adapter.invoke_operation(
            operation="test_tool",
            input_data={},
            token="test_token"
        )
        
        assert result["status"] == "success"
        assert result["data"] == ["output1", "output2"]


@pytest.mark.asyncio
async def test_invoke_operation_get_tools_alias(mcp_adapter):
    """Test invoke_operation with get_tools alias"""
    mock_tool = MagicMock()
    mock_tool.model_dump = MagicMock(return_value={"name": "test"})
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.list_tools = AsyncMock(return_value=[mock_tool])
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        result = await mcp_adapter.invoke_operation(
            operation="get_tools",
            input_data={},
            token="test_token"
        )
        
        assert result["status"] == "success"
        assert "tools" in result["data"]


@pytest.mark.asyncio
async def test_invoke_operation_tool_error(mcp_adapter):
    """Test invoke_operation handles tool errors"""
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.call_tool = AsyncMock(side_effect=Exception("Tool error"))
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        with pytest.raises(Exception, match="Tool error"):
            await mcp_adapter.invoke_operation(
                operation="test_tool",
                input_data={},
                token="test_token"
            )


@pytest.mark.asyncio
async def test_close_not_implemented(mcp_adapter):
    """Test close method exists"""
    await mcp_adapter.close()


@pytest.mark.asyncio
async def test_client_retry_fallback_to_mcp_endpoint(mcp_adapter):
    """Test _client retries with /mcp endpoint on 404"""
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        # First attempt fails with 404
        first_client = AsyncMock()
        first_client.__aenter__ = AsyncMock(side_effect=Exception("404 Not Found"))
        first_client.__aexit__ = AsyncMock()
        
        # Second attempt succeeds
        second_client = AsyncMock()
        second_client.__aenter__ = AsyncMock(return_value=second_client)
        second_client.__aexit__ = AsyncMock(return_value=None)
        
        mock_client_class.side_effect = [first_client, second_client]
        
        async with mcp_adapter._client(token="test_token") as client:
            assert client is not None


@pytest.mark.asyncio
async def test_client_non_retryable_error(mcp_adapter):
    """Test _client doesn't retry on non-retryable errors"""
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(side_effect=Exception("Connection refused"))
        mock_client.__aexit__ = AsyncMock()
        mock_client_class.return_value = mock_client
        
        with pytest.raises(Exception, match="Connection refused"):
            async with mcp_adapter._client(token="test_token") as client:
                pass


@pytest.mark.asyncio
async def test_client_all_endpoints_fail():
    """Test _client raises error when all endpoints fail"""
    adapter = MCPAdapter(
        base_url="https://mcp.test.com",
        connector_id="test-mcp",
        transport_type=TransportType.HTTPS
    )
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(side_effect=Exception("Session terminated"))
        mock_client.__aexit__ = AsyncMock()
        mock_client_class.return_value = mock_client
        
        with pytest.raises(Exception, match="MCP connection failed to all endpoints"):
            async with adapter._client(token="test_token") as client:
                pass


@pytest.mark.asyncio
async def test_invoke_streamable_http_with_progress(mcp_adapter):
    """Test _invoke_streamable_http yields progress and result"""
    import asyncio
    
    mock_result = MagicMock()
    mock_content_block = MagicMock()
    mock_content_block.text = "streaming output"
    mock_result.content = [mock_content_block]
    mock_result.data = None
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        
        # Simulate async call_tool that completes
        async def mock_call_tool(operation, input_data):
            await asyncio.sleep(0.01)
            return mock_result
        
        mock_client.call_tool = mock_call_tool
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        chunks = []
        async for chunk in mcp_adapter._invoke_streamable_http(
            operation="test_tool",
            input_data={"param": "value"},
            token="test_token"
        ):
            chunks.append(chunk)
        
        # Should have at least the result chunk
        assert len(chunks) >= 1
        
        # Last chunk should be result
        last_chunk = chunks[-1]
        assert last_chunk["type"] == "result"
        assert last_chunk["data"] == "streaming output"


@pytest.mark.asyncio
async def test_invoke_streamable_http_with_error(mcp_adapter):
    """Test _invoke_streamable_http handles errors"""
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.call_tool = AsyncMock(side_effect=Exception("Streaming error"))
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        chunks = []
        with pytest.raises(Exception):
            async for chunk in mcp_adapter._invoke_streamable_http(
                operation="test_tool",
                input_data={},
                token="test_token"
            ):
                chunks.append(chunk)
        
        # Should have error chunk
        assert len(chunks) >= 1
        error_chunk = chunks[-1]
        assert error_chunk["type"] == "error"
        assert "Streaming error" in error_chunk["error"]


@pytest.mark.asyncio
async def test_invoke_streamable_http_with_data_result(mcp_adapter):
    """Test _invoke_streamable_http with data instead of content"""
    import asyncio
    
    mock_result = MagicMock()
    mock_result.content = []
    mock_result.data = {"result": "streaming data"}
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        
        async def mock_call_tool(operation, input_data):
            await asyncio.sleep(0.01)
            return mock_result
        
        mock_client.call_tool = mock_call_tool
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        chunks = []
        async for chunk in mcp_adapter._invoke_streamable_http(
            operation="test_tool",
            input_data={},
            token="test_token"
        ):
            chunks.append(chunk)
        
        # Find result chunk
        result_chunks = [c for c in chunks if c["type"] == "result"]
        assert len(result_chunks) == 1
        assert result_chunks[0]["data"] == {"result": "streaming data"}


@pytest.mark.asyncio
async def test_invoke_streamable_http_multiple_content_blocks(mcp_adapter):
    """Test _invoke_streamable_http with multiple content blocks"""
    import asyncio
    
    mock_result = MagicMock()
    block1 = MagicMock()
    block1.text = "part1"
    block2 = MagicMock()
    block2.text = "part2"
    mock_result.content = [block1, block2]
    mock_result.data = None
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        
        async def mock_call_tool(operation, input_data):
            await asyncio.sleep(0.01)
            return mock_result
        
        mock_client.call_tool = mock_call_tool
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        chunks = []
        async for chunk in mcp_adapter._invoke_streamable_http(
            operation="test_tool",
            input_data={},
            token="test_token"
        ):
            chunks.append(chunk)
        
        # Find result chunk
        result_chunks = [c for c in chunks if c["type"] == "result"]
        assert len(result_chunks) == 1
        assert result_chunks[0]["data"] == ["part1", "part2"]


def test_transport_label_with_string():
    """Test transport label with string instead of TransportType"""
    adapter = MCPAdapter(
        base_url="https://mcp.test.com",
        connector_id="test-mcp",
        transport_type="https"  # String instead of TransportType
    )
    
    label = adapter._transport_label()
    assert label == "https"


@pytest.mark.asyncio
async def test_invoke_get_tools_with_dict_method(mcp_adapter):
    """Test invoke_operation get-tools with tool.dict() method"""
    mock_tool = MagicMock()
    # Remove model_dump, only have dict
    del mock_tool.model_dump
    mock_tool.dict = MagicMock(return_value={"name": "dict_tool"})
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.list_tools = AsyncMock(return_value=[mock_tool])
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        result = await mcp_adapter.invoke_operation(
            operation="get-tools",
            input_data={},
            token="test_token"
        )
        
        assert result["status"] == "success"
        assert result["data"]["tools"][0]["name"] == "dict_tool"


@pytest.mark.asyncio
async def test_invoke_get_tools_with_dict_fallback(mcp_adapter):
    """Test invoke_operation get-tools with __dict__ fallback"""
    mock_tool = MagicMock()
    # Remove both model_dump and dict
    del mock_tool.model_dump
    del mock_tool.dict
    mock_tool.__dict__ = {"name": "fallback_tool"}
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.list_tools = AsyncMock(return_value=[mock_tool])
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        result = await mcp_adapter.invoke_operation(
            operation="get-tools",
            input_data={},
            token="test_token"
        )
        
        assert result["status"] == "success"
        assert len(result["data"]["tools"]) == 1


@pytest.mark.asyncio
async def test_client_with_no_token(mcp_adapter):
    """Test _client works without authentication token"""
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        async with mcp_adapter._client(token=None) as client:
            assert client is not None
        
        # Verify Client was created without auth header
        call_args = mock_client_class.call_args
        assert call_args[1]["auth"] is None


@pytest.mark.asyncio
async def test_client_with_custom_handlers(mcp_adapter):
    """Test _client accepts custom progress and log handlers"""
    progress_handler = AsyncMock()
    log_handler = MagicMock()
    
    with patch('reinvention_ai_connectors.adapters.mcp_adapter.Client') as mock_client_class:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client_class.return_value = mock_client
        
        async with mcp_adapter._client(
            token="test_token",
            progress_handler=progress_handler,
            log_handler=log_handler
        ) as client:
            assert client is not None
        
        # Verify handlers were passed to Client
        call_args = mock_client_class.call_args
        assert call_args[1]["progress_handler"] == progress_handler
        assert call_args[1]["log_handler"] == log_handler
