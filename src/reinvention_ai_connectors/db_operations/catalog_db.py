

from typing import List, Optional, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, or_
from sqlalchemy.orm import selectinload
from datetime import datetime
from sqlalchemy import func
import logging

from reinvention_ai_connectors.data_models.catalog_models import Connector, Operation, CatalogAudit, TenantAllowlist, FilteringRule, TenantRegion
from reinvention_ai_connectors.schemas.catalog import (
    ConnectorDescriptor, OperationDescriptor, ConnectorSearchFilters
)
from reinvention_ai_connectors.data_models.audit_models import InvocationAudit
from reinvention_ai_connectors.db_operations.database import get_db

# Setting up logger
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

class CatalogDB:
    """Database operations for catalog"""
    
    def __init__(self, db: AsyncSession):
        self.db = db
    
    async def create_connector(
        self,
        connector_data: ConnectorDescriptor,
        changed_by: str
    ) -> Connector:
        """
        Create connector in catalog with operations
        
        Args:
            connector_data: Connector descriptor with operations
            changed_by: User/service identity who created the connector
            
        Returns:
            Created Connector ORM model
            
        Raises:
            ValueError: If connector_id + version already exists
        """
        # Check for duplicate
        existing = await self.get_connector_by_id_version(
            connector_data.connector_id,
            connector_data.version
        )
        if existing:
            raise ValueError(
                f"Connector {connector_data.connector_id} version {connector_data.version} already exists"
            )
        
        # Create connector
        connector = Connector(
            connector_id=connector_data.connector_id,
            version=connector_data.version,
            connector_name=connector_data.connector_name,
            connector_type=connector_data.connector_type.value if hasattr(connector_data.connector_type, 'value') else connector_data.connector_type,
            transport_type=connector_data.transport_type.value if hasattr(connector_data.transport_type, 'value') else connector_data.transport_type,
            provider=connector_data.provider,
            provider_type=connector_data.provider_type.value if hasattr(connector_data.provider_type, 'value') else connector_data.provider_type,
            status=connector_data.status.value if hasattr(connector_data.status, 'value') else connector_data.status,
            regions_supported=connector_data.regions_supported,
            base_url=connector_data.base_url,
            auth_type=connector_data.auth_type.value if hasattr(connector_data.auth_type, 'value') else connector_data.auth_type,
            auth_config=connector_data.auth_config,
            description=connector_data.description,
            documentation_url=connector_data.documentation_url,
            icon_url=connector_data.icon_url,
            tags=connector_data.tags,
            data_classification_support=connector_data.data_classification_support,
            pii_handling=connector_data.pii_handling.value if hasattr(connector_data.pii_handling, 'value') else connector_data.pii_handling,
            residency_constraints=connector_data.residency_constraints,
        )
        
        self.db.add(connector)
        
        # Create operations
        for op_data in connector_data.operations:
            operation = Operation(
                operation_id=op_data.operation_id,
                connector_id=connector_data.connector_id,
                connector_version=connector_data.version,
                operation_name=op_data.operation_name,
                operation_version=op_data.operation_version,
                operation_type=op_data.operation_type.value if hasattr(op_data.operation_type, 'value') else op_data.operation_type,
                request_schema=op_data.request_schema,
                response_schema=op_data.response_schema,
                idempotent=op_data.idempotent,
                long_running=op_data.long_running,
                timeout_seconds=op_data.timeout_seconds,
                filtering_required=op_data.filtering_required,
                default_filtering_rules=op_data.default_filtering_rules,
                rate_limit_per_minute=op_data.rate_limit_per_minute,
                description=op_data.description,
                example_request=op_data.example_request,
                example_response=op_data.example_response,
            )
            self.db.add(operation)
        
        # Create audit entry
        audit = CatalogAudit(
            action="register",
            connector_id=connector_data.connector_id,
            connector_version=connector_data.version,
            changed_by=changed_by,
            changes={
                "action": "register",
                "connector_name": connector_data.connector_name,
                "operations_count": len(connector_data.operations)
            }
        )
        self.db.add(audit)
        
        await self.db.commit()
        await self.db.refresh(connector)
        
        return connector
    
    async def list_connectors(
        self,
        provider: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 20,
        offset: int = 0
    ) -> List[Connector]:
        """
        List connectors with filters
        
        Args:
            provider: Filter by provider name
            status: Filter by status (active/deprecated/retired)
            limit: Number of results
            offset: Pagination offset
            
        Returns:
            List of Connector ORM models with operations
        """
        query = select(Connector).options(selectinload(Connector.operations))
        
        # Apply filters
        filters = []
        if provider:
            filters.append(Connector.provider == provider)
        if status:
            filters.append(Connector.status == status)
        
        if filters:
            query = query.where(and_(*filters))
        
        # Apply pagination
        query = query.limit(limit).offset(offset)
        
        result = await self.db.execute(query)
        connectors = result.scalars().all()
        
        return list(connectors)
    
    async def get_connector_by_id(
        self,
        connector_id: str,
        version: Optional[str] = None
    ) -> Optional[Connector]:
        """
        Get connector by ID and optional version
        
        Args:
            connector_id: Connector identifier
            version: Specific version (if None, gets latest active version)
            
        Returns:
            Connector ORM model with operations, or None if not found
        """
        if version:
            return await self.get_connector_by_id_version(connector_id, version)
        
        # Get latest active version
        query = (
            select(Connector)
            .options(selectinload(Connector.operations))
            .where(
                and_(
                    Connector.connector_id == connector_id,
                    Connector.status == "active"
                )
            )
            .order_by(Connector.created_at.desc())
            .limit(1)
        )
        
        result = await self.db.execute(query)
        return result.scalar_one_or_none()
    
    async def get_connector_by_id_version(
        self,
        connector_id: str,
        version: str
    ) -> Optional[Connector]:
        """
        Get connector by exact ID and version
        
        Args:
            connector_id: Connector identifier
            version: Specific version
            
        Returns:
            Connector ORM model with operations, or None if not found
        """
        query = (
            select(Connector)
            .options(selectinload(Connector.operations))
            .where(
                and_(
                    Connector.connector_id == connector_id,
                    Connector.version == version
                )
            )
        )
        
        result = await self.db.execute(query)
        return result.scalar_one_or_none()
    
    async def search_connectors(
        self,
        filters: ConnectorSearchFilters,
        limit: int = 20,
        offset: int = 0
    ) -> List[Connector]:
        """
        Advanced search with multiple filters
        
        Args:
            filters: Search filters
            limit: Number of results
            offset: Pagination offset
            
        Returns:
            List of matching Connector ORM models
        """
        query = select(Connector).options(selectinload(Connector.operations))
        
        conditions = []
        
        # Apply filters
        if filters.provider:
            conditions.append(Connector.provider == filters.provider)
        
        if filters.status:
            status_value = filters.status.value if hasattr(filters.status, 'value') else filters.status
            conditions.append(Connector.status == status_value)
        
        if filters.auth_type:
            auth_type_value = filters.auth_type.value if hasattr(filters.auth_type, 'value') else filters.auth_type
            conditions.append(Connector.auth_type == auth_type_value)
        
        if filters.connector_type:
            connector_type_value = filters.connector_type.value if hasattr(filters.connector_type, 'value') else filters.connector_type
            conditions.append(Connector.connector_type == connector_type_value)
        
        # JSON array containment for regions
        if filters.regions_supported:
            for region in filters.regions_supported:
                conditions.append(Connector.regions_supported.contains([region]))
        
        # JSON array containment for tags
        if filters.tags:
            for tag in filters.tags:
                conditions.append(Connector.tags.contains([tag]))
        
        if conditions:
            query = query.where(and_(*conditions))
        
        # Apply pagination
        query = query.limit(limit).offset(offset)
        
        result = await self.db.execute(query)
        connectors = result.scalars().all()
        
        return list(connectors)
    
    async def deprecate_connector_version(
        self,
        connector_id: str,
        version: str,
        retirement_date: datetime,
        migration_guide_url: Optional[str],
        reason: Optional[str],
        changed_by: str
    ) -> Optional[Connector]:
        """
        Deprecate a specific connector version
        
        Args:
            connector_id: Connector identifier
            version: Version to deprecate
            retirement_date: Planned retirement date
            migration_guide_url: URL to migration guide
            reason: Reason for deprecation
            changed_by: User/service identity
            
        Returns:
            Updated Connector ORM model, or None if not found
        """
        # Get connector
        connector = await self.get_connector_by_id_version(connector_id, version)
        if not connector:
            return None
        
        # Update status
        connector.status = "deprecated"
        connector.deprecated_at = datetime.now()
        # Remove timezone info for database storage (TIMESTAMP WITHOUT TIME ZONE)
        connector.retirement_date = retirement_date.replace(tzinfo=None) if retirement_date.tzinfo else retirement_date
        
        # Create audit entry
        audit = CatalogAudit(
            action="deprecate",
            connector_id=connector_id,
            connector_version=version,
            changed_by=changed_by,
            changes={
                "action": "deprecate",
                "retirement_date": retirement_date.isoformat(),
                "migration_guide_url": migration_guide_url,
                "reason": reason
            }
        )
        self.db.add(audit)
        
        await self.db.commit()
        await self.db.refresh(connector)
        
        return connector
    
    def connector_to_descriptor(self, connector: Connector) -> ConnectorDescriptor:
        """
        Convert Connector ORM model to ConnectorDescriptor Pydantic model
        
        Args:
            connector: Connector ORM model
            
        Returns:
            ConnectorDescriptor Pydantic model
        """
        operations = [
            OperationDescriptor(
                operation_id=op.operation_id,
                operation_name=op.operation_name,
                operation_version=op.operation_version,
                operation_type=op.operation_type,
                request_schema=op.request_schema,
                response_schema=op.response_schema,
                idempotent=op.idempotent,
                long_running=op.long_running,
                timeout_seconds=op.timeout_seconds,
                filtering_required=op.filtering_required,
                default_filtering_rules=op.default_filtering_rules,
                rate_limit_per_minute=op.rate_limit_per_minute,
                description=op.description,
                example_request=op.example_request,
                example_response=op.example_response,
            )
            for op in connector.operations
        ]
        
        return ConnectorDescriptor(
            connector_id=connector.connector_id,
            connector_name=connector.connector_name,
            version=connector.version,
            connector_type=connector.connector_type,
            transport_type=connector.transport_type,
            provider=connector.provider,
            provider_type=connector.provider_type,
            status=connector.status,
            created_at=connector.created_at,
            deprecated_at=connector.deprecated_at,
            retirement_date=connector.retirement_date,
            operations=operations,
            regions_supported=connector.regions_supported,
            base_url=connector.base_url,
            auth_type=connector.auth_type,
            auth_config=connector.auth_config,
            description=connector.description,
            documentation_url=connector.documentation_url,
            icon_url=connector.icon_url,
            tags=connector.tags,
            data_classification_support=connector.data_classification_support if isinstance(connector.data_classification_support, list) else list(connector.data_classification_support.keys()) if isinstance(connector.data_classification_support, dict) else [],
            pii_handling=connector.pii_handling,
            residency_constraints=connector.residency_constraints,
        )
		
		    ## Fetch connector and operation from DB
    async def get_connector_and_operation(
        self,
        connector_id: str,
        operation_id: str,
        connector_version: Optional[str] = None
    ):
        """
        Fetch connector and operation from DB (async)
        Returns tuple: (Connector ORM object, Operation ORM object) or (None, None)
        """
        async for db_session in get_db():  # async generator
            # Fetch connector
            query = await db_session.execute(
                select(Connector).where(
                    Connector.connector_id == connector_id,
                    Connector.status == "active"
                )
            )
            connector = query.scalar_one_or_none()
            if not connector:
                return None, None

            # Fetch operation
            op_query = await db_session.execute(
                select(Operation).where(
                    Operation.connector_id == connector.connector_id,
                    Operation.operation_id == operation_id,
                    Operation.connector_version == (connector_version or connector.version)
                )
            )
            operation = op_query.scalar_one_or_none()
            return connector, operation

    async def get_tenant_quota(
        self,
        tenant_id: str,
        connector_id: str,
        connector_version: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Fetch quota JSON for a tenant from TENANT_ALLOWLISTS.

        Args:
            tenant_id: Tenant identifier
            connector_id: Connector identifier
            connector_version: Connector version (optional)

        Returns:
            JSON of quotas if found, else None
        """
        query = select(TenantAllowlist).where(
            TenantAllowlist.tenant_id == tenant_id,
            TenantAllowlist.connector_id == connector_id
        )

        if connector_version:
            query = query.where(TenantAllowlist.connector_version == connector_version)

        result = await self.db.execute(query)
        tenant_allowlist = result.scalar_one_or_none()
        if tenant_allowlist and tenant_allowlist.enabled:
            logger.info(f"Tenant quot fetched: {tenant_allowlist.quotas}")
            return tenant_allowlist.quotas ## Quotas is a JSONB field
        return None

    async def get_invocation_count(
        self,
        tenant_id: str,
        connector_id: str,
        connector_version: Optional[str],
        operation: str
    ) -> int:
        """
        Fetch the number of invocations for a tenant+connector+operation
        from INVOCATION_AUDIT.

        Args:
            tenant_id: Tenant identifier
            connector_id: Connector identifier
            connector_version: Connector version (optional)
            operation: Operation name

        Returns:
            Number of invocations (integer)
        """
        query = select(func.count(InvocationAudit.invocation_id)).where(
            InvocationAudit.tenant_id == tenant_id,
            InvocationAudit.connector_id == connector_id,
            InvocationAudit.operation == operation
        )

        if connector_version:
            query = query.where(InvocationAudit.connector_version == connector_version)

        result = await self.db.execute(query)
        count = result.scalar_one()
        logger.info(f"Number of invocation counts: {count}")
        return count