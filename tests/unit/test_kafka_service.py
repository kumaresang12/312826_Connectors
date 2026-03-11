"""
Unit tests for KafkaService
"""

import logging
import pytest
from unittest.mock import AsyncMock, patch

from reinvention_ai_connectors.services.kafka_publish_service import KafkaPublishService as KafkaService

logger = logging.getLogger(__name__)


@pytest.fixture
def kafka_service():
    """Create KafkaService instance"""
    return KafkaService()


def test_kafka_service_initialization(kafka_service):
    """Test KafkaService initialization"""
    assert kafka_service is not None
    assert kafka_service.bootstrap_servers is not None
    assert kafka_service.topic_prefix is not None


@pytest.mark.asyncio
async def test_publish_event(kafka_service):
    """Test publishing event to Kafka"""
    event = {
        "invocation_id": "inv-123",
        "tenant_id": "tenant-1",
        "status": "success"
    }
    
    # Currently a no-op, should not raise
    await kafka_service.publish("connector.invoked", event)


@pytest.mark.asyncio
async def test_publish_multiple_event_types(kafka_service):
    """Test publishing different event types"""
    event1 = {"type": "invocation"}
    event2 = {"type": "policy_decision"}
    
    await kafka_service.publish("connector.invoked", event1)
    await kafka_service.publish("policy.evaluated", event2)


@pytest.mark.asyncio
async def test_publish_with_complex_event(kafka_service):
    """Test publishing complex event"""
    event = {
        "invocation_id": "inv-123",
        "tenant_id": "tenant-1",
        "request": {"operation": "test"},
        "response": {"status": "success"},
        "metadata": {"duration_ms": 100}
    }
    
    await kafka_service.publish("connector.invoked", event)


def test_topic_prefix_configuration(kafka_service):
    """Test topic prefix is configurable"""
    assert hasattr(kafka_service, 'topic_prefix')
    assert isinstance(kafka_service.topic_prefix, str)
