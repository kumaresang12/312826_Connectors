"""
Kafka service - Generic async event publishing
"""

import logging
import json
import asyncio
from threading import Lock
from typing import Dict, Any, Optional
from kafka import KafkaProducer
from kafka.errors import KafkaError
from reinvention_ai_connectors.config import settings

logger = logging.getLogger(__name__)



class KafkaPublishService:
    """
    Infrastructure-level Kafka producer service.
    """

    _producer: Optional[KafkaProducer] = None
    _producer_lock: Lock = Lock()

    def __init__(self) -> None:
        self.bootstrap_servers = settings.KAFKA_BOOTSTRAP_SERVERS
        self.topic_prefix = settings.KAFKA_TOPIC_PREFIX

    ## create producer instance
    def _create_producer(self) -> KafkaProducer:
        try:
            producer = KafkaProducer(
                bootstrap_servers=self.bootstrap_servers,
                value_serializer=lambda v: json.dumps(v).encode("utf-8"),
                key_serializer=lambda k: str(k).encode("utf-8") if k else None,
                retries=5,
                acks="all",
                linger_ms=5,
            )
            logger.info(f"Connected to Kafka at {self.bootstrap_servers}")
            return producer
        except KafkaError:
            logger.exception("Failed to create Kafka producer")
            raise

    def _get_producer(self) -> KafkaProducer:
        if KafkaPublishService._producer:
            return KafkaPublishService._producer

        with KafkaPublishService._producer_lock:
            if not KafkaPublishService._producer:
                KafkaPublishService._producer = self._create_producer()
            return KafkaPublishService._producer


    ## Publish event to Kafka
    async def publish(
        self,
        event_type: str,
        event: Dict[str, Any],
        key: Optional[str] = None,
    ) -> None:
        """
        Publish event asynchronously to Kafka.
        """

        # topic_name = f"{self.topic_prefix}.{event_type}"
        # topic_name = event_type

        # event_type example: "connectors.call.started"
        # topic_prefix example: "connectors"

        if event_type.startswith(f"{self.topic_prefix}."):
            event_suffix = event_type[len(self.topic_prefix) + 1 :]
        else:
            event_suffix = event_type

        topic_name = f"{self.topic_prefix}.{event_suffix}"

        logger.debug("Publishing event | event_type=%s topic=%s", event_type, topic_name)
        
        producer = self._get_producer()

        try:
            loop = asyncio.get_running_loop()

            future = producer.send(
                topic=topic_name,
                key=key,
                value=event,
            )

            record_metadata = await loop.run_in_executor(
                None,
                lambda: future.get(timeout=10),
            )

            logger.info(
                f"Published event | "
                f"topic={record_metadata.topic} "
                f"partition={record_metadata.partition} "
                f"offset={record_metadata.offset}"
            )

        except KafkaError:
            logger.exception(
                "Failed to publish event | event_type=%s topic=%s", event_type, topic_name
            )
            raise

    async def close(self) -> None:
        producer = KafkaPublishService._producer
        if not producer:
            return

        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, producer.flush)
            await loop.run_in_executor(None, producer.close)
            logger.info("Kafka producer closed")
        except Exception:
            logger.exception("Failed to close Kafka producer cleanly")
        finally:
            with KafkaPublishService._producer_lock:
                if KafkaPublishService._producer is producer:
                    KafkaPublishService._producer = None