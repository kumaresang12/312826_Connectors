"""cf-approvals -- approval-plane primitives for Phase 11.

Public surface:

* Models: :class:`ApprovalRequest`, :class:`ApprovalDecision`,
  :class:`ApprovalToken`, and the two lifecycle enums
  :class:`ApprovalOutcome` / :class:`ApprovalStatus`.
* Token codec: :class:`ApprovalTokenSigner`,
  :class:`ApprovalTokenVerifier`, :func:`generate_nonce`,
  :func:`hash_payload`.
* Store protocol: :class:`ApprovalStore` and
  :class:`InMemoryApprovalStore`.
* Channel protocol: :class:`ApprovalChannel`,
  :class:`DeliveryReceipt`, :class:`StdoutApprovalChannel`.
* Errors: :class:`ApprovalError` and the specific subclasses runtime
  and service code should catch.

Optional wire adapters (Teams / Slack / Postgres) live under
``cf_approvals.adapters`` behind their respective extras so the top-
level import stays wire-free.
"""

from __future__ import annotations

from cf_approvals.audit import (
    ApprovalAuditEvent,
    AuditSink,
    CredentialLeaseAction,
    CredentialLeaseAuditEvent,
    InMemoryAuditSink,
    NullAuditSink,
)
from cf_approvals.channels import (
    ApprovalChannel,
    DeliveryReceipt,
    StdoutApprovalChannel,
)
from cf_approvals.errors import (
    ApprovalAlreadyDecidedError,
    ApprovalChannelError,
    ApprovalError,
    ApprovalNotFoundError,
    ExpiredApprovalTokenError,
    InvalidApprovalTokenError,
    ReplayedApprovalTokenError,
)
from cf_approvals.models import (
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalToken,
)
from cf_approvals.store import ApprovalStore, InMemoryApprovalStore
from cf_approvals.tokens import (
    ApprovalTokenSigner,
    ApprovalTokenVerifier,
    generate_nonce,
    hash_payload,
)

__all__ = [
    "ApprovalAlreadyDecidedError",
    "ApprovalAuditEvent",
    "AuditSink",
    "CredentialLeaseAction",
    "CredentialLeaseAuditEvent",
    "InMemoryAuditSink",
    "NullAuditSink",
    "ApprovalChannel",
    "ApprovalChannelError",
    "ApprovalDecision",
    "ApprovalError",
    "ApprovalNotFoundError",
    "ApprovalOutcome",
    "ApprovalRequest",
    "ApprovalStatus",
    "ApprovalStore",
    "ApprovalToken",
    "ApprovalTokenSigner",
    "ApprovalTokenVerifier",
    "DeliveryReceipt",
    "ExpiredApprovalTokenError",
    "InMemoryApprovalStore",
    "InvalidApprovalTokenError",
    "ReplayedApprovalTokenError",
    "StdoutApprovalChannel",
    "generate_nonce",
    "hash_payload",
]
