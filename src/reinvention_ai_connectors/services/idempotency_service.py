"""
Idempotency service - Cache management for idempotent requests
"""

import hashlib
import json
import logging
from typing import Optional, Dict, Any
from reinvention_ai_connectors.schemas.invoke import InvokeResponse
from reinvention_ai_connectors.config import settings
from reinvention_ai_connectors.db_operations.redis_client import RedisClient

logger = logging.getLogger(__name__)


class IdempotencyService:
    """Service for idempotency caching"""
    
    def __init__(self):
        self.redis_client = RedisClient()
        self.ttl = settings.REDIS_IDEMPOTENCY_TTL
    
    def _generate_cache_key(
        self,
        tenant_id: str,
        idempotency_key: str,
        payload: Dict[str, Any]
    ) -> str:
        """
        Args:
            tenant_id: Tenant identifier
            idempotency_key: Client-provided idempotency key
            payload: Full invoke payload (idempotency-aware hashing)
            
        Returns:
            Redis key in format: idempotency:{tenant_id}:{hash}
            where hash = sha256(idempotency_key + sha256(input))
        """
        # Step 1: Hash the entire payload (sort keys for consistent hashing)
        payload_json = json.dumps(payload, sort_keys=True, separators=(',', ':'))
        payload_hash = hashlib.sha256(payload_json.encode('utf-8')).hexdigest()
        
        # Step 2: Combine idempotency_key + payload_hash
        combined = f"{idempotency_key}:{payload_hash}"
        combined_hash = hashlib.sha256(combined.encode('utf-8')).hexdigest()
        
        # Step 3: Add tenant prefix for isolation
        cache_key = f"idempotency:{tenant_id}:{combined_hash}"
        
        return cache_key
    
    async def get_cached_response(
        self,
        idempotency_key: str,
        tenant_id: str,
        payload: Dict[str, Any]
    ) -> Optional[InvokeResponse]:
        """
        """
        cache_key = self._generate_cache_key(tenant_id, idempotency_key, payload)
        
        try:
            cached_data = await self.redis_client.get_json(cache_key)
            
            if cached_data:
                try:
                    response = InvokeResponse(**cached_data)
                    return response
                except Exception as deserialize_error:
                    logger.error(f"Failed to deserialize cached response: {str(deserialize_error)}")
                    logger.error(f"Cached data keys: {list(cached_data.keys())}")
                    return None
            
            return None
            
        except Exception as e:
            logger.error(f"Failed to retrieve cached response: {str(e)}", exc_info=True)
            return None
    
    async def cache_response(
        self,
        idempotency_key: str,
        tenant_id: str,
        payload: Dict[str, Any],
        response: InvokeResponse
    ) -> bool:
        """
        Cache response for idempotency (input-aware).
        
        Per ADR-002: Cache key includes input hash to ensure
        same key + same input → same cached response.
        
        Args:
            idempotency_key: Client-provided idempotency key
            tenant_id: Tenant identifier
            input_data: Operation input data (used in cache key hash)
            response: InvokeResponse to cache
            
        Returns:
            True if caching successful, False otherwise
        """
        cache_key = self._generate_cache_key(tenant_id, idempotency_key, payload)
        
        try:
            logger.info(f"Caching response for idempotency key: {idempotency_key} (TTL: {self.ttl}s)")
            
            # Serialize InvokeResponse to dict
            response_dict = response.model_dump(mode='json')
            
            # Store in Redis with TTL
            success = await self.redis_client.set_json(
                key=cache_key,
                value=response_dict,
                ex=self.ttl
            )
            
            if success:
                logger.info(f"Successfully cached response for key: {idempotency_key}")
            else:
                logger.warning(f"Failed to cache response for key: {idempotency_key}")
            
            return success
            
        except Exception as e:
            logger.error(f"Failed to cache response: {str(e)}")
            # Fail open - don't block the response
            return False

