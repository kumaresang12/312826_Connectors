"""
Catalog service - Business logic for connector catalog management
"""

from typing import List, Optional
from datetime import datetime
from sqlalchemy.ext.asyncio import AsyncSession
import logging
import time

from reinvention_ai_connectors.schemas.catalog import (
    ConnectorDescriptor,
    ConnectorRegistrationResponse,
    ConnectorSearchRequest,
    DeprecateVersionRequest,
    DeprecateVersionResponse,
)
from reinvention_ai_connectors.db_operations.catalog_db import CatalogDB
from reinvention_ai_connectors.db_operations.invoke_db import InvokeDB
from reinvention_ai_connectors.services.retry_service import RetryService, RetryPolicy, RetryExhaustedError
from reinvention_ai_connectors.services.kafka_event_service import (
    KafkaEventService,
    EventType,
    connector_to_event_context,
)

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


class CatalogService:
    """Service for managing connector catalog"""
    
    def __init__(self, db: AsyncSession):
        self.db = db
        self.catalog_db = CatalogDB(db)
        self.invoke_db = InvokeDB(db)
        self.retry_service = RetryService()
        self.kafka_event_service = KafkaEventService()
        

    ## Function to emit kafka event
    async def _emit_kafka_event(
        self,
        event_type: EventType,
        operation: str,
        payload: dict,
        start_time: float,
        connector: ConnectorDescriptor,
    ):
        duration_ms = int((time.monotonic() - start_time) * 1000)

        # Create context and use for all event types
        context = connector_to_event_context(connector)

        await self.kafka_event_service.emit(
            event_type=event_type,
            context=context,
            payload={
                "operation": operation,
                **payload,
                "duration_ms": duration_ms,
            },
        )
    
    async def register_connector(
        self,
        connector: ConnectorDescriptor,
        changed_by: str = "system"
    ) -> ConnectorRegistrationResponse:
        """
        Register a new connector in the catalog
        
        Args:
            connector: Connector descriptor with metadata and operations
            changed_by: User/service identity registering the connector
            
        Returns:
            Registration response with connector details
            
        Raises:
            ValueError: If connector already exists or validation fails
        """

        start_time = time.monotonic()

        await self._emit_kafka_event(
            EventType.CALL_STARTED,
            "register_connector",
            {"connector_id": connector.connector_id},
            start_time,
            connector
        )

        # Validate operations list
        if not connector.operations:
            raise ValueError("Connector must have at least one operation")
        
        # Register connector in database
        try:
            db_connector = await self.retry_service.execute_with_retry(
                coro=lambda: self.catalog_db.create_connector(connector, changed_by),
                retry_policy=RetryPolicy(max_attempts=3, backoff_ms=1000),
                operation_name="CatalogDB.create_connector"
            )

            if isinstance(db_connector, tuple):
                db_connector, retry_count = db_connector
            else:
                retry_count = 0

            response = ConnectorRegistrationResponse(
                connector_id=db_connector.connector_id,
                version=db_connector.version,
                status=db_connector.status,
                registered_at=db_connector.created_at
            )

            await self._emit_kafka_event(
                EventType.CALL_COMPLETED,
                "register_connector",
                {"connector_id": connector.connector_id, "status": "SUCCESS"},
                start_time,
                connector
            )

            return response

        except Exception as e:
            await self._emit_kafka_event(
                EventType.CALL_FAILED,
                "register_connector",
                {
                    "connector_id": connector.connector_id,
                    "error_type": type(e).__name__,
                    "error": str(e),
                },
                start_time,
                connector
            )

            if isinstance(e, RetryExhaustedError):
                await self.invoke_db.save_invocation(
                    request=None,
                    response=None,
                    tenant_id="system"
                )
            raise

    async def list_connectors(
        self,
        provider: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 20,
        offset: int = 0
    ) -> List[ConnectorDescriptor]:
        """
        List connectors with optional filters
        
        Args:
            provider: Filter by provider name
            status: Filter by status (active/deprecated/retired)
            limit: Number of results to return
            offset: Pagination offset
            
        Returns:
            List of connector descriptors
        """
        # Get connectors from database
        try:
            db_connectors = await self.retry_service.execute_with_retry(
                coro=lambda: self.catalog_db.list_connectors(
                    provider=provider,
                    status=status,
                    limit=limit,
                    offset=offset
                ),
                retry_policy=RetryPolicy(max_attempts=3, backoff_ms=1000),
                operation_name="CatalogDB.list_connectors"
            )

            if isinstance(db_connectors, tuple):
                db_connectors, _ = db_connectors

            return [
                self.catalog_db.connector_to_descriptor(conn)
                for conn in db_connectors
            ]

        except RetryExhaustedError as e:
            await self.invoke_db.save_invocation(
                request=None,
                response=None,
                tenant_id="system"
            )
            raise

    async def get_connector(
        self,
        connector_id: str,
        version: Optional[str] = None
    ) -> Optional[ConnectorDescriptor]:
        """
        Get connector by ID and optional version
        
        Args:
            connector_id: Connector identifier
            version: Specific version (if None, returns latest active version)
            
        Returns:
            Connector descriptor, or None if not found
        """
        # Get connector from database
        try:
            db_connector = await self.retry_service.execute_with_retry(
                coro=lambda: self.catalog_db.get_connector_by_id(connector_id, version=version),
                retry_policy=RetryPolicy(max_attempts=3, backoff_ms=1000),
                operation_name="CatalogDB.get_connector_by_id"
            )

            if isinstance(db_connector, tuple):
                db_connector, _ = db_connector

            if not db_connector:
                return None

            return self.catalog_db.connector_to_descriptor(db_connector)

        except RetryExhaustedError as e:
            await self.invoke_db.save_invocation(
                request=None,
                response=None,
                tenant_id="system"
            )
            raise

    async def search_connectors(
        self,
        search_request: ConnectorSearchRequest
    ) -> List[ConnectorDescriptor]:
        """
        Advanced search for connectors
        
        Args:
            search_request: Search request with filters and pagination
            
        Returns:
            List of matching connector descriptors
        """
        # Search in database
        try:
            db_connectors = await self.retry_service.execute_with_retry(
                coro=lambda: self.catalog_db.search_connectors(
                    filters=search_request.filters,
                    limit=search_request.limit,
                    offset=search_request.offset
                ),
                retry_policy=RetryPolicy(max_attempts=3, backoff_ms=1000),
                operation_name="CatalogDB.search_connectors"
            )

            if isinstance(db_connectors, tuple):
                db_connectors, _ = db_connectors

            return [
                self.catalog_db.connector_to_descriptor(conn)
                for conn in db_connectors
            ]

        except RetryExhaustedError as e:
            await self.invoke_db.save_invocation(
                request=None,
                response=None,
                tenant_id="system"
            )
            raise

    async def deprecate_version(
        self,
        connector_id: str,
        deprecate_request: DeprecateVersionRequest,
        changed_by: str = "system"
    ) -> Optional[DeprecateVersionResponse]:
        """
        Deprecate a specific connector version
        
        Args:
            connector_id: Connector identifier
            deprecate_request: Deprecation request with version and retirement date
            changed_by: User/service identity deprecating the version
            
        Returns:
            Deprecation response, or None if connector not found
            
        Raises:
            ValueError: If connector is already deprecated or validation fails
        """
        try:
            existing = await self.retry_service.execute_with_retry(
                coro=lambda: self.catalog_db.get_connector_by_id_version(
                    connector_id,
                    deprecate_request.version
                ),
                retry_policy=RetryPolicy(max_attempts=3, backoff_ms=1000),
                operation_name="CatalogDB.get_connector_by_id_version"
            )

            if isinstance(existing, tuple):
                existing, _ = existing

            if not existing:
                return None

            # deprecating an already deprecated or retired connector version.
            existing_status = getattr(existing, "status", None)
            if existing_status == "deprecated":
                raise ValueError(
                    f"Connector {connector_id} version {deprecate_request.version} is already deprecated"
                )
            if existing_status == "retired":
                raise ValueError(
                    f"Connector {connector_id} version {deprecate_request.version} is retired"
                )

            db_connector = await self.retry_service.execute_with_retry(
                coro=lambda: self.catalog_db.deprecate_connector_version(
                    connector_id=connector_id,
                    version=deprecate_request.version,
                    retirement_date=deprecate_request.retirement_date,
                    migration_guide_url=deprecate_request.migration_guide_url,
                    reason=deprecate_request.reason,
                    changed_by=changed_by
                ),
                retry_policy=RetryPolicy(max_attempts=3, backoff_ms=1000),
                operation_name="CatalogDB.deprecate_connector_version"
            )

            if isinstance(db_connector, tuple):
                db_connector, _ = db_connector

            if not db_connector:
                return None

            return DeprecateVersionResponse(
                connector_id=db_connector.connector_id,
                version=db_connector.version,
                status=db_connector.status,
                deprecated_at=db_connector.deprecated_at,
                retirement_date=db_connector.retirement_date,
                migration_guide_url=deprecate_request.migration_guide_url
            )

        except RetryExhaustedError as e:
            await self.invoke_db.save_invocation(
                request=None,
                response=None,
                tenant_id="system"
            )
            raise
