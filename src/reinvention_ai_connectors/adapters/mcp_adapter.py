import asyncio
import logging
import warnings
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, Optional

from fastmcp import Client
from fastmcp.client.logging import LogHandler
from fastmcp.client.progress import ProgressHandler
from reinvention_ai_connectors.schemas.catalog import TransportType
warnings.filterwarnings("ignore", message=".*streamable_http_client.*", category=DeprecationWarning)

logger = logging.getLogger(__name__)


class MCPAdapter:
    """Thin wrapper around fastmcp.Client to execute MCP tools."""

    def __init__(self, base_url: str, connector_id: str, transport_type: str):
        self.base_url = base_url.rstrip("/")
        self.connector_id = connector_id
        self.transport_type = transport_type

    def _endpoint(self) -> str:
        return self.base_url

    def _transport_label(self) -> str:
        return self.transport_type.value if isinstance(self.transport_type, TransportType) else str(self.transport_type)

    @asynccontextmanager
    async def _client(
        self,
        token: Optional[str] = None,
        progress_handler: Optional[ProgressHandler] = None,
        log_handler: Optional[LogHandler] = None,
    ) -> AsyncIterator[Client]:
        """Create and manage a fastmcp.Client for thif e selected transport."""
        auth_header = f"Bearer {token}" if token else None
        base_endpoint = self._endpoint()
        
        endpoints_to_try = [
            base_endpoint,
            f"{base_endpoint}/mcp"
        ]
        
        failed_attempts = []
        
        for i, endpoint in enumerate(endpoints_to_try):
            try:
                client = Client(
                    endpoint,
                    progress_handler=progress_handler,
                    log_handler=log_handler,
                    auth=auth_header,
                )
                async with client:
                    yield client
                    return 
                    
            except Exception as e:
                error_msg = str(e)
                error_type = type(e).__name__
                
                failed_attempts.append({
                    "endpoint": endpoint,
                    "error": f"{error_type}: {error_msg[:100]}"
                })
                
                is_last_endpoint = (i == len(endpoints_to_try) - 1)
                is_retryable = "Session terminated" in error_msg or "404" in error_msg or "Not Found" in error_msg
                
                if not is_last_endpoint and is_retryable:
                    logger.debug(f"Endpoint {endpoint} failed ({error_type}), trying next endpoint...")
                    continue
                else:
                    if not is_retryable:
                        logger.error(f"MCP connection failed with non-retryable error: {error_type}: {error_msg}")
                        raise
        
        logger.error(f"Failed to connect to any MCP endpoint:")
        for attempt in failed_attempts:
            logger.error(f"{attempt['endpoint']}: {attempt['error']}")
        
        raise Exception(
            f"MCP connection failed to all endpoints. Tried: {', '.join(endpoints_to_try)}. "
            f"Last error: {failed_attempts[-1]['error']}"
        ) from Exception(failed_attempts[-1]['error'])

    async def invoke_operation(
        self,
        operation: str,
        input_data: Dict[str, Any],
        token: str,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Invoke an MCP tool or list tools (non-streaming)."""
        logger.info(f"MCP adapter invoke_operation called - operation: {operation}, input_data keys: {list(input_data.keys()) if input_data else 'None'}")
        logger.debug(f"MCP adapter input_data: {input_data}")

        # Normalize list-tools aliases
        if operation in ["get-tools", "get_tools"]:
            async with self._client(token, **kwargs) as client:
                tools = await client.list_tools()
                # Convert tool objects to plain dicts for API responses
                def _to_dict(obj: Any) -> Dict[str, Any]:
                    if hasattr(obj, "model_dump"):
                        return obj.model_dump()
                    if hasattr(obj, "dict"):
                        return obj.dict()
                    return dict(obj.__dict__)

                serialized = [_to_dict(t) for t in tools]
                return {"status": "success", "data": {"tools": serialized}, "transport": self._transport_label()}
        
        # Standard tool execution
        async with self._client(token, **kwargs) as client:
            try:
                result = await client.call_tool(operation, input_data)
            except Exception as e:
                logger.error(f"MCP tool call failed - operation: {operation}, input_data: {input_data}, error: {str(e)}")
                raise
            tool_output = None
            if result.content:
                # Extract text from content blocks
                content_texts = []
                for block in result.content:
                    if hasattr(block, 'text'):
                        content_texts.append(block.text)
                tool_output = content_texts[0] if len(content_texts) == 1 else content_texts
            elif result.data is not None:
                tool_output = result.data
            
            return {
                "status": "success",
                "data": tool_output,
                "transport": self._transport_label(),
            }

    async def _invoke_streamable_http(
        self,
        operation: str,
        input_data: Dict[str, Any],
        token: str,
        **kwargs: Any,
    ) -> AsyncIterator[Dict[str, Any]]:
        """Stream progress and final result using fastmcp.Client.

        Yields dicts shaped as:
        - {"type": "progress", "progress": float, "total": float | None, "message": str | None}
        - {"type": "result", "data": Any}
        - {"type": "error", "error": str}
        """
        progress_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()

        async def progress_handler(progress: float, total: float | None, message: str | None):
            await progress_queue.put({
                "type": "progress",
                "progress": progress,
                "total": total,
                "message": message,
            })

        async with self._client(token, progress_handler=progress_handler, **kwargs) as client:
            call_task = asyncio.create_task(client.call_tool(operation, input_data))

            try:
                while True:
                    if call_task.done() and progress_queue.empty():
                        break

                    try:
                        update = await asyncio.wait_for(progress_queue.get(), timeout=0.1)
                        yield update
                        progress_queue.task_done()
                    except asyncio.TimeoutError:
                        pass

                result = await call_task
                
                # Extract the actual data from the result
                tool_output = None
                if result.content:
                    # Extract text from content blocks
                    content_texts = []
                    for block in result.content:
                        if hasattr(block, 'text'):
                            content_texts.append(block.text)
                    tool_output = content_texts[0] if len(content_texts) == 1 else content_texts
                elif result.data is not None:
                    tool_output = result.data
                
                yield {"type": "result", "data": tool_output}

            except Exception as exc:
                yield {"type": "error", "error": str(exc)}
                raise

    async def close(self) -> None:
        """No-op close for compatibility with existing call sites."""
        return None
