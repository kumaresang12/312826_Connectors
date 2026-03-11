"""
Connector adapter service - Invoke external connector adapters
Routes to appropriate adapter based on connector type and transport
"""

from typing import Dict, Any, AsyncIterator
import logging
from sqlalchemy.ext.asyncio import AsyncSession

from reinvention_ai_connectors.db_operations.catalog_db import CatalogDB
from reinvention_ai_connectors.schemas.catalog import ProviderType, TransportType
from reinvention_ai_connectors.adapters.mcp_adapter import MCPAdapter

logger = logging.getLogger(__name__)


class ConnectorAdapterService:
    """Service for invoking connector adapters"""
    
    def __init__(self, db: AsyncSession):
        self.db = db
        self.catalog_db = CatalogDB(db)
    
    async def invoke(
        self,
        connector_id: str,
        operation: str,
        input_data: Dict[str, Any],
        token: str,
        connector_version: str = "latest",
        **kwargs
    ) -> Dict[str, Any]:
        """
        Invoke external connector adapter
        
        Flow:
        1. Load connector descriptor from catalog
        2. Validate input against operation schema
        3. Route to appropriate adapter based on connector type
        4. Invoke adapter with token
        5. Return response
        
        Args:
            connector_id: Connector identifier (e.g., 'salesforce-rest')
            operation: Operation name (e.g., 'query_contacts')
            input_data: Input data for the operation=
            token: Authentication token (already exchanged)
            connector_version: Connector version (default: 'latest')
            **kwargs: Additional arguments
            
        Returns:
            Response from the connector adapter
            
        Raises:
            ValueError: If connector not found or invalid
            Exception: If invocation fails
        """
        try:
            # 1. Fetch connector descriptor from catalog
            logger.info(f"Fetching connector descriptor: {connector_id}@{connector_version}")
            connector = await self.catalog_db.get_connector_by_id(
                connector_id=connector_id,
                version=connector_version
            )
            
            if not connector:
                raise ValueError(f"Connector not found: {connector_id}@{connector_version}")
                        
            if connector.connector_type == ProviderType.MCP:
                actual_operation = operation
                actual_input = input_data.copy() if input_data else {}
                
                if operation in ["execute-tools", "execute_tools"]:
                    if 'tool_name' not in input_data:
                        raise ValueError("input_data must contain 'tool_name' key for execute-tools")
                    actual_operation = input_data['tool_name']
                    actual_input = {k: v for k, v in input_data.items() if k != 'tool_name'}
                
                mcp_adapter = MCPAdapter(
                    base_url=connector.base_url,
                    connector_id=connector.connector_id,
                    transport_type=connector.transport_type
                )
                try:
                    response = await mcp_adapter.invoke_operation(
                        operation=actual_operation,
                        input_data=actual_input,
                        token=token
                    )
                    logger.info(f"Successfully invoked operation '{actual_operation}' on {connector.connector_id}")
                    return response
                finally:
                    await mcp_adapter.close()

            # 2. Validate operation exists in connector
            operation_descriptor = None
            for op in connector.operations:
                if op.operation_id == operation:
                    operation_descriptor = op
                    break
            
            if not operation_descriptor:
                raise ValueError(f"Operation '{operation}' not supported by connector '{connector_id}'")
            
            logger.info(f"Operation found: {operation_descriptor.operation_name}")
            
            # 3. Route to appropriate adapter based on connector type
            if connector.connector_type == ProviderType.SAAS:
                logger.info("Routing to SaaS adapter")
                # TODO: Implement SaaS adapter
                raise NotImplementedError("SaaS adapter not yet implemented")
            
            elif connector.connector_type == ProviderType.API:
                logger.info("Routing to API adapter")
                # TODO: Implement API adapter
                raise NotImplementedError("API adapter not yet implemented")
            
            elif connector.connector_type == ProviderType.CUSTOM:
                logger.info("Routing to Custom adapter")
                # TODO: Implement Custom adapter
                raise NotImplementedError("Custom adapter not yet implemented")
            
            else:
                raise ValueError(f"Unsupported connector type: {connector.connector_type}")
        
        except Exception as e:
            logger.error(f"Connector adapter invocation failed: {str(e)}")
            raise
    
    async def invoke_stream(
        self,
        connector_id: str,
        operation: str,
        input_data: Dict[str, Any],
        token: str,
        connector_version: str = "latest",
        **kwargs
    ) -> AsyncIterator[Dict[str, Any]]:
        """
        Invoke external connector adapter with streaming response.
        
        This is specifically for streamable-http transport which returns
        an async generator of chunks.
        
        Args:
            connector_id: Connector identifier
            operation: Operation name or tool name
            input_data: Input data for the operation
            token: Authentication token
            connector_version: Connector version (default: 'latest')
            **kwargs: Additional arguments
            
        Yields:
            Dict chunks from the streaming response
            
        Raises:
            ValueError: If connector not found or doesn't support streaming
            Exception: If invocation fails
        """
        try:
            # Fetch connector descriptor
            logger.info(f"Fetching connector descriptor: {connector_id}@{connector_version}")
            connector = await self.catalog_db.get_connector_by_id(
                connector_id=connector_id,
                version=connector_version
            )
            
            if not connector:
                raise ValueError(f"Connector not found: {connector_id}@{connector_version}")
            
            if connector.transport_type not in (TransportType.STREAMABLE_HTTP, TransportType.SSE):
                raise ValueError(
                    f"Streaming not supported for transport type: {connector.transport_type}. "
                    "Only 'streamable-http' and 'sse' transports support streaming."
                )
            
            # Only MCP connectors support streaming currently
            if connector.connector_type != ProviderType.MCP:
                raise ValueError(
                    f"Streaming not supported for connector type: {connector.connector_type}. "
                    "Only MCP connectors support streaming."
                )
            
            logger.info(f"Initializing streaming MCP adapter for: {connector_id}")
            
            # Handle get-tools operation - doesn't support streaming, use non-streaming path
            if operation in ["get-tools", "get_tools"]:
                logger.info(f"get-tools operation doesn't support streaming, using non-streaming path")
                mcp_adapter = MCPAdapter(
                    base_url=connector.base_url,
                    connector_id=connector.connector_id,
                    transport_type=connector.transport_type
                )
                try:
                    response = await mcp_adapter.invoke_operation(
                        operation=operation,
                        input_data=input_data,
                        token=token
                    )
                    # Yield the result in streaming format
                    yield {"type": "result", "data": response}
                    return
                finally:
                    await mcp_adapter.close()
            
            # Initialize MCP adapter
            mcp_adapter = MCPAdapter(
                base_url=connector.base_url,
                connector_id=connector.connector_id,
                transport_type=connector.transport_type
            )
            
            try:
                # Handle special execute-tools operation (support both formats)
                if operation in ["execute-tools", "execute_tools"]:
                    if 'tool_name' not in input_data:
                        raise ValueError("input_data must contain 'tool_name' key for execute-tools")
                    
                    tool_name = input_data.pop('tool_name')
                    operation = tool_name
                
                # Stream from MCP adapter
                logger.info(f"Streaming operation: {operation}")
                async for chunk in mcp_adapter._invoke_streamable_http(
                    operation=operation,
                    input_data=input_data,
                    token=token
                ):
                    yield chunk
                
                logger.info(f"Streaming completed for {connector_id}:{operation}")
            
            finally:
                await mcp_adapter.close()
        
        except Exception as e:
            logger.error(f"Streaming invocation failed: {str(e)}")
            raise
    
    
