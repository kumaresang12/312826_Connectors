"""
Unit tests for RedisClient
"""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock
import json

from reinvention_ai_connectors.db_operations.redis_client import RedisClient


@pytest.fixture
def redis_client():
    """Create a fresh RedisClient instance for each test"""
    # Reset singleton
    RedisClient._instance = None
    RedisClient._redis = None
    return RedisClient()


@pytest.mark.asyncio
async def test_redis_client_singleton(redis_client):
    """Test RedisClient is a singleton"""
    another_instance = RedisClient()
    assert redis_client is another_instance


@pytest.mark.asyncio
async def test_ensure_connected_success(redis_client):
    """Test successful Redis connection"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client._ensure_connected()
        
        assert result is not None
        mock_redis.ping.assert_called_once()


@pytest.mark.asyncio
async def test_ensure_connected_failure(redis_client):
    """Test Redis connection failure"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis_class.from_url = AsyncMock(side_effect=Exception("Connection failed"))
        
        with pytest.raises(Exception, match="Connection failed"):
            await redis_client._ensure_connected()


@pytest.mark.asyncio
async def test_get_success(redis_client):
    """Test successful get operation"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.get = AsyncMock(return_value="test_value")
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        value = await redis_client.get("test_key")
        
        assert value == "test_value"
        mock_redis.get.assert_called_once_with("test_key")


@pytest.mark.asyncio
async def test_get_not_found(redis_client):
    """Test get operation when key does not exist"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        value = await redis_client.get("nonexistent_key")
        
        assert value is None


@pytest.mark.asyncio
async def test_get_exception(redis_client):
    """Test get operation handles exception gracefully"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.get = AsyncMock(side_effect=Exception("Redis error"))
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        value = await redis_client.get("test_key")
        
        assert value is None


@pytest.mark.asyncio
async def test_set_success(redis_client):
    """Test successful set operation"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.set = AsyncMock()
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.set("test_key", "test_value", ex=300)
        
        assert result is True
        mock_redis.set.assert_called_once_with("test_key", "test_value", ex=300)


@pytest.mark.asyncio
async def test_set_without_expiration(redis_client):
    """Test set operation without expiration"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.set = AsyncMock()
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.set("test_key", "test_value")
        
        assert result is True
        mock_redis.set.assert_called_once_with("test_key", "test_value", ex=None)


@pytest.mark.asyncio
async def test_set_exception(redis_client):
    """Test set operation handles exception"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.set = AsyncMock(side_effect=Exception("Redis error"))
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.set("test_key", "test_value")
        
        assert result is False


@pytest.mark.asyncio
async def test_exists_true(redis_client):
    """Test exists operation when key exists"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.exists = AsyncMock(return_value=1)
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.exists("test_key")
        
        assert result is True


@pytest.mark.asyncio
async def test_exists_false(redis_client):
    """Test exists operation when key does not exist"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.exists = AsyncMock(return_value=0)
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.exists("nonexistent_key")
        
        assert result is False


@pytest.mark.asyncio
async def test_delete_success(redis_client):
    """Test successful delete operation"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.delete = AsyncMock(return_value=1)
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.delete("test_key")
        
        assert result is True


@pytest.mark.asyncio
async def test_delete_not_found(redis_client):
    """Test delete operation when key does not exist"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.delete = AsyncMock(return_value=0)
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.delete("nonexistent_key")
        
        assert result is False


@pytest.mark.asyncio
async def test_get_json_success(redis_client):
    """Test successful get_json operation"""
    test_dict = {"key": "value", "number": 123}
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.get = AsyncMock(return_value=json.dumps(test_dict))
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.get_json("test_key")
        
        assert result == test_dict


@pytest.mark.asyncio
async def test_get_json_invalid(redis_client):
    """Test get_json with invalid JSON"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.get = AsyncMock(return_value="invalid json{")
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.get_json("test_key")
        
        assert result is None


@pytest.mark.asyncio
async def test_set_json_success(redis_client):
    """Test successful set_json operation"""
    test_dict = {"key": "value", "number": 123}
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.set = AsyncMock()
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.set_json("test_key", test_dict, ex=300)
        
        assert result is True
        mock_redis.set.assert_called_once()


@pytest.mark.asyncio
async def test_set_json_invalid_data(redis_client):
    """Test set_json with non-serializable data"""
    # Create a non-serializable object (e.g., function)
    def non_serializable():
        pass
    
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.set_json("test_key", {"func": non_serializable})
        
        assert result is False


@pytest.mark.asyncio
async def test_flushdb_success(redis_client):
    """Test successful flushdb operation"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.flushdb = AsyncMock()
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        result = await redis_client.flushdb()
        
        assert result is True
        mock_redis.flushdb.assert_called_once()


@pytest.mark.asyncio
async def test_close_connection(redis_client):
    """Test closing Redis connection"""
    with patch('reinvention_ai_connectors.db_operations.redis_client.Redis') as mock_redis_class:
        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.close = AsyncMock()
        mock_redis_class.from_url = AsyncMock(return_value=mock_redis)
        
        await redis_client._ensure_connected()
        await redis_client.close()
        
        mock_redis.close.assert_called_once()
        assert redis_client._redis is None
