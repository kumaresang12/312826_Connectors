"""
Pydantic schemas for Catalog API
Request/Response models for connector catalog operations
"""

import uuid
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field, validator
from datetime import datetime
from enum import Enum


class ConnectorStatus(str, Enum):
    """Connector lifecycle status"""
    ACTIVE = "active"
    DEPRECATED = "deprecated"
    RETIRED = "retired"


class ProviderType(str, Enum):
    """Connector provider type"""
    SAAS = "saas"
    API = "api"
    MCP = "mcp"
    CUSTOM = "custom"


class AuthType(str, Enum):
    """Authentication type"""
    OAUTH2 = "oauth2"
    API_KEY = "api_key"
    BASIC = "basic"
    NONE = "none"


class PIIHandling(str, Enum):
    """PII handling capability"""
    SUPPORTED = "supported"
    NOT_SUPPORTED = "not_supported"


class OperationType(str, Enum):
    """Operation type"""
    READ = "read"
    WRITE = "write"
    DELETE = "delete"


class TransportType(str, Enum):
    """Transport layer type"""
    HTTPS = "https"
    SSE = "sse"
    STREAMABLE_HTTP = "streamable-http"
    WEB_SOCKETS = "web-sockets"


# ============================================
# Operation Descriptor
# ============================================

class OperationDescriptor(BaseModel):
    """Operation descriptor schema"""
    
    # Identity
    operation_id: str = Field(..., description="Unique operation ID within connector")
    operation_name: str = Field(..., description="Human-readable operation name")
    operation_version: str = Field(..., description="SemVer operation version")
    
    # Type
    operation_type: OperationType = Field(..., description="Operation type (read/write/delete)")
    
    # Schemas
    request_schema: Dict[str, Any] = Field(..., description="JSON Schema Draft-07 for request")
    response_schema: Dict[str, Any] = Field(..., description="JSON Schema Draft-07 for response")
    
    # Behavior
    idempotent: bool = Field(default=False, description="Is operation idempotent?")
    long_running: bool = Field(default=False, description="Does operation take > 30s?")
    timeout_seconds: int = Field(default=30, ge=1, le=300, description="Max timeout in seconds")
    
    # Filtering
    filtering_required: bool = Field(default=False, description="Must response be filtered?")
    default_filtering_rules: Optional[List[Dict[str, Any]]] = Field(default=None, description="Default filtering rules")
    
    # Rate Limits
    rate_limit_per_minute: Optional[int] = Field(default=None, ge=1, description="Per-tenant rate limit")
    
    # Metadata
    description: str = Field(..., description="Operation description")
    example_request: Optional[Dict[str, Any]] = Field(default=None, description="Example request")
    example_response: Optional[Dict[str, Any]] = Field(default=None, description="Example response")

    class Config:
        use_enum_values = True
        from_attributes = True


# ============================================
# Connector Descriptor
# ============================================

