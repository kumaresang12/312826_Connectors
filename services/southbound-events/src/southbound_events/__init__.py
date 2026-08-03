"""southbound-events — inbound vendor event intake.

The counterpart to ``northbound-events``. That plane pushes results *out*
to tenants; this one takes events the vendor pushed *in* and lands them
on the same tenant-facing bus.

Nothing here is a public receiver. Events arrive through the client's own
in-region AWS ingress and this service drains the resulting queue, which
is what keeps event data in-region and leaves authentication of the
vendor under the client's control. See
``docs/connectors/servicenow-event-intake-design.md``.
"""

from southbound_events.dedup import InMemorySeenStore, SeenStore, dedup_key
from southbound_events.intake import EventIntake, EventSink, IntakeResult
from southbound_events.models import InboundMessage, unwrap_detail
from southbound_events.settings import Settings
from southbound_events.sinks import HttpPublishSink, RecordingSink
from southbound_events.source import (
    EventSource,
    InMemoryEventSource,
    SqsEventSource,
)

__all__ = [
    "EventIntake",
    "EventSink",
    "EventSource",
    "HttpPublishSink",
    "InMemoryEventSource",
    "InMemorySeenStore",
    "InboundMessage",
    "IntakeResult",
    "RecordingSink",
    "SeenStore",
    "Settings",
    "SqsEventSource",
    "dedup_key",
    "unwrap_detail",
]
