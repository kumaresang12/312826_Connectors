"""
SQLAlchemy models for Invocation Audit Database
"""

from sqlalchemy import (
    Column, String, Integer, Boolean, Text, TIMESTAMP, BIGINT,
    Index, CheckConstraint, func
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from datetime import datetime

from .base import Base
from .enums import InvocationStatus, PolicyDecision, TokenAccessResult


class InvocationAudit(Base):
    """
    Every invocation logged (append-only, never deleted)
    7-year retention for compliance
    """
    __tablename__ = "invocation_audit"

    # Identity
    invocation_id = Column(String(255), primary_key=True, nullable=False)
    event_id = Column(UUID(as_uuid=True), nullable=False, server_default=func.gen_random_uuid())

    # Correlation
    trace_id = Column(String(255), nullable=False)
    run_id = Column(String(255), nullable=True)
    idempotency_key = Column(String(512), nullable=False)

    # Context
    tenant_id = Column(String(255), nullable=False)
    region = Column(String(50), nullable=False)
    gateway_region = Column(String(50), nullable=False)
    connector_id = Column(String(255), nullable=False)
    connector_version = Column(String(50), nullable=False)
    operation = Column(String(255), nullable=False)
    classification = Column(String(50), nullable=False)

    # Execution
    status = Column(String(50), nullable=False)
    started_at = Column(TIMESTAMP, nullable=False)
    completed_at = Column(TIMESTAMP, nullable=False)
    duration_ms = Column(Integer, nullable=False)
    external_call_count = Column(Integer, nullable=False, default=0)

    # Request/Response
    input_hash = Column(String(64), nullable=False)  # SHA-256 of input
    response_hash = Column(String(64), nullable=True)  # SHA-256 of response
    response_size_bytes = Column(BIGINT, nullable=True)

    # Policy
    policy_decision_id = Column(String(255), nullable=False)
    policy_allowed = Column(Boolean, nullable=False)
    deny_reason = Column(String(255), nullable=True)

    # Filtering
    filtering_applied = Column(Boolean, nullable=False, default=False)
    fields_redacted = Column(JSONB, nullable=True)  # Array of redacted fields
    redaction_count = Column(Integer, nullable=True, default=0)
    content_truncated = Column(Boolean, nullable=True, default=False)

    # Error (if failed)
    error_code = Column(String(100), nullable=True)
    error_message = Column(Text, nullable=True)
    retryable = Column(Boolean, nullable=True)

    # Retry (if any retries occurred during invocation)
    retry_count = Column(Integer, nullable=False, default=0)
    retry_reason = Column(Text, nullable=True)

    # Audit
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.now())

    # Constraints
    __table_args__ = (
        CheckConstraint(
            status.in_(['success', 'failure', 'denied']),
            name='ck_invocation_audit_status'
        ),
        Index('idx_invocation_audit_tenant', 'tenant_id', 'created_at'),
        Index('idx_invocation_audit_connector', 'connector_id', 'created_at'),
        Index('idx_invocation_audit_trace', 'trace_id'),
        Index('idx_invocation_audit_status', 'status'),
        Index('idx_invocation_audit_created', 'created_at'),
    )

    def __repr__(self):
        return f"<InvocationAudit(invocation_id='{self.invocation_id}', status='{self.status}', tenant_id='{self.tenant_id}')>"


class PolicyDecisionLog(Base):
    """
    OPA policy decisions
    Tracks all policy evaluations for audit and compliance
    """
    __tablename__ = "policy_decisions"

    # Identity
    policy_decision_id = Column(String(255), primary_key=True, nullable=False)
    invocation_id = Column(String(255), nullable=False)

    # Context
    tenant_id = Column(String(255), nullable=False)
    connector_id = Column(String(255), nullable=False)
    operation = Column(String(255), nullable=False)

    # Decision
    decision = Column(String(50), nullable=False)
    deny_reason = Column(String(255), nullable=True)
    allowlist_version = Column(String(50), nullable=True)
    policy_version = Column(String(50), nullable=True)

    # Performance
    evaluation_duration_ms = Column(Integer, nullable=False)
    cached = Column(Boolean, nullable=False, default=False)

    # Timestamp
    timestamp = Column(TIMESTAMP, nullable=False, server_default=func.now())

    # Constraints
    __table_args__ = (
        CheckConstraint(
            decision.in_(['allow', 'deny']),
            name='ck_policy_decisions_decision'
        ),
        Index('idx_policy_decisions_invocation', 'invocation_id'),
        Index('idx_policy_decisions_tenant', 'tenant_id', 'timestamp'),
        Index('idx_policy_decisions_decision', 'decision'),
        Index('idx_policy_decisions_timestamp', 'timestamp'),
    )

    def __repr__(self):
        return f"<PolicyDecisionLog(policy_decision_id='{self.policy_decision_id}', decision='{self.decision}')>"


class TokenAccessAudit(Base):
    """
    Every secret access logged
    Tracks all vault/secret access for security and compliance
    """
    __tablename__ = "token_access_audit"

    # Identity
    access_id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    invocation_id = Column(String(255), nullable=False)

    # Context
    tenant_id = Column(String(255), nullable=False)
    connector_id = Column(String(255), nullable=False)

    # Secret details
    token_ref = Column(String(512), nullable=False)
    vault_path = Column(String(1024), nullable=False)
    secret_version = Column(String(50), nullable=False)

    # Access result
    access_result = Column(String(50), nullable=False)
    cache_hit = Column(Boolean, nullable=False, default=False)
    fetch_duration_ms = Column(Integer, nullable=True)
    error_message = Column(Text, nullable=True)

    # Timestamp
    timestamp = Column(TIMESTAMP, nullable=False, server_default=func.now())

    # Constraints
    __table_args__ = (
        CheckConstraint(
            access_result.in_(['success', 'failure']),
            name='ck_token_access_audit_access_result'
        ),
        Index('idx_token_access_invocation', 'invocation_id'),
        Index('idx_token_access_tenant', 'tenant_id', 'timestamp'),
        Index('idx_token_access_token_ref', 'token_ref'),
        Index('idx_token_access_timestamp', 'timestamp'),
    )

    def __repr__(self):
        return f"<TokenAccessAudit(access_id='{self.access_id}', access_result='{self.access_result}')>"
