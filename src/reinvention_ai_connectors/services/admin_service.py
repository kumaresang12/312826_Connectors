"""
Admin service - Business logic for admin operations
"""

from reinvention_ai_connectors.schemas.admin import TenantAllowlist
from reinvention_ai_connectors.db_operations.admin_db import AdminDB


class AdminService:
    """Service for admin operations"""
    
    def __init__(self):
        self.admin_db = AdminDB()
    
    async def get_tenant_allowlist(self, tenant_id: str, current_tenant: str) -> TenantAllowlist:
        """
        Get tenant allowlist for connector policy
        """
        # TODO: Implement allowlist retrieval
        # Verify admin access to target tenant
        return await self.admin_db.get_tenant_allowlist(tenant_id)
    
    async def update_tenant_allowlist(
        self,
        tenant_id: str,
        allowlist: TenantAllowlist,
        current_tenant: str
    ) -> TenantAllowlist:
        """
        Update tenant allowlist for connector policy
        """
        # TODO: Implement allowlist update
        # Verify admin access
        # Validate allowlist items
        # Update database
        return await self.admin_db.update_tenant_allowlist(tenant_id, allowlist)

