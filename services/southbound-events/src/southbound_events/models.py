"""Wire shapes for the inbound intake lane.

The platform never sees the vendor's HTTP request. ServiceNow posts into
the *client's* API Gateway, a rule on the client's EventBridge bus routes
the event to a queue in the client's account, and this service assumes a
role to drain that queue. So the only shape that matters here is what
EventBridge writes into SQS.

Design notes
------------
- :class:`InboundMessage` is the transport-level unit: the SQS message id
  and receipt handle plus the decoded body. The receipt handle is what
  lets us leave a message on the queue when processing fails, which is
  the entire redelivery story — see :mod:`southbound_events.intake`.
- :func:`unwrap_detail` peels the EventBridge envelope. EventBridge wraps
  the publisher's payload in ``detail`` and adds its own metadata; a
  payload delivered directly to the queue has no such wrapper. Handling
  both means a replay harness can push a raw ServiceNow event onto the
  queue without dressing it up first.
"""

from __future__ import annotations

from typing import Any

from cf_core._base import CFModel
from pydantic import Field

#: EventBridge's own metadata keys. Presence of ``detail`` alongside one
#: of these is what distinguishes a wrapped event from a bare payload —
#: a ServiceNow record could plausibly have a field called ``detail``,
#: but not one called ``detail-type``.
_EVENTBRIDGE_MARKERS = ("detail-type", "source", "account")


class InboundMessage(CFModel):
    """One message drained from the client's queue."""

    message_id: str = Field(..., min_length=1, max_length=256)
    #: Opaque token the queue requires to delete the message. Empty for
    #: sources that have no acknowledgement step.
    receipt_handle: str = Field(default="")
    body: dict[str, Any] = Field(default_factory=dict)


def unwrap_detail(body: dict[str, Any]) -> dict[str, Any]:
    """Return the vendor payload from an EventBridge-wrapped message."""
    detail = body.get("detail")
    if isinstance(detail, dict) and any(m in body for m in _EVENTBRIDGE_MARKERS):
        return detail
    return body


__all__ = ["InboundMessage", "unwrap_detail"]
