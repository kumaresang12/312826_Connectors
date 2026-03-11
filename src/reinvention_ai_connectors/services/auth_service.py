"""
Authentication and authorization service
"""

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from typing import Optional

from reinvention_ai_connectors.config import settings

security = HTTPBearer()


async def get_current_tenant(
    credentials: HTTPAuthorizationCredentials = Depends(security)
) -> str:
    """
    Extract tenant_id from JWT token
    """
    # TODO: Implement JWT validation and tenant extraction
    # 1. Validate JWT token
    # 2. Extract tenant_id from token claims
    # 3. Verify token signature
    
    token = credentials.credentials
    # Placeholder: Extract tenant_id from token
    # In real implementation, decode JWT and extract claims
    tenant_id = "default_tenant"  # TODO: Replace with actual token parsing
    
    return tenant_id


async def require_admin_role(
    tenant_id: str = Depends(get_current_tenant)
) -> None:
    """
    Check if current user has admin role
    """
    # TODO: Implement admin role check
    # Extract roles from JWT token
    # Check if 'admin' role is present
    
    # Placeholder: Always allow for now
    # In real implementation, check JWT claims for admin role
    pass

