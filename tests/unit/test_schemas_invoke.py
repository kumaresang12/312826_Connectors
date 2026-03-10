"""
Unit tests for invoke schemas (InvokeRequest, InvokeResponse, etc.).
"""

import pytest
from datetime import datetime
from pydantic import ValidationError

from reinvention_ai_connectors.schemas.invoke import (
    InvokeRequest,
    InvokeResponse,
    Region,
    Classification,
    Status,
    ExecutionMetadata,
    ErrorDetail,
    RedactionSummary,
    InvocationDetail,
    PolicyContext,
    RetryPolicy,
)


class TestRegion:
    def test_region_values(self):
        assert Region.US_EAST.value == "US-EAST"
        assert Region.EU_WEST.value == "EU-WEST"
        assert Region.AP_SOUTH.value == "AP-SOUTH"


class TestClassification:
    def test_classification_values(self):
        assert Classification.PUBLIC.value == "Public"
        assert Classification.CONFIDENTIAL.value == "Confidential"


class TestInvokeRequest:
    def test_valid_request(self):
        req = InvokeRequest(
            idempotency_key="run-1-step-1-1",
            tenant_id="t1",
            region=Region.US_EAST,
            classification=Classification.PUBLIC,
            trace_id="trace-1",
            invocation_id="inv-1",
            connector_id="conn-1",
            operation="get_weather",
            input={},
        )
        assert req.tenant_id == "t1"
        assert req.operation == "get_weather"
        assert req.region == "US-EAST"
        assert req.input == {}

    def test_request_with_optional_fields(self):
        req = InvokeRequest(
            idempotency_key="run-1-step-1-1",
            tenant_id="t1",
            region=Region.US_EAST,
            classification=Classification.PUBLIC,
            trace_id="trace-1",
            invocation_id="inv-1",
            connector_id="conn-1",
            operation="op1",
            input={},
            connector_version="1.0",
            timeout_seconds=60,
        )
        assert req.connector_version == "1.0"
        assert req.timeout_seconds == 60

    def test_request_missing_required_raises(self):
        with pytest.raises(ValidationError):
            InvokeRequest(
                idempotency_key="run-1-step-1-1",
                tenant_id="t1",
                region=Region.US_EAST,
                classification=Classification.PUBLIC,
                trace_id="trace-1",
                invocation_id="inv-1",
                connector_id="conn-1",
                operation="op1",
            )  # missing required field: input


class TestInvokeResponse:
    def test_response_success(self):
        started = datetime.utcnow()
        completed = datetime.utcnow()
        meta = ExecutionMetadata(
            connector_id="c1",
            connector_version="1.0",
            operation="op1",
            region="US-EAST",
            started_at=started,
            completed_at=completed,
            duration_ms=100,
            external_call_count=1,
        )
        resp = InvokeResponse(
            status=Status.SUCCESS,
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=meta,
            payload={"result": "ok"},
        )
        assert resp.status == "success"
        assert resp.payload == {"result": "ok"}

    def test_response_denied(self):
        started = datetime.utcnow()
        completed = datetime.utcnow()
        meta = ExecutionMetadata(
            connector_id="c1",
            connector_version="1.0",
            operation="op1",
            region="US-EAST",
            started_at=started,
            completed_at=completed,
            duration_ms=10,
            external_call_count=0,
        )
        resp = InvokeResponse(
            status=Status.DENIED,
            reason_code="POLICY_DENIED",
            reason_message="Not allowed",
            invocation_id="inv-1",
            trace_id="trace-1",
            policy_decision_id="policy-123",
            connector_execution_metadata=meta,
            error=ErrorDetail(
                error_code="POLICY_DENIED",
                error_message="Not allowed",
                retryable=False,
            ),
        )
        assert resp.status == "denied"
        assert resp.reason_code == "POLICY_DENIED"
        assert resp.error.retryable is False


class TestRedactionSummary:
    def test_redaction_summary(self):
        s = RedactionSummary(
            fields_redacted=["email"],
            redaction_reason="PII",
            content_truncated=False,
        )
        assert s.fields_redacted == ["email"]
        assert s.content_truncated is False


class TestInvocationDetail:
    def test_invocation_detail(self):
        created = datetime.utcnow()
        d = InvocationDetail(
            invocation_id="inv-1",
            tenant_id="t1",
            connector_id="c1",
            operation="op1",
            status="success",
            created_at=created,
        )
        assert d.invocation_id == "inv-1"
        assert d.status == "success"


class TestRetryPolicy:
    def test_retry_policy_defaults(self):
        r = RetryPolicy()
        assert r.max_attempts == 3
        assert r.backoff_ms == 1000

    def test_retry_policy_custom(self):
        r = RetryPolicy(max_attempts=5, backoff_ms=2000)
        assert r.max_attempts == 5
        assert r.backoff_ms == 2000
