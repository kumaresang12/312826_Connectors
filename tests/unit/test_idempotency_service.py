"""
Unit tests for IdempotencyService.
"""

import pytest
from unittest.mock import MagicMock, patch

from reinvention_ai_connectors.services.idempotency_service import IdempotencyService
from reinvention_ai_connectors.schemas.invoke import InvokeResponse, Status, ExecutionMetadata
from datetime import datetime


@pytest.mark.asyncio
async def test_idempotency_service_get_cached_returns_none():
    """get_cached_response returns None (stub)."""
    with patch("reinvention_ai_connectors.services.idempotency_service.RedisClient", return_value=MagicMock()):
        with patch("reinvention_ai_connectors.services.idempotency_service.settings") as mock_settings:
            mock_settings.REDIS_IDEMPOTENCY_TTL = 3600
            svc = IdempotencyService()
    result = await svc.get_cached_response("key-1", "tenant-1", {"input": "data"})
    assert result is None


@pytest.mark.asyncio
async def test_idempotency_service_cache_response_no_raise():
    """cache_response completes without raising (stub)."""
    with patch("reinvention_ai_connectors.services.idempotency_service.RedisClient", return_value=MagicMock()):
        with patch("reinvention_ai_connectors.services.idempotency_service.settings") as mock_settings:
            mock_settings.REDIS_IDEMPOTENCY_TTL = 3600
            svc = IdempotencyService()
    meta = ExecutionMetadata(
        connector_id="c1",
        connector_version="1.0",
        operation="op1",
        region="US-EAST",
        started_at=datetime.utcnow(),
        completed_at=datetime.utcnow(),
        duration_ms=100,
        external_call_count=1,
    )
    resp = InvokeResponse(
        status=Status.SUCCESS,
        invocation_id="inv-1",
        trace_id="trace-1",
        policy_decision_id="policy-123",
        connector_execution_metadata=meta,
    )
    await svc.cache_response("key-1", "tenant-1", {"input": "data"}, resp)
