from sqlalchemy import (
    Column, String, Integer, Boolean, Text, TIMESTAMP,
    ForeignKey, ForeignKeyConstraint, Index, CheckConstraint, func
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from datetime import datetime

from .base import Base
from .enums import (
    ConnectorStatus, ProviderType, AuthType, PIIHandling,
    OperationType, CatalogAuditAction, FilteringRuleType
)


class Connector(Base):
    """
    Connector registry (immutable versions)
    Each connector version is a separate immutable record
    """
    __tablename__ = "connectors"

    # Identity
    connector_id = Column(String(255), primary_key=True, nullable=False)
    version = Column(String(50), primary_key=True, nullable=False)
    connector_name = Column(String(255), nullable=False)
    connector_type = Column(String(255), nullable=False)
    transport_type = Column(String(50), nullable=False)

    # Provider
    provider = Column(String(255), nullable=False)
    provider_type = Column(String(50), nullable=False)



    # Lifecycle
    status = Column(String(50), nullable=False, default=ConnectorStatus.ACTIVE.value)
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.now())
    deprecated_at = Column(TIMESTAMP, nullable=True)
    retirement_date = Column(TIMESTAMP, nullable=True)

    # Capabilities
    regions_supported = Column(JSONB, nullable=False)  # Array of regions

    # Schemas
    base_url = Column(String(1024), nullable=True)
    auth_type = Column(String(50), nullable=False)
    auth_config = Column(JSONB, nullable=True)

    # Metadata
    description = Column(Text, nullable=False)
    documentation_url = Column(String(1024), nullable=True)
    icon_url = Column(String(1024), nullable=True)
    tags = Column(JSONB, nullable=True)  # Array of tags

    # Compliance
    data_classification_support = Column(JSONB, nullable=False)
    pii_handling = Column(String(50), nullable=False)
    residency_constraints = Column(JSONB, nullable=True)

    # Relationships
    operations = relationship("Operation", back_populates="connector", cascade="all, delete-orphan")

    # Constraints
    __table_args__ = (
        CheckConstraint(
            provider_type.in_(['saas', 'api', 'mcp', 'custom']),
            name='ck_connectors_provider_type'
        ),
        CheckConstraint(
            status.in_(['active', 'deprecated', 'retired']),
            name='ck_connectors_status'
        ),
        CheckConstraint(
            auth_type.in_(['oauth2', 'api_key', 'basic', 'none']),
            name='ck_connectors_auth_type'
        ),
        CheckConstraint(
            pii_handling.in_(['supported', 'not_supported']),
            name='ck_connectors_pii_handling'
        ),
        Index('idx_connectors_status', 'status'),
        Index('idx_connectors_provider', 'provider'),
        Index('idx_connectors_regions', 'regions_supported', postgresql_using='gin'),
    )

    def __repr__(self):
        return f"<Connector(connector_id='{self.connector_id}', version='{self.version}', name='{self.connector_name}')>"


class Operation(Base):
    """
    Connector operations
    Each operation belongs to a specific connector version
    """
    __tablename__ = "operations"

    # Identity
    operation_id = Column(String(255), primary_key=True, nullable=False)
    connector_id = Column(String(255), primary_key=True, nullable=False)
    connector_version = Column(String(50), primary_key=True, nullable=False)

    # Operation details
    operation_name = Column(String(255), nullable=False)
    operation_version = Column(String(50), nullable=False)
    operation_type = Column(String(50), nullable=False)

    # Schemas
    request_schema = Column(JSONB, nullable=False)
    response_schema = Column(JSONB, nullable=False)

    # Behavior
    idempotent = Column(Boolean, nullable=False, default=False)
    long_running = Column(Boolean, nullable=False, default=False)
    timeout_seconds = Column(Integer, nullable=False, default=30)

    # Filtering
    filtering_required = Column(Boolean, nullable=False, default=False)
    default_filtering_rules = Column(JSONB, nullable=True)

    # Rate limiting
    rate_limit_per_minute = Column(Integer, nullable=True)

    # Documentation
    description = Column(Text, nullable=False)
    example_request = Column(JSONB, nullable=True)
    example_response = Column(JSONB, nullable=True)

    # Timestamps
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.now())

    # Foreign key relationship
    connector = relationship("Connector", back_populates="operations")

    # Constraints
    __table_args__ = (
        ForeignKeyConstraint(
            ['connector_id', 'connector_version'],
            ['connectors.connector_id', 'connectors.version'],
            ondelete="CASCADE"
        ),
        CheckConstraint(
            operation_type.in_(['read', 'write', 'delete']),
            name='ck_operations_operation_type'
        ),
        Index('idx_operations_connector', 'connector_id', 'connector_version'),
        Index('idx_operations_type', 'operation_type'),
    )

    def __repr__(self):
        return f"<Operation(operation_id='{self.operation_id}', name='{self.operation_name}')>"


