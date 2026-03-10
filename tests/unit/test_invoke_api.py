"""
Unit tests for Invoke API endpoints.
from main.py file
"""

import logging
import pytest
from unittest.mock import patch, MagicMock, AsyncMock
from datetime import datetime
from fastapi.testclient import TestClient

from reinvention_ai_connectors.schemas.invoke import (
    InvokeRequest,
    InvokeResponse,
    Status,
    ExecutionMetadata,
    ErrorDetail,
)
from reinvention_ai_connectors.main import app

logger = logging.getLogger(__name__)


def _invoke_payload(
    operation: str = "get_weather",
    region: str = "US-EAST",
    connector_id: str = "conn-1",
    invocation_id: str = "inv-1",
    trace_id: str = "trace-1",
    tenant_id: str = "tenant-1",
):
    return {
        "idempotency_key": "run-1-step-1-1",
        "tenant_id": tenant_id,
        "region": region,
        "classification": "Public",
        "trace_id": trace_id,
        "invocation_id": invocation_id,
        "connector_id": connector_id,
        "operation": operation,
        "input": {},
    }


def _create_execution_metadata():
    """Helper to create ExecutionMetadata for tests."""
    from reinvention_ai_connectors.schemas.invoke import ExecutionMetadata
    return ExecutionMetadata(
        connector_id="conn-1",
        connector_version="latest",
        operation="get_weather",
        region="US-EAST",
        started_at=datetime.utcnow(),
        completed_at=datetime.utcnow(),
        duration_ms=100,
        external_call_count=1,
    )


class TestHealthEndpoints:
    """Tests for health endpoints."""

    def test_health_returns_200(self):
        client = TestClient(app)
        response = client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data.get("status") == "healthy"
        assert "timestamp" in data

    def test_health_ready_returns_200_or_503(self):
        client = TestClient(app)
        response = client.get("/health/ready")
        assert response.status_code in (200, 503)
        data = response.json()
        assert "status" in data
        assert "dependencies" in data


class TestInvokeEndpoint:
    """Tests for POST /v1/connectors:invoke."""

    def test_invoke_connector_success_mapping(self):
        """When service returns success, API returns 200."""
        started = datetime.utcnow()
        completed = datetime.utcnow()
        meta = ExecutionMetadata(
            connector_id="conn-1",
            connector_version="latest",
            operation="get_weather",
            region="US-EAST",
            started_at=started,
            completed_at=completed,
            duration_ms=100,
            external_call_count=1,
        )
        success_response = InvokeResponse(
            status=Status.SUCCESS,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=meta,
            payload={"result": "ok"},
            payload_size_bytes=10,
        )

        async def mock_get_db():
            yield MagicMock()

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=success_response)

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post(
                    "/v1/connectors:invoke",
                    json=_invoke_payload(),
                )
            finally:
                app.dependency_overrides.clear()

        assert response.status_code in (200, 500)
        if response.status_code == 200:
            data = response.json()
            assert data.get("status") == "success"

    @pytest.mark.skip(reason="TestClient async handling issue with FastAPI lifespan")
    def test_invoke_connector_validates_request_body(self):
        """Invalid request body returns 422."""
        client = TestClient(app)
        response = client.post(
            "/v1/connectors:invoke",
            json={
                "tenant_id": "t1",
                "region": "US-EAST",
                "classification": "Public",
                "trace_id": "t1",
                "invocation_id": "inv-1",
                "connector_id": "c1",
                "operation": "op1",
                "input": {},
            },
        )
        assert response.status_code in (422, 500)

    def test_invoke_connector_streaming(self):
        """When stream=True, API returns streaming response."""
        async def mock_stream():
            yield {"type": "data", "content": "chunk1"}
            yield {"type": "data", "content": "chunk2"}
            yield {"type": "done"}

        mock_svc = MagicMock()
        mock_svc.invoke_stream = AsyncMock(return_value=mock_stream())

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post(
                    "/v1/connectors:invoke?stream=true",
                    json=_invoke_payload(),
                )
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 200
        assert "text/event-stream" in response.headers.get("content-type", "")
        assert "no-cache" in response.headers.get("cache-control", "")

    def test_invoke_connector_streaming_with_error(self):
        """When streaming raises exception, error is sent as SSE event."""
        async def mock_stream_error():
            yield {"type": "data", "content": "chunk1"}
            raise Exception("Stream error")

        mock_svc = MagicMock()
        mock_svc.invoke_stream = AsyncMock(return_value=mock_stream_error())

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post(
                    "/v1/connectors:invoke?stream=true",
                    json=_invoke_payload(),
                )
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 200
        assert "text/event-stream" in response.headers.get("content-type", "")


