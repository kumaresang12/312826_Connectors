"""Where inbound events come from.

:class:`EventSource` is deliberately tiny — ``poll`` and ``ack``. That is
the whole vocabulary the intake loop needs, and keeping it that small is
what lets every test run against :class:`InMemoryEventSource` without a
single AWS call or a mocking library.

The split between ``poll`` and ``ack`` is the important part. A source
that acknowledged on read would lose events whenever the handler failed
afterwards; here nothing is acknowledged until the intake loop says so,
so a crash mid-batch means redelivery rather than silence.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from southbound_events.models import InboundMessage

#: SQS caps a single ReceiveMessage call at 10.
MAX_SQS_BATCH = 10
#: Long-poll duration. Long polling is not a tuning nicety: short polls
#: bill per empty response and add latency by returning before a message
#: that was about to arrive.
DEFAULT_WAIT_SECONDS = 20


@runtime_checkable
class EventSource(Protocol):
    """A queue of inbound vendor events."""

    async def poll(
        self, *, max_messages: int = MAX_SQS_BATCH
    ) -> list[InboundMessage]:  # pragma: no cover - protocol
        """Return up to ``max_messages`` messages; may return empty."""
        ...

    async def ack(
        self, message: InboundMessage
    ) -> None:  # pragma: no cover - protocol
        """Permanently remove ``message`` from the queue."""
        ...


class InMemoryEventSource:
    """Deterministic source for tests and single-node dev.

    Acked messages are recorded rather than discarded so tests can assert
    the thing that actually matters: that a failed event was *not* acked
    and will therefore come back.
    """

    __slots__ = ("_pending", "acked")

    def __init__(self, messages: list[InboundMessage] | None = None) -> None:
        self._pending: list[InboundMessage] = list(messages or [])
        self.acked: list[str] = []

    def push(self, message: InboundMessage) -> None:
        self._pending.append(message)

    async def poll(self, *, max_messages: int = MAX_SQS_BATCH) -> list[InboundMessage]:
        batch = self._pending[:max_messages]
        self._pending = self._pending[max_messages:]
        return batch

    async def ack(self, message: InboundMessage) -> None:
        self.acked.append(message.message_id)

    def __len__(self) -> int:  # pragma: no cover - debug aid
        return len(self._pending)


class SqsEventSource:
    """Drains an SQS queue in the *client's* account via an assumed role.

    The platform holds no long-lived credential for the client's AWS
    account: it assumes ``role_arn`` the same way the S3 and aws-compute
    connectors do, so access is auditable in the client's CloudTrail and
    revocable by them without a secret rotation on our side.

    ``boto3`` is synchronous, so calls are pushed to a worker thread.
    That keeps the intake loop's ``async`` contract honest instead of
    quietly blocking the event loop for the length of a 20-second long
    poll.
    """

    __slots__ = ("_client", "_queue_url", "_region", "_role_arn", "_wait_seconds")

    def __init__(
        self,
        *,
        queue_url: str,
        region: str,
        role_arn: str | None = None,
        wait_seconds: int = DEFAULT_WAIT_SECONDS,
        client: Any | None = None,
    ) -> None:
        if not queue_url:
            raise ValueError("queue_url is required")
        self._queue_url = queue_url
        self._region = region
        self._role_arn = role_arn
        self._wait_seconds = wait_seconds
        self._client = client

    def _sqs(self) -> Any:
        if self._client is not None:
            return self._client
        import boto3  # noqa: PLC0415

        if self._role_arn:
            sts = boto3.client("sts", region_name=self._region)
            assumed = sts.assume_role(
                RoleArn=self._role_arn, RoleSessionName="cf-southbound-events"
            )
            creds = assumed["Credentials"]
            self._client = boto3.client(
                "sqs",
                region_name=self._region,
                aws_access_key_id=creds["AccessKeyId"],
                aws_secret_access_key=creds["SecretAccessKey"],
                aws_session_token=creds["SessionToken"],
            )
        else:
            self._client = boto3.client("sqs", region_name=self._region)
        return self._client

    async def poll(self, *, max_messages: int = MAX_SQS_BATCH) -> list[InboundMessage]:
        import asyncio  # noqa: PLC0415
        import json  # noqa: PLC0415

        client = self._sqs()
        response = await asyncio.to_thread(
            client.receive_message,
            QueueUrl=self._queue_url,
            MaxNumberOfMessages=min(max_messages, MAX_SQS_BATCH),
            WaitTimeSeconds=self._wait_seconds,
        )
        messages: list[InboundMessage] = []
        for raw in response.get("Messages", []):
            try:
                body = json.loads(raw.get("Body", "{}"))
            except (TypeError, ValueError):
                # Undecodable bodies are left unacked so the queue's
                # redrive policy moves them to the DLQ rather than this
                # loop discarding evidence of a malformed producer.
                continue
            if not isinstance(body, dict):
                continue
            messages.append(
                InboundMessage(
                    message_id=str(raw.get("MessageId", "")),
                    receipt_handle=str(raw.get("ReceiptHandle", "")),
                    body=body,
                )
            )
        return messages

    async def ack(self, message: InboundMessage) -> None:
        import asyncio  # noqa: PLC0415

        client = self._sqs()
        await asyncio.to_thread(
            client.delete_message,
            QueueUrl=self._queue_url,
            ReceiptHandle=message.receipt_handle,
        )


__all__ = [
    "DEFAULT_WAIT_SECONDS",
    "MAX_SQS_BATCH",
    "EventSource",
    "InMemoryEventSource",
    "SqsEventSource",
]
