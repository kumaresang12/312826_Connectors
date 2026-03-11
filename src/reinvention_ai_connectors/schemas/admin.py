"""
Pydantic models for Admin API
"""

from typing import List, Optional
from pydantic import BaseModel, Field


class AllowlistItem(BaseModel):
    """Allowlist item model"""
    connector_id: str
    connector_version: Optional[str] = None
    operations: Optional[List[str]] = None  # If None, all operations allowed
    restrictions: Optional[dict] = None


class TenantAllowlist(BaseModel):
    """Tenant allowlist model"""
    tenant_id: str
    allowlist: List[AllowlistItem] = Field(default_factory=list)

