"""Unit tests for the channel protocol and the stdout reference impl."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

from cf_approvals import (
    ApprovalChannel,
    ApprovalRequest,
    DeliveryReceipt,
    StdoutApprovalChannel,
)


def _sample_request() -> ApprovalRequest:
    now = datetime.now(UTC)
    return ApprovalRequest(
        request_id="req-42",
        tenant="acme",
        run_id="run-42",
        connector="salesforce",
        capability="salesforce.orders.write",
        gate="jit",
        requester_subject="bob@acme",
        sod_tags_evaluated=("orders.write",),
        payload_digest="a" * 64,
        created_at=now,
        expires_at=now + timedelta(minutes=15),
    )


class TestStdoutChannel:
    async def test_deliver_writes_single_line_and_reports_delivered(self) -> None:
        buf = io.StringIO()
        channel = StdoutApprovalChannel(stream=buf)
        req = _sample_request()

        receipt = await channel.deliver(req)

        assert receipt == DeliveryReceipt(channel="stdout", delivered=True)
        text = buf.getvalue()
        assert text.count("\n") == 1
        assert "id=req-42" in text
        assert "gate=jit" in text
        assert "capability=salesforce.orders.write" in text
        assert "requester=bob@acme" in text
        assert "sod_tags=orders.write" in text

    async def test_no_sod_tags_prints_dash(self) -> None:
        buf = io.StringIO()
        channel = StdoutApprovalChannel(stream=buf)
        req = _sample_request().model_copy(update={"sod_tags_evaluated": ()})
        await channel.deliver(req)
        assert "sod_tags=-" in buf.getvalue()

    def test_stdout_channel_satisfies_protocol(self) -> None:
        channel: ApprovalChannel = StdoutApprovalChannel(stream=io.StringIO())
        assert isinstance(channel, ApprovalChannel)
        assert channel.name == "stdout"