class ConnectorDescriptor(BaseModel):
    """Connector descriptor schema - complete connector metadata"""
    
    # Identity
    connector_id: str = Field(..., description="Unique connector ID (e.g., 'salesforce-rest')")
    connector_name: str = Field(..., description="Human-readable connector name")
    version: str = Field(..., description="SemVer version (e.g., '1.0.0')")
    connector_type: ProviderType = Field(..., description="Type of connector/adapter")
    transport_type: TransportType = Field(..., description="Transport layer used for communication")
    
    # Provider
    provider: str = Field(..., description="Provider name (e.g., 'Salesforce')")
    provider_type: ProviderType = Field(..., description="Provider type")
    
    # Lifecycle
    status: ConnectorStatus = Field(default=ConnectorStatus.ACTIVE, description="Lifecycle status")
    created_at: Optional[datetime] = Field(default=None, description="Creation timestamp")
    deprecated_at: Optional[datetime] = Field(default=None, description="Deprecation timestamp")
    retirement_date: Optional[datetime] = Field(default=None, description="Planned retirement date")
    
    # Capabilities
    operations: List[OperationDescriptor] = Field(..., description="List of supported operations")
    regions_supported: List[str] = Field(..., description="Supported regions (e.g., ['US-EAST', 'EU-WEST'])")
    
    # Schemas
    base_url: Optional[str] = Field(default=None, description="Base URL for external API")
    auth_type: AuthType = Field(..., description="Authentication type")
    auth_config: Optional[Dict[str, Any]] = Field(default=None, description="Auth-specific configuration")
    
    # Metadata
    description: str = Field(..., description="Connector description")
    documentation_url: Optional[str] = Field(default=None, description="Documentation URL")
    icon_url: Optional[str] = Field(default=None, description="Icon URL")
    tags: Optional[List[str]] = Field(default=None, description="Tags for categorization")
    
    # Compliance
    data_classification_support: List[str] = Field(..., description="Supported data classifications")
    pii_handling: PIIHandling = Field(..., description="PII handling capability")
    residency_constraints: Optional[List[str]] = Field(default=None, description="Specific region constraints")

    # Kafka Event context (optional to avoid breaking registration payloads)
    event_category: str = Field(default="connectors", description="Event category")
    schema_version: str = Field(default="1.0", description="Schema version")
    step_id: Optional[str] = Field(default=None, description="Step ID")
    user_id: str = Field(default="unknown", description="User ID")
    actor_type: str = Field(default="unknown", description="Actor type")
    source: str = Field(default="unknown", description="Source")
    tenant_id: str = Field(default="system", description="Tenant ID")
    region: str = Field(default="unknown", description="Region")
    trace_id: Optional[str] = Field(default=None, description="Trace ID")
    run_id: Optional[str] = Field(default=None, description="Run ID")

    @validator('version')
    def validate_semver(cls, v):
        """Validate semantic versioning format"""
        parts = v.split('.')
        if len(parts) != 3:
            raise ValueError('Version must be in SemVer format (MAJOR.MINOR.PATCH)')
        try:
            [int(p) for p in parts]
        except ValueError:
            raise ValueError('Version parts must be integers')
        return v

    @validator('regions_supported')
    def validate_regions(cls, v):
        """Validate region codes"""
        valid_regions = ['US-EAST', 'EU-WEST', 'AP-SOUTH']
        for region in v:
            if region not in valid_regions:
                raise ValueError(f'Invalid region: {region}. Must be one of {valid_regions}')
        return v

    @validator("run_id", pre=True, always=True)
    def default_run_id_uuid(cls, v):
        return v or str(uuid.uuid4())

    @validator("step_id", pre=True, always=True)
    def default_step_id_uuid(cls, v):
        return v or str(uuid.uuid4())

    @validator("trace_id", pre=True, always=True)
    def default_trace_id_uuid(cls, v):
        return v or str(uuid.uuid4())

    class Config:
        use_enum_values = True
        from_attributes = True


# ============================================
# Registration Response
# ============================================

class ConnectorRegistrationResponse(BaseModel):
    """Response after successful connector registration"""
    
    connector_id: str
    version: str
    status: ConnectorStatus
    registered_at: datetime

    class Config:
        use_enum_values = True


# ============================================
# Search Request
# ============================================

class ConnectorSearchFilters(BaseModel):
    """Filters for connector search"""
    
    provider: Optional[str] = Field(default=None, description="Filter by provider name")
    status: Optional[ConnectorStatus] = Field(default=None, description="Filter by status")
    regions_supported: Optional[List[str]] = Field(default=None, description="Filter by supported regions")
    tags: Optional[List[str]] = Field(default=None, description="Filter by tags")
    auth_type: Optional[AuthType] = Field(default=None, description="Filter by auth type")
    connector_type: Optional[ProviderType] = Field(default=None, description="Filter by connector type")

    class Config:
        use_enum_values = True


class ConnectorSearchRequest(BaseModel):
    """Advanced search request"""
    
    filters: ConnectorSearchFilters = Field(..., description="Search filters")
    limit: int = Field(default=20, ge=1, le=100, description="Number of results to return")
    offset: int = Field(default=0, ge=0, description="Pagination offset")


# ============================================
# Deprecation Request
# ============================================

class DeprecateVersionRequest(BaseModel):
    """Request to deprecate a connector version"""
    
    version: str = Field(..., description="Version to deprecate")
    retirement_date: datetime = Field(..., description="Planned retirement date (must be 6 months in future)")
    migration_guide_url: Optional[str] = Field(default=None, description="URL to migration guide")
    reason: Optional[str] = Field(default=None, description="Reason for deprecation")

    @validator('retirement_date')
    def validate_retirement_date(cls, v):
        """Validate retirement date is at least 6 months in future"""
        from datetime import timedelta, timezone
        # Make sure both datetimes are timezone-aware for comparison
        now = datetime.now(timezone.utc)
        min_retirement = now + timedelta(days=180)  # 6 months
        
        # If v is naive, make it aware (assume UTC)
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        
        if v < min_retirement:
            raise ValueError('Retirement date must be at least 6 months in the future')
        return v


class DeprecateVersionResponse(BaseModel):
    """Response after deprecating a connector version"""
    
    connector_id: str
    version: str
    status: ConnectorStatus
    deprecated_at: datetime
    retirement_date: datetime
    migration_guide_url: Optional[str] = None

    class Config:
        use_enum_values = True


# ============================================
# Error Response
# ============================================

class ErrorResponse(BaseModel):
    """Standard error response"""
    
    status: str = Field(default="error", description="Status")
    error_code: str = Field(..., description="Error code")
    message: str = Field(..., description="Human-readable error message")
    details: Optional[Dict[str, Any]] = Field(default=None, description="Additional error details")

