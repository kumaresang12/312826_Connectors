"""
Admin API endpoints
"""

from fastapi import APIRouter, Depends, HTTPException, status

from reinvention_ai_connectors.schemas.admin import TenantAllowlist, AllowlistItem
from reinvention_ai_connectors.services.admin_service import AdminService
from reinvention_ai_connectors.services.auth_service import get_current_tenant, require_admin_role

router = APIRouter()


@router.get("/tenants/{tenant_id}/connectorPolicy", response_model=TenantAllowlist)
async def get_tenant_allowlist(
    tenant_id: str,
    current_tenant: str = Depends(get_current_tenant),
    _: None = Depends(require_admin_role),
):
    """
    Get tenant allowlist for connector policy
    """
    # TODO: Implement allowlist retrieval logic
    admin_service = AdminService()
    
    try:
        allowlist = await admin_service.get_tenant_allowlist(tenant_id, current_tenant)
        if not allowlist:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Allowlist for tenant {tenant_id} not found"
            )
        return allowlist
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@router.put("/tenants/{tenant_id}/connectorPolicy", response_model=TenantAllowlist)
async def update_tenant_allowlist(
    tenant_id: str,
    allowlist: TenantAllowlist,
    current_tenant: str = Depends(get_current_tenant),
    _: None = Depends(require_admin_role),
):
    """
    Update tenant allowlist for connector policy
    """
    # TODO: Implement allowlist update logic
    admin_service = AdminService()
    
    try:
        updated_allowlist = await admin_service.update_tenant_allowlist(tenant_id, allowlist, current_tenant)
        return updated_allowlist
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )

