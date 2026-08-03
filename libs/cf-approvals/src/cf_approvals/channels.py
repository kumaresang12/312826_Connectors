"""Approval channel protocol + reference stdout implementation.

An :class:`ApprovalChannel` renders an :class:`ApprovalRequest` into
whatever the operator's approval surface looks like -- a Teams Adaptive
Card, a Slack interactive message, or (for local dev / CI) a line on
stdout. The service holds a *chain* of channels and stops at the first
that reports ``delivered=True``.

Design notes
------------

* The protocol is deliberately narrow. A channel receives an
  :class:`ApprovalRequest` (never the signed token, never a broker
  credential) and returns a :class:`DeliveryReceipt`. The token is
  produced only *after* a decision is recorded, so a compromised
  channel can leak the request context but cannot forge an approval.
* :meth:`ApprovalChannel.deliver` is async because Teams / Slack are
  HTTP; the stdout variant is trivially awaitable so tests don't need
  a running event loop plugin.
* The Teams and Slack adapters live in optional modules gated by the
  ``[teams]`` / ``[slack]`` extras; they follow the same
  :class:`ApprovalChannel` interface so the service composition code
  in slice 11.2 doesn't grow a special case.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Protocol, TextIO, runtime_checkable

from cf_approvals.models import ApprovalRequest


@dataclass(frozen=True, slots=True)
class DeliveryReceipt:
    """Result of an :meth:`ApprovalChannel.deliver` call.

    ``delivered=True`` means the channel accepted the request for
    delivery; it does NOT mean a human has seen it. Approval channels
    are best-effort surfaces -- the service still relies on the
    ``expires_at`` sweeper to bound how long a run can hang.
    """

    channel: str
    delivered: bool
    detail: str | None = None


@runtime_checkable
class ApprovalChannel(Protocol):
    """Pluggable delivery target for an :class:`ApprovalRequest`."""

    @property
    def name(self) -> str:
        """Short, stable identifier used in audit rows and receipts."""

    async def deliver(self, request: ApprovalRequest) -> DeliveryReceipt:
        """Attempt to render ``request`` on this channel."""


class StdoutApprovalChannel:
    """Prints the request as a plain line -- for local dev and tests.

    Emits a single ``[approval]`` log record so a developer running the
    stack locally can see the run is waiting and can approve it out of
    band (via a CLI hitting the service's decision endpoint).
    """

    __slots__ = ("_stream",)

    name = "stdout"

    def __init__(self, *, stream: TextIO | None = None) -> None:
        self._stream = stream if stream is not None else sys.stdout

    async def deliver(self, request: ApprovalRequest) -> DeliveryReceipt:
        line = (
            f"[approval] pending id={request.request_id} tenant={request.tenant} "
            f"gate={request.gate} capability={request.capability} "
            f"requester={request.requester_subject} "
            f"sod_tags={','.join(request.sod_tags_evaluated) or '-'} "
            f"expires_at={request.expires_at.isoformat()}"
        )
        print(line, file=self._stream, flush=True)
        return DeliveryReceipt(channel=self.name, delivered=True)


__all__ = [
    "ApprovalChannel",
    "DeliveryReceipt",
    "StdoutApprovalChannel",
]
