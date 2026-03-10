"""
Audit service - Event publishing for audit trail
"""

from reinvention_ai_connectors.schemas.invoke import InvokeRequest, InvokeResponse
from reinvention_ai_connectors.services.kafka_publish_service import KafkaPublishService


class AuditService:
    """Service for audit event publishing"""
    
    def __init__(self):
        self.kafka_service = KafkaPublishService()
    
    async def publish_invocation_event(
        self,
        request: InvokeRequest,
        response: InvokeResponse
    ) -> None:
        """
        Publish invocation event to Kafka for audit trail
        """
        # TODO: Implement audit event publishing
        # 1. Build audit event payload
        # 2. Publish to Kafka topic
        # 3. Handle publishing failures
        
        event = {
            "event_type": f"connector.{response.status}",
            "invocation_id": request.invocation_id,
            "tenant_id": request.tenant_id,
            "connector_id": request.connector_id,
            "operation": request.operation,
            "timestamp": response.connector_execution_metadata.completed_at.isoformat() if hasattr(response.connector_execution_metadata.completed_at, 'isoformat') else str(response.connector_execution_metadata.completed_at),
        }
        
        await self.kafka_service.publish("connector.invoked", event)

