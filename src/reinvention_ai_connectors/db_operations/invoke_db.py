"""
Database operations for invocation records
"""

import logging
import hashlib
import json
from typing import Optional
from datetime import datetime
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from reinvention_ai_connectors.schemas.invoke import InvokeRequest, InvokeResponse, InvocationDetail
from reinvention_ai_connectors.data_models.audit_models import InvocationAudit

logger = logging.getLogger(__name__)


class InvokeDB:
    """Database operations for invocations"""
    
    def __init__(self, db: AsyncSession):
        self.db = db
    
    async def save_invocation(
        self,
        request: InvokeRequest,
        response: InvokeResponse,
        tenant_id: str
    ) -> InvocationAudit:
        """
        Save invocation record to invocation_audit table using ORM
        
        Args:
            request: InvokeRequest containing operation details
            response: InvokeResponse with execution result
            tenant_id: Tenant identifier
            
        Returns:
            Created InvocationAudit ORM model
        """
        try:
            # Calculate input and response hashes
            input_hash = hashlib.sha256(
                json.dumps(request.input, sort_keys=True).encode()
            ).hexdigest()
            
            response_hash = None
            if response.payload:
                response_hash = hashlib.sha256(
                    json.dumps(response.payload, sort_keys=True).encode()
                ).hexdigest()
            
            # Extract filtering info
            filtering_applied = response.redaction_summary is not None
            fields_redacted = None
            redaction_count = 0
            content_truncated = False
            
            if response.redaction_summary:
                # Store as JSONB array
                fields_redacted = response.redaction_summary.fields_redacted or []
                redaction_count = len(fields_redacted)
                content_truncated = response.redaction_summary.content_truncated
            
            # Create ORM model instance
            invocation_record = InvocationAudit(
                invocation_id=response.invocation_id,
                trace_id=response.trace_id,
                run_id=request.run_id,
                idempotency_key=request.idempotency_key,
                tenant_id=tenant_id,
                region=request.region,
                gateway_region=request.region,
                connector_id=request.connector_id,
                connector_version=request.connector_version or "latest",
                operation=request.operation,
                classification=request.classification,
                status=response.status,
                started_at=response.connector_execution_metadata.started_at,
                completed_at=response.connector_execution_metadata.completed_at,
                duration_ms=response.connector_execution_metadata.duration_ms,
                external_call_count=response.connector_execution_metadata.external_call_count,
                input_hash=input_hash,
                response_hash=response_hash,
                response_size_bytes=response.payload_size_bytes,
                policy_decision_id=response.policy_decision_id,
                policy_allowed=response.status != "denied",
                deny_reason=response.reason_message if response.status == "denied" else None,
                filtering_applied=filtering_applied,
                fields_redacted=fields_redacted,
                redaction_count=redaction_count,
                content_truncated=content_truncated,
                error_code=response.error.error_code if response.error else None,
                error_message=response.error.error_message if response.error else None,
                retryable=response.error.retryable if response.error else None,
            )
            
            self.db.add(invocation_record)
            await self.db.commit()
            await self.db.refresh(invocation_record)
            
            logger.info(f"Saved invocation record: {response.invocation_id}")
            return invocation_record
                
        except Exception as e:
            logger.error(f"Failed to save invocation record: {str(e)}", exc_info=True)
            await self.db.rollback()
            raise
    
    async def get_invocation(
        self,
        invocation_id: str,
        tenant_id: str
    ) -> Optional[InvocationDetail]:
        """
        Get invocation details from invocation_audit table using ORM
        
        Args:
            invocation_id: Invocation identifier
            tenant_id: Tenant identifier
            
        Returns:
            InvocationDetail if found, None otherwise
        """
        try:
            query = select(InvocationAudit).where(
                InvocationAudit.invocation_id == invocation_id,
                InvocationAudit.tenant_id == tenant_id
            )
            
            result = await self.db.execute(query)
            invocation_record = result.scalar_one_or_none()
            
            if invocation_record:
                return InvocationDetail(
                    invocation_id=invocation_record.invocation_id,
                    tenant_id=invocation_record.tenant_id,
                    connector_id=invocation_record.connector_id,
                    operation=invocation_record.operation,
                    status=invocation_record.status,
                    created_at=invocation_record.started_at,
                    completed_at=invocation_record.completed_at,
                    duration_ms=invocation_record.duration_ms
                )
            
            logger.info(f"Invocation not found: {invocation_id}")
            return None
                
        except Exception as e:
            logger.error(f"Failed to retrieve invocation: {str(e)}", exc_info=True)
            raise