class TenantAllowlist(Base):
    """
    Per-tenant connector/operation allowlists
    Controls which tenants can use which connectors and operations
    """
    __tablename__ = "tenant_allowlists"

    # Identity
    tenant_id = Column(String(255), primary_key=True, nullable=False)
    connector_id = Column(String(255), primary_key=True, nullable=False)

    # Configuration
    connector_version = Column(String(50), nullable=True)  # NULL = all versions allowed
    allowed_operations = Column(JSONB, nullable=True)  # NULL = all operations
    quotas = Column(JSONB, nullable=True)  # Rate limits, concurrency caps

    # Status
    enabled = Column(Boolean, nullable=False, default=True)

    # Audit
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.now())
    updated_at = Column(TIMESTAMP, nullable=False, server_default=func.now(), onupdate=func.now())
    created_by = Column(String(255), nullable=True)  # Admin who created allowlist

    # Constraints
    __table_args__ = (
        Index('idx_tenant_allowlists_tenant', 'tenant_id'),
        Index('idx_tenant_allowlists_connector', 'connector_id'),
        Index('idx_tenant_allowlists_enabled', 'enabled'),
    )

    def __repr__(self):
        return f"<TenantAllowlist(tenant_id='{self.tenant_id}', connector_id='{self.connector_id}', enabled={self.enabled})>"


class CatalogAudit(Base):
    """
    Audit trail for catalog changes
    Tracks all modifications to the connector catalog
    """
    __tablename__ = "catalog_audit"

    # Identity
    audit_id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Action
    action = Column(String(50), nullable=False)
    connector_id = Column(String(255), nullable=False)
    connector_version = Column(String(50), nullable=False)

    # Audit
    changed_by = Column(String(255), nullable=False)  # User or service identity
    changed_at = Column(TIMESTAMP, nullable=False, server_default=func.now())
    changes = Column(JSONB, nullable=False)  # What changed

    # Constraints
    __table_args__ = (
        CheckConstraint(
            action.in_(['register', 'deprecate', 'retire', 'update']),
            name='ck_catalog_audit_action'
        ),
        Index('idx_catalog_audit_connector', 'connector_id', 'connector_version'),
        Index('idx_catalog_audit_changed_at', 'changed_at'),
    )

    def __repr__(self):
        return f"<CatalogAudit(audit_id='{self.audit_id}', action='{self.action}', connector_id='{self.connector_id}')>"


class FilteringRule(Base):
    """
    Response filtering rules
    Controls how responses are filtered based on content type, PII, size, etc.
    """
    __tablename__ = "filtering_rules"

    # Identity
    rule_id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Scope
    connector_id = Column(String(255), nullable=True)  # NULL = applies to all connectors

    # Rule configuration
    rule_type = Column(String(50), nullable=False)
    rule_config = Column(JSONB, nullable=False)  # Rule-specific configuration

    # Status
    enabled = Column(Boolean, nullable=False, default=True)
    priority = Column(Integer, nullable=False, default=0)  # Lower number = higher priority

    # Timestamps
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.now())
    updated_at = Column(TIMESTAMP, nullable=False, server_default=func.now(), onupdate=func.now())

    # Constraints
    __table_args__ = (
        CheckConstraint(
            rule_type.in_(['content_type', 'pii', 'size', 'custom_regex']),
            name='ck_filtering_rules_rule_type'
        ),
        Index('idx_filtering_rules_connector', 'connector_id'),
        Index('idx_filtering_rules_type', 'rule_type'),
        Index('idx_filtering_rules_enabled', 'enabled'),
    )

    def __repr__(self):
        return f"<FilteringRule(rule_id='{self.rule_id}', rule_type='{self.rule_type}', enabled={self.enabled})>"


class TenantRegion(Base):
    """
    Tenant → Region mapping (for residency enforcement)
    Ensures tenant data stays in their designated region
    """
    __tablename__ = "tenant_regions"

    # Identity
    tenant_id = Column(String(255), primary_key=True, nullable=False)

    # Region
    primary_region = Column(String(50), nullable=False)  # US-EAST, EU-WEST, AP-SOUTH

    # Timestamps
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.now())
    updated_at = Column(TIMESTAMP, nullable=False, server_default=func.now(), onupdate=func.now())

    # Constraints
    __table_args__ = (
        Index('idx_tenant_regions_region', 'primary_region'),
    )

    def __repr__(self):
        return f"<TenantRegion(tenant_id='{self.tenant_id}', primary_region='{self.primary_region}')>"
