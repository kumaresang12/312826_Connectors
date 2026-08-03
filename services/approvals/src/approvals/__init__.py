"""services.approvals -- Phase 11 approval service.

Public surface:

* :func:`create_app`  -- FastAPI factory (DI'd store / channels / bus / signer).
* :class:`Settings`   -- env-driven config.
* :class:`ApprovalPublisher` and its event payload shapes, re-exported
  so tests can subscribe to the bus without importing the internal
  module path.
* :class:`TeamsApprovalChannel` and :class:`SlackApprovalChannel` --
  HTTP channel adapters gated by the ``[teams]`` / ``[slack]`` extras.
"""

from __future__ import annotations

from approvals.app import create_app
from approvals.channels_http import SlackApprovalChannel, TeamsApprovalChannel
from approvals.publisher import ApprovalPublisher, DeniedEvent, GrantedEvent
from approvals.settings import Settings

__all__ = [
    "ApprovalPublisher",
    "DeniedEvent",
    "GrantedEvent",
    "Settings",
    "SlackApprovalChannel",
    "TeamsApprovalChannel",
    "create_app",
]