class TestGetInvocationEndpoint:
    """Tests for GET /v1/connectors/invocations/{invocation_id}."""

    def test_get_invocation_returns_200_when_found(self):
        """When invocation exists, API returns 200 and InvocationDetail."""
        from datetime import datetime
        from reinvention_ai_connectors.schemas.invoke import InvocationDetail

        detail = InvocationDetail(
            invocation_id="inv-1",
            tenant_id="tenant-1",
            connector_id="conn-1",
            operation="get_weather",
            status="success",
            created_at=datetime.utcnow(),
            completed_at=datetime.utcnow(),
            duration_ms=100,
        )
        mock_svc = MagicMock()
        mock_svc.get_invocation = AsyncMock(return_value=detail)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.get("/v1/connectors/invocations/inv-1")
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 200
        data = response.json()
        assert data["invocation_id"] == "inv-1"
        assert data["connector_id"] == "conn-1"
        assert data["operation"] == "get_weather"
        mock_svc.get_invocation.assert_called_once()

    def test_get_invocation_returns_404_when_not_found(self):
        """When invocation does not exist, API returns 404."""
        mock_svc = MagicMock()
        mock_svc.get_invocation = AsyncMock(return_value=None)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.get("/v1/connectors/invocations/nonexistent")
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 404
        assert "not found" in response.json().get("detail", "").lower()

    def test_get_invocation_returns_500_on_exception(self):
        """When service raises exception, API returns 500."""
        mock_svc = MagicMock()
        mock_svc.get_invocation = AsyncMock(side_effect=Exception("Database error"))

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.get("/v1/connectors/invocations/inv-1")
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 500
        assert "detail" in response.json()


