from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from reinvention_ai_connectors.schemas.catalog import (
    ConnectorDescriptor,
    ConnectorRegistrationResponse,
    ConnectorSearchRequest,
    DeprecateVersionRequest,
    DeprecateVersionResponse,
    ErrorResponse,
)
from reinvention_ai_connectors.services.catalog_service import CatalogService
from reinvention_ai_connectors.db_operations.database import get_db

router = APIRouter()


def get_catalog_service(db: AsyncSession = Depends(get_db)) -> CatalogService:
    """Dependency to get catalog service"""
    return CatalogService(db)


@router.post(
    "/connectors",
    response_model=ConnectorRegistrationResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"model": ErrorResponse, "description": "Connector already exists"},
        400: {"model": ErrorResponse, "description": "Invalid request"},
    }
)
async def register_connector(
    connector: ConnectorDescriptor,
    catalog_service: CatalogService = Depends(get_catalog_service),
):
    """
    Register a new connector in the catalog
    
    **Required fields:**
    - connector_id: Unique identifier (e.g., "salesforce-rest")
    - connector_name: Human-readable name
    - version: SemVer format (e.g., "1.0.0")
    - provider: Provider name (e.g., "Salesforce")
    - operations: List of supported operations (at least one required)
    - regions_supported: List of regions (e.g., ["US-EAST"])
    - auth_type: Authentication type (oauth2, api_key, basic, none)
    - description: Connector description
    
    **Returns:**
    - 201: Connector registered successfully
    - 400: Invalid request (validation failed)
    - 409: Connector version already exists
    """
    try:
        result = await catalog_service.register_connector(
            connector=connector,
            changed_by="api-user"  # TODO: Get from JWT token
        )
        return result
    except ValueError as e:
        # Duplicate connector or validation error
        if "already exists" in str(e):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "status": "error",
                    "error_code": "CONNECTOR_ALREADY_EXISTS",
                    "message": str(e)
                }
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "status": "error",
                    "error_code": "INVALID_REQUEST",
                    "message": str(e)
                }
            )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "error",
                "error_code": "INTERNAL_ERROR",
                "message": f"Failed to register connector: {str(e)}"
            }
        )


@router.get(
    "/connectors",
    response_model=List[ConnectorDescriptor],
    responses={
        200: {"description": "List of connectors"},
    }
)
async def list_connectors(
    provider: Optional[str] = Query(None, description="Filter by provider"),
    connector_status: Optional[str] = Query(
        None,
        alias="status",
        description="Filter by status",
        enum=["active", "deprecated", "retired"]
    ),
    limit: int = Query(20, ge=1, le=100, description="Number of results"),
    offset: int = Query(0, ge=0, description="Pagination offset"),
    catalog_service: CatalogService = Depends(get_catalog_service),
):
    """
    List connectors with optional filters
    
    **Query Parameters:**
    - provider: Filter by provider name (e.g., "Salesforce")
    - status: Filter by status (active, deprecated, retired)
    - limit: Number of results to return (default: 20, max: 100)
    - offset: Pagination offset (default: 0)
    
    **Returns:**
    - 200: List of connector descriptors
    """
    try:
        connectors = await catalog_service.list_connectors(
            provider=provider,
            status=connector_status,
            limit=limit,
            offset=offset
        )
        return connectors
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail={
                "status": "error",
                "error_code": "INTERNAL_ERROR",
                "message": f"Failed to list connectors: {str(e)}"
            }
        )


@router.get(
    "/connectors/{connector_id}",
    response_model=ConnectorDescriptor,
    responses={
        200: {"description": "Connector details"},
        404: {"model": ErrorResponse, "description": "Connector not found"},
    }
)
async def get_connector(
    connector_id: str,
    version: Optional[str] = Query(None, description="Specific version (defaults to latest active)"),
    catalog_service: CatalogService = Depends(get_catalog_service),
):
    """
    Get connector details by connector_id
    
    **Path Parameters:**
    - connector_id: Connector identifier (e.g., "salesforce-rest")
    
    **Query Parameters:**
    - version: Specific version to retrieve (if omitted, returns latest active version)
    
    **Returns:**
    - 200: Connector descriptor with all operations
    - 404: Connector not found
    """
    try:
        connector = await catalog_service.get_connector(
            connector_id=connector_id,
            version=version
        )
        
        if not connector:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "status": "error",
                    "error_code": "CONNECTOR_NOT_FOUND",
                    "message": f"Connector '{connector_id}' not found" + (f" (version: {version})" if version else "")
                }
            )
        
        return connector
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "error",
                "error_code": "INTERNAL_ERROR",
                "message": f"Failed to get connector: {str(e)}"
            }
        )


@router.post(
    "/connectors:search",
    response_model=List[ConnectorDescriptor],
    responses={
        200: {"description": "Search results"},
    }
)
async def search_connectors(
    search_request: ConnectorSearchRequest,
    catalog_service: CatalogService = Depends(get_catalog_service),
):
    """
    Advanced search for connectors with multiple filters
    
    **Request Body:**
    ```json
    {
      "filters": {
        "provider": "Salesforce",
        "status": "active",
        "regions_supported": ["US-EAST"],
        "tags": ["crm"],
        "auth_type": "oauth2",
        "connector_type": "saas"
      },
      "limit": 20,
      "offset": 0
    }
    ```
    
    **Returns:**
    - 200: List of matching connector descriptors
    """
    try:
        connectors = await catalog_service.search_connectors(search_request)
        return connectors
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "error",
                "error_code": "INTERNAL_ERROR",
                "message": f"Failed to search connectors: {str(e)}"
            }
        )


@router.post(
    "/connectors/{connector_id}:deprecateVersion",
    response_model=DeprecateVersionResponse,
    responses={
        200: {"description": "Version deprecated"},
        404: {"model": ErrorResponse, "description": "Connector not found"},
        400: {"model": ErrorResponse, "description": "Invalid request"},
    }
)
async def deprecate_connector_version(
    connector_id: str,
    deprecate_request: DeprecateVersionRequest,
    catalog_service: CatalogService = Depends(get_catalog_service),
):
    """
    Deprecate a specific connector version
    
    **Path Parameters:**
    - connector_id: Connector identifier
    
    **Request Body:**
    ```json
    {
      "version": "1.0.0",
      "retirement_date": "2026-07-22T00:00:00Z",
      "migration_guide_url": "https://docs.example.com/migration",
      "reason": "Security vulnerability patched in v2.0.0"
    }
    ```
    
    **Notes:**
    - Retirement date must be at least 6 months in the future
    - Connector enters 6-month migration window
    - Existing tenants can still use it during this period
    - New tenants cannot enable deprecated connectors
    
    **Returns:**
    - 200: Version deprecated successfully
    - 400: Invalid request (already deprecated, invalid date, etc.)
    - 404: Connector not found
    """
    try:
        result = await catalog_service.deprecate_version(
            connector_id=connector_id,
            deprecate_request=deprecate_request,
            changed_by="api-user"  # TODO: Get from JWT token
        )
        
        if not result:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "status": "error",
                    "error_code": "CONNECTOR_NOT_FOUND",
                    "message": f"Connector '{connector_id}' version '{deprecate_request.version}' not found"
                }
            )
        
        return result
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "status": "error",
                "error_code": "INVALID_REQUEST",
                "message": str(e)
            }
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "error",
                "error_code": "INTERNAL_ERROR",
                "message": f"Failed to deprecate version: {str(e)}"
            }
        )
