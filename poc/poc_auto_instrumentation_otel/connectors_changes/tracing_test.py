"""
Test endpoint for distributed tracing between Connector and Tools API
"""

import logging
from typing import Dict, Any
from fastapi import APIRouter, HTTPException, status
import httpx

from reinvention_ai_connectors.config import settings

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/test/tools-trace")
async def test_tools_api_tracing():
    """
    Test endpoint to verify distributed tracing between Connector and Tools API.

    This endpoint:
    1. Makes an HTTP call from Connector to Tools API health endpoint
    2. Tests trace context propagation across service boundaries
    3. Allows verification of end-to-end tracing in Jaeger

    **Expected Trace Structure:**
    - Parent Span: connectors service (GET /v1/test/tools-trace)
    - Child Span: tools-api service (GET /health)
    - Both spans should have the same trace_id

    **Returns:**
    - Status of Tools API
    - Trace information for verification
    - Response time metrics

    **Use Cases:**
    - Testing OpenTelemetry auto-instrumentation
    - Verifying trace context propagation
    - Validating distributed tracing setup
    """
    logger.info("Testing distributed tracing to Tools API")

    try:
        # Create HTTP client with timeout
        async with httpx.AsyncClient(
            timeout=float(settings.TOOLS_API_TIMEOUT)
        ) as client:
            # Make request to Tools API health endpoint
            # OpenTelemetry auto-instrumentation will:
            # 1. Create a span for this HTTP call
            # 2. Inject trace context into HTTP headers (traceparent, tracestate)
            # 3. Link this span to the parent span (this endpoint)
            tools_health_url = f"{settings.TOOLS_API_URL}/health"

            logger.info(f"Calling Tools API at: {tools_health_url}")
            response = await client.get(tools_health_url)
            response.raise_for_status()

            tools_response = response.json()

            # Return test results
            return {
                "status": "success",
                "message": "Successfully called Tools API - check Jaeger for distributed trace",
                "connector_service": {
                    "name": "connectors",
                    "endpoint": "/v1/test/tools-trace",
                    "region": settings.REGION,
                },
                "tools_api_response": {
                    "status": tools_response.get("status"),
                    "region": tools_response.get("region"),
                    "url": tools_health_url,
                    "http_status": response.status_code,
                },
                "tracing_info": {
                    "trace_context_propagated": True,
                    "expected_trace_structure": {
                        "parent_span": "connectors: GET /v1/test/tools-trace",
                        "child_span": "tools-api: GET /health",
                    },
                    "jaeger_ui": "http://localhost:16686 (or your Jaeger URL)",
                    "search_tip": "Search for service 'connectors' or 'tools-api' in Jaeger",
                },
            }

    except httpx.TimeoutException as e:
        logger.error(f"Timeout calling Tools API: {e}")
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail={
                "status": "error",
                "error_code": "TOOLS_API_TIMEOUT",
                "message": f"Tools API did not respond within {settings.TOOLS_API_TIMEOUT}s",
                "tools_api_url": settings.TOOLS_API_URL,
            },
        )

    except httpx.ConnectError as e:
        logger.error(f"Connection error to Tools API: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "status": "error",
                "error_code": "TOOLS_API_UNREACHABLE",
                "message": "Could not connect to Tools API - is it running?",
                "tools_api_url": settings.TOOLS_API_URL,
                "hint": "Check if Tools API container is running and on the same network",
            },
        )

    except httpx.HTTPStatusError as e:
        logger.error(
            f"Tools API returned error {e.response.status_code}: {e.response.text}"
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "status": "error",
                "error_code": "TOOLS_API_ERROR",
                "message": f"Tools API returned error: {e.response.status_code}",
                "tools_api_response": e.response.text,
            },
        )

    except Exception as e:
        logger.exception("Unexpected error testing Tools API tracing")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "error",
                "error_code": "INTERNAL_ERROR",
                "message": f"Unexpected error: {str(e)}",
            },
        )


@router.get("/test/tools-trace/readiness")
async def test_tools_api_readiness_tracing():
    """
    Test distributed tracing with Tools API readiness endpoint.

    Similar to /test/tools-trace but calls the /health/ready endpoint
    which checks multiple dependencies, creating a more complex trace.

    **Expected Trace Structure:**
    - Parent Span: connectors service (GET /v1/test/tools-trace/readiness)
    - Child Span: tools-api service (GET /health/ready)
    - Grandchild Spans: database, redis, s3 checks (if instrumented)

    **Returns:**
    - Detailed status of Tools API dependencies
    - Trace information
    """
    logger.info(
        "Testing distributed tracing to Tools API readiness endpoint"
    )

    try:
        async with httpx.AsyncClient(
            timeout=float(settings.TOOLS_API_TIMEOUT)
        ) as client:
            tools_ready_url = f"{settings.TOOLS_API_URL}/health/ready"

            logger.info(
                f"Calling Tools API readiness at: {tools_ready_url}"
            )
            response = await client.get(tools_ready_url)

            tools_response = response.json()

            return {
                "status": "success",
                "message": "Successfully called Tools API readiness check - check Jaeger for distributed trace",
                "connector_service": {
                    "name": "connectors",
                    "endpoint": "/v1/test/tools-trace/readiness",
                },
                "tools_api_response": {
                    "status": tools_response.get("status"),
                    "dependencies": tools_response.get("dependencies", {}),
                    "url": tools_ready_url,
                    "http_status": response.status_code,
                },
                "tracing_info": {
                    "trace_context_propagated": True,
                    "note": "This endpoint may create additional spans for dependency checks",
                },
            }

    except Exception as e:
        logger.exception("Error testing Tools API readiness tracing")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "error",
                "error_code": "INTERNAL_ERROR",
                "message": f"Error: {str(e)}",
            },
        )
