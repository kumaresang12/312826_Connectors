"""
Unit tests for audit models
"""

import pytest
from datetime import datetime

from reinvention_ai_connectors.data_models.audit_models import InvocationAudit, PolicyDecisionLog


def test_invocation_audit_creation():
    """Test InvocationAudit model can be instantiated"""
    audit = InvocationAudit(
        invocation_id="inv-123",
        trace_id="trace-123",
        idempotency_key="key-123",
        tenant_id="tenant-1",
        region="US-EAST",
        gateway_region="US-EAST",
        connector_id="conn-1",
        connector_version="1.0.0",
        operation="test_operation",
        classification="public",
        status="success",
        started_at=datetime.now(),
        completed_at=datetime.now(),
        duration_ms=100,
        external_call_count=1,
        input_hash="hash123",
        policy_decision_id="policy-1",
        policy_allowed=True
    )
    
    assert audit.invocation_id == "inv-123"
    assert audit.tenant_id == "tenant-1"
    assert audit.status == "success"


def test_invocation_audit_repr():
    """Test InvocationAudit __repr__ method"""
    audit = InvocationAudit(
        invocation_id="inv-123",
        trace_id="trace-123",
        idempotency_key="key-123",
        tenant_id="tenant-1",
        region="US-EAST",
        gateway_region="US-EAST",
        connector_id="conn-1",
        connector_version="1.0.0",
        operation="test_operation",
        classification="public",
        status="success",
        started_at=datetime.now(),
        completed_at=datetime.now(),
        duration_ms=100,
        external_call_count=1,
        input_hash="hash123",
        policy_decision_id="policy-1",
        policy_allowed=True
    )
    
    repr_str = repr(audit)
    assert "inv-123" in repr_str
    assert "success" in repr_str
    assert "tenant-1" in repr_str


def test_invocation_audit_with_filtering():
    """Test InvocationAudit with filtering information"""
    audit = InvocationAudit(
        invocation_id="inv-123",
        trace_id="trace-123",
        idempotency_key="key-123",
        tenant_id="tenant-1",
        region="US-EAST",
        gateway_region="US-EAST",
        connector_id="conn-1",
        connector_version="1.0.0",
        operation="test_operation",
        classification="public",
        status="success",
        started_at=datetime.now(),
        completed_at=datetime.now(),
        duration_ms=100,
        external_call_count=1,
        input_hash="hash123",
        policy_decision_id="policy-1",
        policy_allowed=True,
        filtering_applied=True,
        fields_redacted=["ssn", "credit_card"],
        redaction_count=2,
        content_truncated=True
    )
    
    assert audit.filtering_applied is True
    assert audit.fields_redacted == ["ssn", "credit_card"]
    assert audit.redaction_count == 2
    assert audit.content_truncated is True


def test_invocation_audit_with_error():
    """Test InvocationAudit with error information"""
    audit = InvocationAudit(
        invocation_id="inv-123",
        trace_id="trace-123",
        idempotency_key="key-123",
        tenant_id="tenant-1",
        region="US-EAST",
        gateway_region="US-EAST",
        connector_id="conn-1",
        connector_version="1.0.0",
        operation="test_operation",
        classification="public",
        status="failure",
        started_at=datetime.now(),
        completed_at=datetime.now(),
        duration_ms=50,
        external_call_count=0,
        input_hash="hash123",
        policy_decision_id="policy-1",
        policy_allowed=True,
        error_code="CONN_ERROR",
        error_message="Connection timeout",
        retryable=True
    )
    
    assert audit.status == "failure"
    assert audit.error_code == "CONN_ERROR"
    assert audit.error_message == "Connection timeout"
    assert audit.retryable is True


def test_invocation_audit_denied_status():
    """Test InvocationAudit with denied status"""
    audit = InvocationAudit(
        invocation_id="inv-123",
        trace_id="trace-123",
        idempotency_key="key-123",
        tenant_id="tenant-1",
        region="US-EAST",
        gateway_region="US-EAST",
        connector_id="conn-1",
        connector_version="1.0.0",
        operation="test_operation",
        classification="public",
        status="denied",
        started_at=datetime.now(),
        completed_at=datetime.now(),
        duration_ms=10,
        external_call_count=0,
        input_hash="hash123",
        policy_decision_id="policy-1",
        policy_allowed=False,
        deny_reason="Not in allowlist"
    )
    
    assert audit.status == "denied"
    assert audit.policy_allowed is False
    assert audit.deny_reason == "Not in allowlist"


def test_invocation_audit_with_retry():
    """Test InvocationAudit with retry information"""
    audit = InvocationAudit(
        invocation_id="inv-123",
        trace_id="trace-123",
        idempotency_key="key-123",
        tenant_id="tenant-1",
        region="US-EAST",
        gateway_region="US-EAST",
        connector_id="conn-1",
        connector_version="1.0.0",
        operation="test_operation",
        classification="public",
        status="success",
        started_at=datetime.now(),
        completed_at=datetime.now(),
        duration_ms=300,
        external_call_count=3,
        input_hash="hash123",
        policy_decision_id="policy-1",
        policy_allowed=True,
        retry_count=2,
        retry_reason="Temporary network error"
    )
    
    assert audit.retry_count == 2
    assert audit.retry_reason == "Temporary network error"


def test_invocation_audit_tablename():
    """Test InvocationAudit table name"""
    assert InvocationAudit.__tablename__ == "invocation_audit"


def test_policy_decision_log_exists():
    """Test PolicyDecisionLog model exists"""
    assert PolicyDecisionLog is not None
    assert hasattr(PolicyDecisionLog, '__tablename__')
