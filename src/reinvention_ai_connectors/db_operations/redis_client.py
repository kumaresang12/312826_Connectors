"""
Redis client for caching and idempotency
"""

import json
import logging
from typing import Optional, Any
from redis.asyncio import Redis
from reinvention_ai_connectors.config import settings

logger = logging.getLogger(__name__)


class RedisClient:

    _instance = None
    _redis: Optional[Redis] = None
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(RedisClient, cls).__new__(cls)
        return cls._instance
    
    async def _ensure_connected(self) -> Redis:
        """Ensure Redis connection is established"""
        if self._redis is None:
            try:
                self._redis = await Redis.from_url(
                    settings.REDIS_URL,
                    decode_responses=True,
                    encoding='utf-8'
                )
                # Test the connection
                await self._redis.ping()
            except Exception as e:
                logger.error(f"Failed to connect to Redis: {str(e)}")
                raise
        return self._redis
    
    async def get(self, key: str) -> Optional[str]:
        """
        Get value from Redis
        
        Args:
            key: Redis key
            
        Returns:
            Value if found, None otherwise
        """
        try:
            redis = await self._ensure_connected()
            value = await redis.get(key)
            return value
        except Exception as e:
            logger.error(f"Redis GET failed for key {key}: {str(e)}", exc_info=True)
            return None
    
    async def set(self, key: str, value: str, ex: Optional[int] = None) -> bool:
        """
        Set value in Redis with optional TTL
        
        Args:
            key: Redis key
            value: Value to store
            ex: Expiration time in seconds
            
        Returns:
            True if successful, False otherwise
        """
        try:
            redis = await self._ensure_connected()
            await redis.set(key, value, ex=ex)
            return True
        except Exception as e:
            logger.error(f"Redis SET failed for key {key}: {str(e)}")
            return False
    
    async def exists(self, key: str) -> bool:
        try:
            redis = await self._ensure_connected()
            result = await redis.exists(key)
            return result > 0
        except Exception as e:
            logger.error(f"Redis EXISTS failed for key {key}: {str(e)}")
            return False
    
    async def delete(self, key: str) -> bool:
        try:
            redis = await self._ensure_connected()
            result = await redis.delete(key)
            return result > 0
        except Exception as e:
            return False
    
    async def get_json(self, key: str) -> Optional[dict]:
        """
        Get JSON value from Redis
        """
        value = await self.get(key)
        if value:
            try:
                result = json.loads(value)
                return result
            except json.JSONDecodeError as e:
                logger.error(f"Failed to decode JSON for key {key}: {str(e)}")
                return None
        return None
    
    async def set_json(self, key: str, value: dict, ex: Optional[int] = None) -> bool:
        """
        Set JSON value in Redis
        
        Args:
            key: Redis key
            value: Dict to serialize and store
            ex: Expiration time in seconds
            
        Returns:
            True if successful, False otherwise
        """
        try:
            json_str = json.dumps(value)
            result = await self.set(key, json_str, ex=ex)
            return result
        except (TypeError, ValueError) as e:
            logger.error(f"Failed to serialize JSON for key {key}: {str(e)}")
            return False
    
    async def flushdb(self) -> bool:
        """
        Delete all keys in the current database (use with caution!)
        
        Returns:
            True if successful, False otherwise
        """
        try:
            redis = await self._ensure_connected()
            await redis.flushdb()
            logger.warning("Redis FLUSHDB executed - all keys deleted")
            return True
        except Exception as e:
            logger.error(f"Redis FLUSHDB failed: {str(e)}")
            return False
    
    async def close(self) -> None:
        """
        Close Redis connection
        """
        if self._redis:
            try:
                await self._redis.close()
                self._redis = None
            except Exception as e:
                logger.error(f"Error closing Redis connection: {str(e)}")

