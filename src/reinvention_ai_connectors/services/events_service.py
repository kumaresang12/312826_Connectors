"""
Events service - Business logic for event publishing
"""

from typing import List
from reinvention_ai_connectors.services.kafka_publish_service import KafkaPublishService


class EventsService:
    """Service for publishing events"""
    
    def __init__(self):
        self.kafka_service = KafkaPublishService()
    
    async def list_event_types(self, tenant_id: str) -> List[dict]:
        """
        List available event types (for AsyncAPI documentation)
        """
        # TODO: Return list of event types
        return [
            {"event_type": "connector.invoked", "description": "Connector invocation event"},
            {"event_type": "connector.denied", "description": "Connector invocation denied"},
            {"event_type": "connector.failed", "description": "Connector invocation failed"},
        ]
    
    async def publish_invocation_event(self, event: dict) -> None:
        """
        Publish invocation event to Kafka
        """
        # TODO: Implement event publishing
        await self.kafka_service.publish("connector.invoked", event)