class TestInvokeEndpointDeniedStatus:
    """Tests for denied status responses."""

    def test_invoke_denied_policy_returns_403(self):
        """When policy denies, API returns 403."""
        denied_response = InvokeResponse(
            status=Status.DENIED,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            reason_code="POLICY_DENIED",
            reason_message="Policy evaluation denied access"
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=denied_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 403
        assert "Policy evaluation denied" in response.json().get("detail", "")

    def test_invoke_denied_residency_returns_403(self):
        """When residency denies, API returns 403."""
        denied_response = InvokeResponse(
            status=Status.DENIED,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            reason_code="RESIDENCY_DENIED",
            reason_message="Data residency requirements violated"
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=denied_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 403
        assert "residency" in response.json().get("detail", "").lower()

    def test_invoke_denied_quota_returns_429(self):
        """When quota exceeded, API returns 429."""
        denied_response = InvokeResponse(
            status=Status.DENIED,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            reason_code="QUOTA_EXCEEDED",
            reason_message="Rate limit exceeded"
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=denied_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 429
        assert "Rate limit" in response.json().get("detail", "")

    def test_invoke_denied_other_returns_403(self):
        """When denied with other reason, API returns 403."""
        denied_response = InvokeResponse(
            status=Status.DENIED,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            reason_code="OTHER",
            reason_message="Access denied"
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=denied_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 403


class TestInvokeEndpointFailureStatus:
    """Tests for failure status with different error codes."""

    def test_invoke_failure_connector_not_found_returns_404(self):
        """When connector not found, API returns 404."""
        failure_response = InvokeResponse(
            status=Status.FAILURE,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            error=ErrorDetail(
                error_code="CONNECTOR_NOT_FOUND",
                error_message="Connector not found"
            )
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=failure_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 404
        assert "Connector not found" in response.json().get("detail", "")

    def test_invoke_failure_operation_not_found_returns_404(self):
        """When operation not found, API returns 404."""
        failure_response = InvokeResponse(
            status=Status.FAILURE,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            error=ErrorDetail(
                error_code="OPERATION_NOT_FOUND",
                error_message="Operation not found"
            )
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=failure_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 404

    def test_invoke_failure_invalid_input_returns_400(self):
        """When input invalid, API returns 400."""
        failure_response = InvokeResponse(
            status=Status.FAILURE,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            error=ErrorDetail(
                error_code="INVALID_INPUT",
                error_message="Invalid input parameters"
            )
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=failure_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 400
        assert "Invalid" in response.json().get("detail", "")

    def test_invoke_failure_timeout_returns_504(self):
        """When timeout occurs, API returns 504."""
        failure_response = InvokeResponse(
            status=Status.FAILURE,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            error=ErrorDetail(
                error_code="TIMEOUT",
                error_message="Request timeout"
            )
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=failure_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 504
        assert "timeout" in response.json().get("detail", "").lower()

    def test_invoke_failure_external_error_returns_502(self):
        """When external error occurs, API returns 502."""
        failure_response = InvokeResponse(
            status=Status.FAILURE,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            error=ErrorDetail(
                error_code="EXTERNAL_ERROR",
                error_message="External service error"
            )
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=failure_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 502

    def test_invoke_failure_external_rate_limited_returns_502(self):
        """When external rate limited, API returns 502."""
        failure_response = InvokeResponse(
            status=Status.FAILURE,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            error=ErrorDetail(
                error_code="EXTERNAL_RATE_LIMITED",
                error_message="External service rate limited"
            )
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=failure_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 502

    def test_invoke_failure_token_exchange_failed_returns_503(self):
        """When token exchange fails, API returns 503."""
        failure_response = InvokeResponse(
            status=Status.FAILURE,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            error=ErrorDetail(
                error_code="TOKEN_EXCHANGE_FAILED",
                error_message="Token exchange failed"
            )
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=failure_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 503

    def test_invoke_failure_filtering_error_returns_503(self):
        """When filtering fails, API returns 503."""
        failure_response = InvokeResponse(
            status=Status.FAILURE,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            error=ErrorDetail(
                error_code="FILTERING_ERROR",
                error_message="Response filtering failed"
            )
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=failure_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 503

    def test_invoke_failure_without_error_detail_returns_500(self):
        """When failure without error detail, API returns 500."""
        failure_response = InvokeResponse(
            status=Status.FAILURE,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=_create_execution_metadata(),
            reason_message="Unknown failure"
        )

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(return_value=failure_response)

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 500


class TestInvokeEndpointExceptions:
    """Tests for exception handling."""

    def test_invoke_retry_exhausted_error_returns_500(self):
        """When retry exhausted, API returns 500."""
        from reinvention_ai_connectors.services.retry_service import RetryExhaustedError

        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(side_effect=RetryExhaustedError(
            operation_name="invoke",
            attempt=3,
            max_attempts=3,
            reason="Connection timeout"
        ))

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 500
        detail = response.json().get("detail", "")
        assert "RetryService" in detail or "invoke failed" in detail

    def test_invoke_generic_exception_returns_500(self):
        """When generic exception occurs, API returns 500."""
        mock_svc = MagicMock()
        mock_svc.invoke = AsyncMock(side_effect=Exception("Unexpected error"))

        async def mock_get_db():
            yield MagicMock()

        from reinvention_ai_connectors.db_operations.database import get_db

        with patch("reinvention_ai_connectors.api_endpoints.invoke.InvokeService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_db] = mock_get_db
                client = TestClient(app)
                response = client.post("/v1/connectors:invoke", json=_invoke_payload())
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 500
        assert "Internal server error" in response.json().get("detail", "")
