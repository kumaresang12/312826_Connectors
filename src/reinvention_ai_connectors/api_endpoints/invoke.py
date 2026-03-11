"""
Invoke API endpoints
"""

import json
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
import logging

from reinvention_ai_connectors.schemas.invoke import (
    InvokeRequest,
    InvokeResponse,
    InvocationDetail,
    ErrorResponse,
)
from reinvention_ai_connectors.services.invoke_service import InvokeService
from reinvention_ai_connectors.services.auth_service import get_current_tenant
from reinvention_ai_connectors.services.retry_service import RetryExhaustedError
from reinvention_ai_connectors.db_operations.database import get_db
from reinvention_ai_connectors.config import settings

# Setting up logger
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

router = APIRouter()
security = HTTPBearer()


@router.post("/connectors:invoke", response_model=InvokeResponse, status_code=status.HTTP_200_OK)
async def invoke_connector(
    request: InvokeRequest,
    stream: bool = False,
    db: AsyncSession = Depends(get_db),
    _token: Optional[str] = Depends(get_current_tenant) if not settings.DISABLE_AUTH else None,
):
    """
    Invoke connector operation with full governance, policy enforcement,
    token exchange, and response filtering.

    Supports both regular and streaming responses via the 'stream' query parameter.

    Request Flow:
    1. Validate request envelope
    2. Check idempotency cache
    3. Evaluate policy (OPA)
    4. Exchange token (Vault)
    5. Invoke external system
    6. Filter response (PII redaction)
    7. Cache response
    8. Publish audit event
    """
    tenant_id = request.tenant_id if settings.DISABLE_AUTH else _token
    invoke_service = InvokeService(db)

    if stream:
        async def event_stream():
            """Generate SSE events from MCP streaming adapter"""
            try:
                async for chunk in invoke_service.invoke_stream(request, tenant_id):
                    yield f"data: {json.dumps(chunk)}\n\n"

            except Exception as e:
                error_chunk = {
                    "type": "error",
                    "error": {
                        "message": str(e),
                        "code": "STREAMING_ERROR"
                    }
                }
                yield f"data: {json.dumps(error_chunk)}\n\n"

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no"
            }
        )

    # Handle regular invocation
    try:
        response = await invoke_service.invoke(request, tenant_id)

        # Map response status to HTTP status codes
        if response.status == "success":
            return response
        elif response.status == "denied":
            # Policy denied or residency violation
            if response.reason_code in ["POLICY_DENIED", "RESIDENCY_DENIED"]:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=response.reason_message
                )
            elif response.reason_code == "QUOTA_EXCEEDED":
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=response.reason_message
                )
            else:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=response.reason_message or "Access denied"
                )
        elif response.status == "failure":
            # Map error codes to HTTP status codes
            if response.error:
                error_code = response.error.error_code

                if error_code in ["CONNECTOR_NOT_FOUND", "OPERATION_NOT_FOUND"]:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=response.error.error_message
                    )
                elif error_code == "INVALID_INPUT":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=response.error.error_message
                    )
                elif error_code == "TIMEOUT":
                    raise HTTPException(
                        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                        detail=response.error.error_message
                    )
                elif error_code in ["EXTERNAL_ERROR", "EXTERNAL_RATE_LIMITED"]:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail=response.error.error_message
                    )
                elif error_code in ["TOKEN_EXCHANGE_FAILED", "FILTERING_ERROR"]:
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail=response.error.error_message
                    )

            # Default internal error
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=response.reason_message or "Internal server error"
            )

        return response

    except HTTPException:
        # Re-raise HTTP exceptions
        raise
    except RetryExhaustedError as e:
        # Return retry warning message in response (same as logged)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )
    except Exception as e:
        # Catch-all for unexpected errors
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Internal server error: {str(e)}"
        )


@router.get(
    "/connectors/invocations/{invocation_id}",
    response_model=InvocationDetail,
    status_code=status.HTTP_200_OK
)
async def get_invocation(
    invocation_id: str,
    db: AsyncSession = Depends(get_db),
    _token: Optional[str] = Depends(get_current_tenant) if not settings.DISABLE_AUTH else None,
):
    """
    Get invocation status by invocation_id
    """
    tenant_id = None if settings.DISABLE_AUTH else _token

    invoke_service = InvokeService(db)

    try:
        invocation = await invoke_service.get_invocation(invocation_id, tenant_id)
        if not invocation:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Invocation {invocation_id} not found"
            )
        return invocation
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )