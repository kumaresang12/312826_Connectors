"""
Unit tests for ConnectorAdapterService
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from reinvention_ai_connectors.services.connector_adapter_service import ConnectorAdapterService
from reinvention_ai_connectors.data_models.catalog_models import Connector, Operation
from reinvention_ai_connectors.data_models.enums import ProviderType, TransportType, OperationType


@pytest.fixture
def mock_db_session():
    """Create mock database session"""
    return AsyncMock()


@pytest.fixture
def adapter_service(mock_db_session):
    """Create ConnectorAdapterService instance"""
    return ConnectorAdapterService(mock_db_session)


@pytest.fixture
def mock_mcp_connector():
    """Create mock MCP connector"""
    connector = MagicMock(spec=Connector)
    connector.connector_id = "test-mcp"
    connector.connector_type = ProviderType.MCP
    connector.transport_type = TransportType.HTTPS
    connector.base_url = "https://mcp.test.com"
    connector.operations = []
    return connector


@pytest.fixture
def mock_api_connector():
    """Create mock API connector"""
    connector = MagicMock(spec=Connector)
    connector.connector_id = "test-api"
    connector.connector_type = ProviderType.API
    connector.transport_type = TransportType.HTTPS
    connector.base_url = "https://api.test.com"
    
    operation = MagicMock(spec=Operation)
    operation.operation_id = "test_operation"
    operation.operation_type = OperationType.READ
    
    connector.operations = [operation]
    return connector


@pytest.mark.asyncio
async def test_invoke_mcp_connector(adapter_service, mock_mcp_connector):
    """Test invoking MCP connector"""
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with patch('reinvention_ai_connectors.services.connector_adapter_service.MCPAdapter') as mock_adapter_class:
            mock_adapter = AsyncMock()
            mock_adapter.invoke_operation = AsyncMock(return_value={"result": "success"})
            mock_adapter.close = AsyncMock()
            mock_adapter_class.return_value = mock_adapter
            
            result = await adapter_service.invoke(
                connector_id="test-mcp",
                operation="test_tool",
                input_data={"param": "value"},
                token="test_token"
            )
            
            assert result == {"result": "success"}
            mock_adapter.invoke_operation.assert_called_once()
            mock_adapter.close.assert_called_once()


@pytest.mark.asyncio
async def test_invoke_connector_not_found(adapter_service):
    """Test invoking non-existent connector"""
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = None
        
        with pytest.raises(ValueError, match="Connector not found"):
            await adapter_service.invoke(
                connector_id="nonexistent",
                operation="test",
                input_data={},
                token="test_token"
            )


@pytest.mark.asyncio
async def test_invoke_with_version(adapter_service, mock_mcp_connector):
    """Test invoking connector with specific version"""
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with patch('reinvention_ai_connectors.services.connector_adapter_service.MCPAdapter') as mock_adapter_class:
            mock_adapter = AsyncMock()
            mock_adapter.invoke_operation = AsyncMock(return_value={"result": "success"})
            mock_adapter.close = AsyncMock()
            mock_adapter_class.return_value = mock_adapter
            
            result = await adapter_service.invoke(
                connector_id="test-mcp",
                operation="test_tool",
                input_data={},
                token="test_token",
                connector_version="1.0.0"
            )
            
            mock_get.assert_called_with(connector_id="test-mcp", version="1.0.0")


@pytest.mark.asyncio
async def test_invoke_execute_tools_operation(adapter_service, mock_mcp_connector):
    """Test invoking execute-tools operation"""
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with patch('reinvention_ai_connectors.services.connector_adapter_service.MCPAdapter') as mock_adapter_class:
            mock_adapter = AsyncMock()
            mock_adapter.invoke_operation = AsyncMock(return_value={"result": "success"})
            mock_adapter.close = AsyncMock()
            mock_adapter_class.return_value = mock_adapter
            
            await adapter_service.invoke(
                connector_id="test-mcp",
                operation="execute-tools",
                input_data={"tool_name": "search", "query": "test"},
                token="test_token"
            )
            
            # Should call with tool_name as operation
            mock_adapter.invoke_operation.assert_called_once()
            call_kwargs = mock_adapter.invoke_operation.call_args[1]
            assert call_kwargs["operation"] == "search"
            assert "tool_name" not in call_kwargs["input_data"]


@pytest.mark.asyncio
async def test_invoke_execute_tools_missing_tool_name(adapter_service, mock_mcp_connector):
    """Test execute-tools without tool_name raises error"""
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with pytest.raises(ValueError, match="tool_name"):
            await adapter_service.invoke(
                connector_id="test-mcp",
                operation="execute-tools",
                input_data={"query": "test"},
                token="test_token"
            )


def test_adapter_service_initialization(mock_db_session):
    """Test ConnectorAdapterService initialization"""
    service = ConnectorAdapterService(mock_db_session)
    assert service is not None
    assert service.db == mock_db_session
    assert service.catalog_db is not None


@pytest.mark.asyncio
async def test_invoke_operation_not_found(adapter_service, mock_api_connector):
    """Test invoking non-existent operation on connector"""
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_api_connector
        
        with pytest.raises(ValueError, match="Operation 'nonexistent' not supported"):
            await adapter_service.invoke(
                connector_id="test-api",
                operation="nonexistent",
                input_data={},
                token="test_token"
            )


@pytest.mark.asyncio
async def test_invoke_saas_connector_not_implemented(adapter_service):
    """Test invoking SaaS connector raises NotImplementedError"""
    mock_connector = MagicMock(spec=Connector)
    mock_connector.connector_id = "test-saas"
    mock_connector.connector_type = ProviderType.SAAS
    mock_connector.transport_type = TransportType.HTTPS
    
    operation = MagicMock(spec=Operation)
    operation.operation_id = "test_op"
    operation.operation_name = "Test Operation"
    mock_connector.operations = [operation]
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_connector
        
        with pytest.raises(NotImplementedError, match="SaaS adapter not yet implemented"):
            await adapter_service.invoke(
                connector_id="test-saas",
                operation="test_op",
                input_data={},
                token="test_token"
            )


@pytest.mark.asyncio
async def test_invoke_api_connector_not_implemented(adapter_service, mock_api_connector):
    """Test invoking API connector raises NotImplementedError"""
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_api_connector
        
        with pytest.raises(NotImplementedError, match="API adapter not yet implemented"):
            await adapter_service.invoke(
                connector_id="test-api",
                operation="test_operation",
                input_data={},
                token="test_token"
            )


@pytest.mark.asyncio
async def test_invoke_custom_connector_not_implemented(adapter_service):
    """Test invoking Custom connector raises NotImplementedError"""
    mock_connector = MagicMock(spec=Connector)
    mock_connector.connector_id = "test-custom"
    mock_connector.connector_type = ProviderType.CUSTOM
    mock_connector.transport_type = TransportType.HTTPS
    
    operation = MagicMock(spec=Operation)
    operation.operation_id = "test_op"
    operation.operation_name = "Test Operation"
    mock_connector.operations = [operation]
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_connector
        
        with pytest.raises(NotImplementedError, match="Custom adapter not yet implemented"):
            await adapter_service.invoke(
                connector_id="test-custom",
                operation="test_op",
                input_data={},
                token="test_token"
            )


@pytest.mark.asyncio
async def test_invoke_execute_tools_with_underscore(adapter_service, mock_mcp_connector):
    """Test invoking execute_tools operation with underscore variant"""
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with patch('reinvention_ai_connectors.services.connector_adapter_service.MCPAdapter') as mock_adapter_class:
            mock_adapter = AsyncMock()
            mock_adapter.invoke_operation = AsyncMock(return_value={"result": "success"})
            mock_adapter.close = AsyncMock()
            mock_adapter_class.return_value = mock_adapter
            
            await adapter_service.invoke(
                connector_id="test-mcp",
                operation="execute_tools",
                input_data={"tool_name": "search", "query": "test"},
                token="test_token"
            )
            
            # Should call with tool_name as operation
            call_kwargs = mock_adapter.invoke_operation.call_args[1]
            assert call_kwargs["operation"] == "search"


@pytest.mark.asyncio
async def test_invoke_stream_connector_not_found(adapter_service):
    """Test streaming with non-existent connector"""
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = None
        
        with pytest.raises(ValueError, match="Connector not found"):
            async for _ in adapter_service.invoke_stream(
                connector_id="nonexistent",
                operation="test",
                input_data={},
                token="test_token"
            ):
                pass


@pytest.mark.asyncio
async def test_invoke_stream_non_streaming_transport(adapter_service, mock_mcp_connector):
    """Test streaming with non-streaming transport type"""
    mock_mcp_connector.transport_type = TransportType.HTTPS
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with pytest.raises(ValueError, match="Streaming not supported for transport type"):
            async for _ in adapter_service.invoke_stream(
                connector_id="test-mcp",
                operation="test",
                input_data={},
                token="test_token"
            ):
                pass


@pytest.mark.asyncio
async def test_invoke_stream_non_mcp_connector(adapter_service, mock_api_connector):
    """Test streaming with non-MCP connector type"""
    mock_api_connector.transport_type = TransportType.STREAMABLE_HTTP
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_api_connector
        
        with pytest.raises(ValueError, match="Streaming not supported for connector type"):
            async for _ in adapter_service.invoke_stream(
                connector_id="test-api",
                operation="test",
                input_data={},
                token="test_token"
            ):
                pass


@pytest.mark.asyncio
async def test_invoke_stream_get_tools_operation(adapter_service, mock_mcp_connector):
    """Test streaming get-tools operation uses non-streaming path"""
    mock_mcp_connector.transport_type = TransportType.STREAMABLE_HTTP
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with patch('reinvention_ai_connectors.services.connector_adapter_service.MCPAdapter') as mock_adapter_class:
            mock_adapter = AsyncMock()
            mock_adapter.invoke_operation = AsyncMock(return_value={"tools": ["tool1", "tool2"]})
            mock_adapter.close = AsyncMock()
            mock_adapter_class.return_value = mock_adapter
            
            chunks = []
            async for chunk in adapter_service.invoke_stream(
                connector_id="test-mcp",
                operation="get-tools",
                input_data={},
                token="test_token"
            ):
                chunks.append(chunk)
            
            assert len(chunks) == 1
            assert chunks[0]["type"] == "result"
            assert chunks[0]["data"] == {"tools": ["tool1", "tool2"]}
            mock_adapter.close.assert_called_once()


@pytest.mark.asyncio
async def test_invoke_stream_get_tools_underscore_variant(adapter_service, mock_mcp_connector):
    """Test streaming get_tools operation with underscore variant"""
    mock_mcp_connector.transport_type = TransportType.SSE
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with patch('reinvention_ai_connectors.services.connector_adapter_service.MCPAdapter') as mock_adapter_class:
            mock_adapter = AsyncMock()
            mock_adapter.invoke_operation = AsyncMock(return_value={"tools": []})
            mock_adapter.close = AsyncMock()
            mock_adapter_class.return_value = mock_adapter
            
            chunks = []
            async for chunk in adapter_service.invoke_stream(
                connector_id="test-mcp",
                operation="get_tools",
                input_data={},
                token="test_token"
            ):
                chunks.append(chunk)
            
            assert len(chunks) == 1
            assert chunks[0]["type"] == "result"


@pytest.mark.asyncio
async def test_invoke_stream_execute_tools_with_tool_name(adapter_service, mock_mcp_connector):
    """Test streaming execute-tools operation extracts tool_name"""
    mock_mcp_connector.transport_type = TransportType.STREAMABLE_HTTP
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with patch('reinvention_ai_connectors.services.connector_adapter_service.MCPAdapter') as mock_adapter_class:
            mock_adapter = AsyncMock()
            
            async def mock_stream(operation, input_data, token):
                yield {"type": "chunk", "data": "test1"}
                yield {"type": "chunk", "data": "test2"}
            
            mock_adapter._invoke_streamable_http = mock_stream
            mock_adapter.close = AsyncMock()
            mock_adapter_class.return_value = mock_adapter
            
            chunks = []
            async for chunk in adapter_service.invoke_stream(
                connector_id="test-mcp",
                operation="execute-tools",
                input_data={"tool_name": "search", "query": "test"},
                token="test_token"
            ):
                chunks.append(chunk)
            
            assert len(chunks) == 2
            mock_adapter.close.assert_called_once()


@pytest.mark.asyncio
async def test_invoke_stream_execute_tools_missing_tool_name(adapter_service, mock_mcp_connector):
    """Test streaming execute-tools without tool_name raises error"""
    mock_mcp_connector.transport_type = TransportType.STREAMABLE_HTTP
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with pytest.raises(ValueError, match="tool_name"):
            async for _ in adapter_service.invoke_stream(
                connector_id="test-mcp",
                operation="execute-tools",
                input_data={"query": "test"},
                token="test_token"
            ):
                pass


@pytest.mark.asyncio
async def test_invoke_stream_success(adapter_service, mock_mcp_connector):
    """Test successful streaming operation"""
    mock_mcp_connector.transport_type = TransportType.STREAMABLE_HTTP
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with patch('reinvention_ai_connectors.services.connector_adapter_service.MCPAdapter') as mock_adapter_class:
            mock_adapter = AsyncMock()
            
            async def mock_stream(operation, input_data, token):
                yield {"type": "data", "content": "chunk1"}
                yield {"type": "data", "content": "chunk2"}
                yield {"type": "done"}
            
            mock_adapter._invoke_streamable_http = mock_stream
            mock_adapter.close = AsyncMock()
            mock_adapter_class.return_value = mock_adapter
            
            chunks = []
            async for chunk in adapter_service.invoke_stream(
                connector_id="test-mcp",
                operation="test_operation",
                input_data={"param": "value"},
                token="test_token"
            ):
                chunks.append(chunk)
            
            assert len(chunks) == 3
            assert chunks[0]["content"] == "chunk1"
            assert chunks[1]["content"] == "chunk2"
            assert chunks[2]["type"] == "done"
            mock_adapter.close.assert_called_once()


@pytest.mark.asyncio
async def test_invoke_stream_with_exception(adapter_service, mock_mcp_connector):
    """Test streaming with exception during stream"""
    mock_mcp_connector.transport_type = TransportType.STREAMABLE_HTTP
    
    with patch.object(adapter_service.catalog_db, 'get_connector_by_id', new=AsyncMock()) as mock_get:
        mock_get.return_value = mock_mcp_connector
        
        with patch('reinvention_ai_connectors.services.connector_adapter_service.MCPAdapter') as mock_adapter_class:
            mock_adapter = AsyncMock()
            
            async def mock_stream_error(operation, input_data, token):
                yield {"type": "data", "content": "chunk1"}
                raise Exception("Stream error")
            
            mock_adapter._invoke_streamable_http = mock_stream_error
            mock_adapter.close = AsyncMock()
            mock_adapter_class.return_value = mock_adapter
            
            chunks = []
            with pytest.raises(Exception, match="Stream error"):
                async for chunk in adapter_service.invoke_stream(
                    connector_id="test-mcp",
                    operation="test_op",
                    input_data={},
                    token="test_token"
                ):
                    chunks.append(chunk)
            
            # Should have received one chunk before error
            assert len(chunks) == 1
            # Close should still be called in finally block
            mock_adapter.close.assert_called_once()

