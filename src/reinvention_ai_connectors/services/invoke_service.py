"""
Invoke service - Business logic for connector invocation
"""

import logging
from datetime import datetime
from typing import Optional, Dict, Any, AsyncIterator
import time

from sqlalchemy.ext.asyncio import AsyncSession

from reinvention_ai_connectors.schemas.invoke import (
    InvokeRequest,
    InvokeResponse,
    InvocationDetail,
    ExecutionMetadata,
    Status,
    RetryPolicy,
)
from reinvention_ai_connectors.services.retry_service import RetryService, RetryExhaustedError
from reinvention_ai_connectors.services.opa_service import OPAService
from reinvention_ai_connectors.services.vault_service import VaultService
from reinvention_ai_connectors.services.filtering_service import FilteringService
from reinvention_ai_connectors.services.idempotency_service import IdempotencyService
from reinvention_ai_connectors.services.connector_adapter_service import ConnectorAdapterService
from reinvention_ai_connectors.services.audit_service import AuditService
from reinvention_ai_connectors.db_operations.invoke_db import InvokeDB
from reinvention_ai_connectors.db_operations.catalog_db import CatalogDB
from reinvention_ai_connectors.services.kafka_event_service import KafkaEventService, EventType, request_to_event_context
# from reinvention_ai_connectors.schemas.kafka import EventType

logger = logging.getLogger(__name__)


