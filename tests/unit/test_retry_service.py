"""
Unit tests for RetryService
"""

import pytest
from unittest.mock import AsyncMock, patch
import httpx

from reinvention_ai_connectors.services.retry_service import (
    RetryService,
    RetryExhaustedError,
    is_retryable_exception,
    HAS_TENACITY
)
from reinvention_ai_connectors.schemas.invoke import RetryPolicy

requires_tenacity = pytest.mark.skipif(
    not HAS_TENACITY,
    reason="tenacity is not installed",
)

def test_is_retryable_exception_http_status():
    """Test retryable HTTP status codes"""
    for status_code in [429, 500, 502, 503, 504]:
        response = httpx.Response(status_code=status_code, request=httpx.Request("GET", "http://test"))
        exc = httpx.HTTPStatusError("Error", request=response.request, response=response)
        assert is_retryable_exception(exc) is True


def test_is_retryable_exception_non_retryable_status():
    """Test non-retryable HTTP status codes"""
    response = httpx.Response(status_code=404, request=httpx.Request("GET", "http://test"))
    exc = httpx.HTTPStatusError("Error", request=response.request, response=response)
    assert is_retryable_exception(exc) is False


def test_is_retryable_exception_network_errors():
    """Test retryable network exceptions"""
    assert is_retryable_exception(httpx.ConnectError("Connection failed")) is True
    assert is_retryable_exception(httpx.ConnectTimeout("Timeout")) is True
    assert is_retryable_exception(httpx.ReadTimeout("Read timeout")) is True


def test_is_retryable_exception_non_retryable():
    """Test non-retryable exceptions"""
    assert is_retryable_exception(ValueError("Not retryable")) is False
    assert is_retryable_exception(KeyError("Not retryable")) is False


@pytest.mark.asyncio
async def test_execute_with_retry_success():
    """Test successful execution without retry"""
    service = RetryService()
    mock_coro = AsyncMock(return_value="success")
    
    result, retry_count = await service.execute_with_retry(mock_coro, operation_name="test_op")
    
    assert result == "success"
    assert retry_count == 0
    mock_coro.assert_called_once()


@pytest.mark.asyncio
@requires_tenacity
async def test_execute_with_retry_success_after_retries():
    """Test successful execution after retries"""
    service = RetryService(default_max_attempts=3)
    mock_coro = AsyncMock()
    mock_coro.side_effect = [
        httpx.ConnectTimeout("Timeout"),
        httpx.ConnectTimeout("Timeout"),
        "success"
    ]
    
    result, retry_count = await service.execute_with_retry(mock_coro, operation_name="test_op")
    
    assert result == "success"
    assert retry_count == 2
    assert mock_coro.call_count == 3


@pytest.mark.asyncio
@requires_tenacity
async def test_execute_with_retry_exhausted():
    """Test retry exhausted after max attempts"""
    service = RetryService(default_max_attempts=2)
    mock_coro = AsyncMock(side_effect=httpx.ConnectTimeout("Timeout"))
    
    with pytest.raises(RetryExhaustedError) as exc_info:
        await service.execute_with_retry(mock_coro, operation_name="test_op")
    
    assert "test_op" in str(exc_info.value)
    assert exc_info.value.max_attempts == 2


@pytest.mark.asyncio
async def test_execute_with_retry_custom_policy():
    """Test retry with custom policy"""
    service = RetryService()
    retry_policy = RetryPolicy(max_attempts=5, backoff_ms=500)
    mock_coro = AsyncMock(return_value="success")
    
    result, retry_count = await service.execute_with_retry(
        mock_coro,
        retry_policy=retry_policy,
        operation_name="test_op"
    )
    
    assert result == "success"
    assert retry_count == 0


@pytest.mark.asyncio
async def test_execute_with_retry_non_retryable_exception():
    """Test immediate failure for non-retryable exception"""
    service = RetryService(default_max_attempts=3)
    mock_coro = AsyncMock(side_effect=ValueError("Not retryable"))
    
    with pytest.raises(ValueError, match="Not retryable"):
        await service.execute_with_retry(mock_coro, operation_name="test_op")
    
    mock_coro.assert_called_once()


def test_retry_exhausted_error_attributes():
    """Test RetryExhaustedError attributes"""
    error = RetryExhaustedError("test_op", 3, 3, "Connection failed")
    
    assert error.operation_name == "test_op"
    assert error.attempt == 3
    assert error.max_attempts == 3
    assert error.reason == "Connection failed"
    assert "test_op" in str(error)
