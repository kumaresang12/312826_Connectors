"""
Pydantic models for Invoke API
"""

from datetime import datetime
import uuid
from typing import Any, Dict, List, Optional
from enum import Enum

from pydantic import BaseModel, Field, validator


class Region(str, Enum):
    """Supported regions"""
    US_EAST = "US-EAST"
    EU_WEST = "EU-WEST"
    AP_SOUTH = "AP-SOUTH"


class Classification(str, Enum):
    """Data classification levels"""
    PUBLIC = "Public"
    INTERNAL = "Internal"
    CONFIDENTIAL = "Confidential"
    RESTRICTED = "Restricted"


class Status(str, Enum):
    """Invocation status"""
    SUCCESS = "success"
    FAILURE = "failure"
    DENIED = "denied"


class PolicyContext(BaseModel):
    """Policy context for OPA evaluation"""
    user_id: Optional[str] = None
    roles: Optional[List[str]] = None
    budget_remaining: Optional[float] = None


class RetryPolicy(BaseModel):
    """Retry policy configuration"""
    max_attempts: int = Field(default=3, ge=1, le=10)
    backoff_ms: int = Field(default=1000, ge=100, le=10000)


class InvokeRequest(BaseModel):
    """Request model for connector invocation"""
    idempotency_key: str = Field(..., description="Format: {run_id}-{step_id}-{attempt}")
    tenant_id: str
    region: Region
    classification: Classification
    trace_id: str = Field(..., description="OpenTelemetry trace ID")
    run_id: Optional[str] = None
    invocation_id: str
    connector_id: str
    connector_version: Optional[str] = None
    operation: str
    input: Dict[str, Any]
    token_ref: Optional[str] = Field(None, description="Format: {tenant_id}:{connector_id}:{environment}")
    policy_context: Optional[PolicyContext] = None
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    retry_policy: Optional[RetryPolicy] = None
    # Kafka Event context (defaults preserve backward compatibility)
    event_category: str = Field(default="connectors", description="Event category")
    schema_version: str = Field(default="1.0", description="Schema version")
    step_id: Optional[str] = Field(default=None, description="Step ID")
    user_id: str = Field(default="unknown", description="User ID")
    actor_type: str = Field(default="unknown", description="Actor type")
    source: str = Field(default="unknown", description="Source")

    @validator("idempotency_key")
    def validate_idempotency_key(cls, v):
        # TODO: Add validation for format {run_id}-{step_id}-{attempt}
        return v

    @validator("run_id", pre=True, always=True)
    def default_run_id_uuid(cls, v):
        return v or str(uuid.uuid4())

    @validator("step_id", pre=True, always=True)
    def default_step_id_uuid(cls, v):
        return v or str(uuid.uuid4())

    class Config:
        use_enum_values = True


class RedactionSummary(BaseModel):
    """Summary of response redaction"""
    fields_redacted: Optional[List[str]] = None
    redaction_reason: Optional[str] = None
    content_truncated: bool = False
    original_size_bytes: Optional[int] = None


class ExecutionMetadata(BaseModel):
    """Connector execution metadata"""
    connector_id: str
    connector_version: str
    operation: str
    region: str
    started_at: datetime
    completed_at: datetime
    duration_ms: int
    external_call_count: int


class ErrorDetail(BaseModel):
    """Error details"""
    error_code: str
    error_message: str
    error_details: Optional[Dict[str, Any]] = None
    retryable: bool = False


class InvokeResponse(BaseModel):
    """Response model for connector invocation"""
    status: Status
    reason_code: Optional[str] = None
    reason_message: Optional[str] = None
    invocation_id: str
    trace_id: str
    policy_decision_id: str
    redaction_summary: Optional[RedactionSummary] = None
    payload: Optional[Dict[str, Any]] = None
    payload_ref: Optional[str] = Field(None, description="S3 URI if payload > 10 MB")
    payload_size_bytes: Optional[int] = None
    content_type: Optional[str] = None
    content_hash: Optional[str] = None
    connector_execution_metadata: ExecutionMetadata
    error: Optional[ErrorDetail] = None

    class Config:
        use_enum_values = True


class ErrorResponse(BaseModel):
    """Error response model"""
    status: str = "failure"
    reason_code: str
    reason_message: str
    error: Optional[ErrorDetail] = None


class InvocationDetail(BaseModel):
    """Invocation detail model for status retrieval"""
    invocation_id: str
    tenant_id: str
    connector_id: str
    operation: str
    status: str
    created_at: datetime
    completed_at: Optional[datetime] = None
    duration_ms: Optional[int] = None