class InvokeService:
    """Service for handling connector invocations"""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.retry_service = RetryService()
        self.opa_service = OPAService(db=db)
        self.vault_service = VaultService()
        self.filtering_service = FilteringService()
        self.idempotency_service = IdempotencyService()
        self.connector_adapter_service = ConnectorAdapterService(db)
        self.audit_service = AuditService()
        self.invoke_db = InvokeDB(db)
        self.catalog_db = CatalogDB(db)
        self.kafka_event_service = KafkaEventService()

    ## Function to emit kafka event
    async def _emit_kafka_event(
        self,
        event_type: EventType,
        operation: str,
        payload: dict,
        start_time: float,
        request
    ):
        duration_ms = int((time.monotonic() - start_time) * 1000)

        # Create context and use for all event types
        context = request_to_event_context(request)

        await self.kafka_event_service.emit(
            event_type=event_type,
            context=context,
            payload={
                "operation": operation,
                **payload,
                "duration_ms": duration_ms,
            },
        )

    async def invoke(self, request: InvokeRequest, tenant_id: str) -> InvokeResponse:
        """
        Invocation flow with idempotency caching:
        1. Check idempotency cache (Redis)
        2. If cached, return cached response immediately
        3. If not cached, invoke connector adapter
        4. Cache the response
        5. Return response

        Args:
            request: InvokeRequest containing operation details
            tenant_id: Tenant identifier

        Returns:
        """        
        logger.debug("InvokeService.invoke called")

        ## Kafka event for Invoke call started
        logger.info(f"Emitting Kafka event for Invoke call started: {request.connector_id} {request.operation}")
        start_time = time.monotonic()

        await self._emit_kafka_event(
            EventType.CALL_STARTED,
            "invoke_connector",
            {"connector_id": request.connector_id, "operation": request.operation,},
            start_time,
            request
        )

        cached_response = await self.idempotency_service.get_cached_response(
            idempotency_key=request.idempotency_key,
            tenant_id=tenant_id,
            payload=request.model_dump(mode="json")
        )

        if cached_response:
            return cached_response

        started_at = datetime.utcnow()

        try:
            # # 2. Evaluate policy (OPA)
            # policy_decision, policy_retry_count = await self.retry_service.execute_with_retry(
            #     coro=lambda: self.opa_service.evaluate_policy(request, tenant_id),
            #     retry_policy=RetryPolicy(max_attempts=3, backoff_ms=1000),
            #     operation_name="OPA Policy Evaluation",
            # )

            # if not policy_decision.allowed:
            #     completed_at = datetime.utcnow()
            #     duration_ms = int((completed_at - started_at).total_seconds() * 1000)

            #     response = InvokeResponse(
            #         status=Status.DENIED,
            #         reason_code="POLICY_DENIED",
            #         reason_message=policy_decision.reason,
            #         invocation_id=request.invocation_id,
            #         trace_id=request.trace_id,
            #         policy_decision_id=policy_decision.decision_id,
            #         connector_execution_metadata=ExecutionMetadata(
            #             connector_id=request.connector_id,
            #             connector_version=request.connector_version or "latest",
            #             operation=request.operation,
            #             region=request.region,
            #             started_at=started_at,
            #             completed_at=completed_at,
            #             duration_ms=duration_ms,
            #             external_call_count=0,
            #         ),
            #     )

            #     return response

            # 3. Invoke connector adapter
            logger.info(f"Invoking connector adapter: {request.connector_id}")
            raw_response = await self.connector_adapter_service.invoke(
                connector_id=request.connector_id,
                operation=request.operation,
                input_data=request.input,
                token=None,  # No token for testing
                connector_version=request.connector_version
            )            
            completed_at = datetime.utcnow()
            duration_ms = int((completed_at - started_at).total_seconds() * 1000)

            response = InvokeResponse(
                status=Status.SUCCESS,
                invocation_id=request.invocation_id,
                trace_id=request.trace_id,
                policy_decision_id="test-policy-id",  # Mock for testing
                redaction_summary=None,  # No filtering applied
                payload=raw_response,
                payload_size_bytes=len(str(raw_response)),
                connector_execution_metadata=ExecutionMetadata(
                    connector_id=request.connector_id,
                    connector_version=request.connector_version or "latest",
                    operation=request.operation,
                    region=request.region,
                    started_at=started_at,
                    completed_at=completed_at,
                    duration_ms=duration_ms,
                    external_call_count=1,
                )
            )
            await self.idempotency_service.cache_response(
                idempotency_key=request.idempotency_key,
                tenant_id=tenant_id,
                payload=request.model_dump(mode="json"),
                response=response
            )

            logger.info(f"Invocation completed successfully: {request.invocation_id} ({duration_ms}ms)")

            # 9. Create and Publish audit event to kafka
            try:
                await self._emit_kafka_event(
                    EventType.CALL_COMPLETED,
                    "invoke_connector",
                    {
                        "connector_id": request.connector_id,
                        "operation": request.operation,
                        "status": response.status,
                        "duration_ms": duration_ms,
                    },
                    start_time,
                    request,
                )
            except Exception:
                logger.exception(
                    "Kafka audit emission failed (best-effort) | invocation_id=%s event_type=%s",
                    request.invocation_id,
                    EventType.CALL_COMPLETED,
                )

            return response

        # except RetryExhaustedError as e:
        #     completed_at = datetime.utcnow()
        #     duration_ms = int((completed_at - started_at).total_seconds() * 1000)

        #     response = InvokeResponse(
        #         status=Status.FAILURE,
        #         reason_code="RETRY_EXHAUSTED",
        #         reason_message=str(e),
        #         invocation_id=request.invocation_id,
        #         trace_id=request.trace_id,
        #         policy_decision_id=f"opa_failed_{request.invocation_id}",
        #         connector_execution_metadata=ExecutionMetadata(
        #             connector_id=request.connector_id,
        #             connector_version=request.connector_version or "latest",
        #             operation=request.operation,
        #             region=request.region,
        #             started_at=started_at,
        #             completed_at=completed_at,
        #             duration_ms=duration_ms,
        #             external_call_count=0,
        #         ),
        #     )

        #     await self.invoke_db.save_invocation(
        #         request,
        #         response,
        #         tenant_id,
        #         retry_count=e.attempt - 1,
        #         retry_reason=str(e),
        #     )
        #     raise

        except Exception as e:
            logger.error(f"Invocation failed: {str(e)}", exc_info=True)

            # Return failure response
            completed_at = datetime.utcnow()
            duration_ms = int((completed_at - started_at).total_seconds() * 1000)

            response = InvokeResponse(
                status=Status.FAILURE,
                invocation_id=request.invocation_id,
                trace_id=request.trace_id,
                policy_decision_id="unknown",
                redaction_summary=None,
                payload={"error": str(e)},
                payload_size_bytes=len(str({"error": str(e)})),
                connector_execution_metadata=ExecutionMetadata(
                    connector_id=request.connector_id,
                    connector_version=request.connector_version or "latest",
                    operation=request.operation,
                    region=request.region,
                    started_at=started_at,
                    completed_at=completed_at,
                    duration_ms=duration_ms,
                    external_call_count=0,
                )
            )

            return response

    async def invoke_stream(self, request: InvokeRequest, tenant_id: str) -> AsyncIterator[Dict[str, Any]]:
        """
        Streaming invocation with the same idempotency behavior as non-streaming.
        - Check cache first
        - Stream chunks while collecting them
        - Cache the assembled InvokeResponse on success

        Args:
            request: InvokeRequest containing operation details
            tenant_id: Tenant identifier

        Yields:
            Dict chunks from the streaming response
        """
        logger.debug("InvokeService.invoke_stream called")

        ## Kafka event for Invoke call started
        logger.info(f"Emitting Kafka event for Invoke stream call started: {request.connector_id} {request.operation}")
        start_time = time.monotonic()

        await self._emit_kafka_event(
            EventType.CALL_STARTED,
            "invoke_connector",
            {"connector_id": request.connector_id, "operation": request.operation,},
            start_time,
            request
        )

        cached_response = await self.idempotency_service.get_cached_response(
            idempotency_key=request.idempotency_key,
            tenant_id=tenant_id,
            payload=request.model_dump(mode="json")
        )

        if cached_response:
            payload = cached_response.payload or {}
            cached_chunks = payload.get("chunks") if isinstance(payload, dict) else None

            if cached_chunks is not None:
                for chunk in cached_chunks:
                    yield chunk
            else:
                yield payload
            return

        # Copy input to avoid downstream mutation (execute-tools pops keys)
        adapter_input = dict(request.input)

        started_at = datetime.utcnow()
        collected_chunks: list[Dict[str, Any]] = []

        try:
            # # 2. Evaluate policy (OPA)
            # policy_decision, policy_retry_count = await self.retry_service.execute_with_retry(
            #     coro=lambda: self.opa_service.evaluate_policy(request, tenant_id),
            #     retry_policy=RetryPolicy(max_attempts=3, backoff_ms=1000),
            #     operation_name="OPA Policy Evaluation",
            # )

            # if not policy_decision.allowed:
            #     completed_at = datetime.utcnow()
            #     duration_ms = int((completed_at - started_at).total_seconds() * 1000)

            #     # Yield error chunk for policy denial
            #     yield {
            #         "type": "error",
            #         "error": {
            #             "message": policy_decision.reason,
            #             "code": "POLICY_DENIED",
            #             "status": "DENIED",
            #             "policy_decision_id": policy_decision.decision_id,
            #             "invocation_id": request.invocation_id,
            #             "trace_id": request.trace_id
            #         }
            #     }
            #     return

            # 3. Invoke connector adapter
            logger.info(f"Starting streaming invocation: {request.connector_id}")

            # Stream from connector adapter and collect chunks
            async for chunk in self.connector_adapter_service.invoke_stream(
                connector_id=request.connector_id,
                operation=request.operation,
                input_data=adapter_input,
                token=None,  # No token for testing
                connector_version=request.connector_version
            ):
                collected_chunks.append(chunk)
                yield chunk

            completed_at = datetime.utcnow()
            duration_ms = int((completed_at - started_at).total_seconds() * 1000)

            response = InvokeResponse(
                status=Status.SUCCESS,
                invocation_id=request.invocation_id,
                trace_id=request.trace_id,
                policy_decision_id="test-policy-id",  # Mock for testing
                redaction_summary=None,
                payload={"chunks": collected_chunks},
                payload_size_bytes=len(str({"chunks": collected_chunks})),
                connector_execution_metadata=ExecutionMetadata(
                    connector_id=request.connector_id,
                    connector_version=request.connector_version or "latest",
                    operation=request.operation,
                    region=request.region,
                    started_at=started_at,
                    completed_at=completed_at,
                    duration_ms=duration_ms,
                    external_call_count=1,
                )
            )

            await self.idempotency_service.cache_response(
                idempotency_key=request.idempotency_key,
                tenant_id=tenant_id,
                payload=request.model_dump(mode="json"),
                response=response
            )

            logger.info(f"Streaming invocation completed and cached: {request.invocation_id} ({duration_ms}ms)")

            
            # 9. Create and Publish audit event to kafka
            try:
                await self._emit_kafka_event(
                EventType.CALL_COMPLETED,
                "invoke_connector",
                {"connector_id": request.connector_id, 
                "operation": request.operation, 
                "status": response.status, 
                "duration_ms": duration_ms,},
                start_time,
                request
                )

            except Exception as e:
                logger.exception("Invocation failed")

                duration_ms = int((time.monotonic() - start_time) * 1000)
                await self._emit_kafka_event(
                    EventType.CALL_FAILED,
                    "invoke_connector",
                    {
                        "connector_id": request.connector_id,
                        "operation": request.operation,
                        "error_type": type(e).__name__,
                        "error": str(e),
                        "duration_ms": duration_ms,
                    },
                    start_time,
                    request
                )
                raise

        # except RetryExhaustedError as e:
        #     completed_at = datetime.utcnow()
        #     duration_ms = int((completed_at - started_at).total_seconds() * 1000)

        #     response = InvokeResponse(
        #         status=Status.FAILURE,
        #         reason_code="RETRY_EXHAUSTED",
        #         reason_message=str(e),
        #         invocation_id=request.invocation_id,
        #         trace_id=request.trace_id,
        #         policy_decision_id=f"opa_failed_{request.invocation_id}",
        #         connector_execution_metadata=ExecutionMetadata(
        #             connector_id=request.connector_id,
        #             connector_version=request.connector_version or "latest",
        #             operation=request.operation,
        #             region=request.region,
        #             started_at=started_at,
        #             completed_at=completed_at,
        #             duration_ms=duration_ms,
        #             external_call_count=0,
        #         ),
        #     )

        #     await self.invoke_db.save_invocation(
        #         request,
        #         response,
        #         tenant_id,
        #         retry_count=e.attempt - 1,
        #         retry_reason=str(e),
        #     )
        #     raise
        
        except Exception as e:
            logger.error(f"Streaming invocation failed: {str(e)}", exc_info=True)

            completed_at = datetime.utcnow()
            duration_ms = int((completed_at - started_at).total_seconds() * 1000)

            # Build failure response for parity with non-streaming path (not cached)
            _ = InvokeResponse(
                status=Status.FAILURE,
                invocation_id=request.invocation_id,
                trace_id=request.trace_id,
                policy_decision_id="unknown",
                redaction_summary=None,
                payload={"error": str(e)},
                payload_size_bytes=len(str({"error": str(e)})),
                connector_execution_metadata=ExecutionMetadata(
                    connector_id=request.connector_id,
                    connector_version=request.connector_version or "latest",
                    operation=request.operation,
                    region=request.region,
                    started_at=started_at,
                    completed_at=completed_at,
                    duration_ms=duration_ms,
                    external_call_count=0,
                )
            )

            # Yield error chunk for the streaming client
            yield {
                "type": "error",
                "error": {
                    "message": str(e),
                    "code": "STREAMING_ERROR"
                }
            }

    async def get_invocation(self, invocation_id: str, tenant_id: str) -> Optional[InvocationDetail]:
        """
        Get invocation details by ID

        Args:
            invocation_id: Invocation identifier
            tenant_id: Tenant identifier

        Returns:
            InvocationDetail if found, None otherwise
        """
        logger.info(f"Retrieving invocation: {invocation_id}")
        return await self.invoke_db.get_invocation(invocation_id, tenant_id)