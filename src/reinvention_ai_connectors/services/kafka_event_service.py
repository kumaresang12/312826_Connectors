"""
Kafka event service - Schema + emission
"""

import uuid
import logging
from datetime import datetime
from typing import Dict, Any, Optional
from enum import Enum
from pydantic import BaseModel
from reinvention_ai_connectors.services.kafka_publish_service import KafkaPublishService
from reinvention_ai_connectors.schemas.invoke import InvokeRequest
from reinvention_ai_connectors.schemas.catalog import ConnectorDescriptor

logger = logging.getLogger(__name__)



class EventType(str, Enum):
    # Connectors lifecycle
    CALL_STARTED = "connectors.call.started"
    CALL_COMPLETED = "connectors.call.completed"
    CALL_FAILED = "connectors.call.failed"

    # Governance / filtering
    RESPONSE_FILTERED = "connectors.response.filtered"
    RESIDENCY_DENIED = "connectors.residency.denied"
    POLICY_DENIED = "connectors.policy.denied"


## common fields for every module
class EventContext(BaseModel):
    """
    Shared metadata for all modules.
    """

    event_category: str
    schema_version: str
    tenant_id: str
    region: str
    trace_id: str
    run_id: str
    step_id: str
    user_id: str
    actor_type: str
    source: str
    # event_type: str


class KafkaEvent(BaseModel):
    event_id: str
    event_type: EventType
    event_category: str
    event_time: str
    schema_version: str
    tenant_id: str
    region: str
    trace_id: str
    run_id: str
    step_id: str
    user_id: str
    actor_type: str
    source: str
    payload: Dict[str, Any]


class KafkaEventService:

    _kafka_service: KafkaPublishService = None

    def __init__(self):
        if not KafkaEventService._kafka_service:
            KafkaEventService._kafka_service = KafkaPublishService()

        self.kafka_service = KafkaEventService._kafka_service

    async def emit(
        self,
        *,
        event_type: EventType,
        context: EventContext,
        payload: Dict[str, Any],
        key: Optional[str] = None,
    ) -> None:
        """
        Create KafkaEvent and publish it to Kafka.
        """

        event = KafkaEvent(
            event_id=str(uuid.uuid4()),
            event_type=event_type,
            event_category=context.event_category,
            schema_version=context.schema_version,
            tenant_id=context.tenant_id,
            region=context.region,
            trace_id=context.trace_id,
            run_id=context.run_id,
            step_id=context.step_id,
            user_id=context.user_id,
            actor_type=context.actor_type,
            source=context.source,
            event_time=datetime.utcnow().isoformat(),
            payload=payload,
        )

        await self.kafka_service.publish(
            event_type=event.event_type.value,
            event=event.model_dump(mode="json"),
            key=key or context.run_id,
        )

        logger.info(
            f"KafkaEvent published: {event.event_id} | type={event.event_type}"
        )


def request_to_event_context(request: InvokeRequest) -> EventContext:
    """
    Convert InvokeRequest into EventContext.
    """

    return EventContext(
        event_category=request.event_category,
        schema_version=request.schema_version,
        tenant_id=request.tenant_id,
        region=request.region,
        trace_id=request.trace_id,
        run_id=request.run_id,
        step_id=request.step_id,
        user_id=request.user_id,
        actor_type=request.actor_type,
        source=request.source,
    )

def connector_to_event_context(connector: ConnectorDescriptor) -> EventContext:
    """
    Convert ConnectorDescriptor into EventContext (catalog flows).
    """

    return EventContext(
        event_category=connector.event_category,
        schema_version=connector.schema_version,
        tenant_id=connector.tenant_id,
        region=connector.region,
        trace_id=connector.trace_id,
        run_id=connector.run_id,
        step_id=connector.step_id,
        user_id=connector.user_id,
        actor_type=connector.actor_type,
        source=connector.source,
    )