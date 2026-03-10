"""
Data Models Package - SQLAlchemy ORM Models for Database

This package contains ONLY SQLAlchemy models for database table creation.
For Pydantic API validation models, see connectors.schemas package.
"""

# ============================================
# SQLAlchemy Base & Session Management
# ============================================
from reinvention_ai_connectors.data_models.base import (
    Base,
    engine,
    SessionLocal,
    get_db,
    get_db_context,
    init_db,
    drop_db,
)

# ============================================
# SQLAlchemy Enums
# ============================================
from reinvention_ai_connectors.data_models.enums import (
    ConnectorStatus as DBConnectorStatus,
    ProviderType,
    AuthType,
    PIIHandling,
    OperationType,
    CatalogAuditAction,
    FilteringRuleType,
    InvocationStatus,
    PolicyDecision,
    TokenAccessResult,
)

# ============================================
# SQLAlchemy Catalog Models
# ============================================
from reinvention_ai_connectors.data_models.catalog_models import (
    Connector as DBConnector,
    Operation as DBOperation,
    TenantAllowlist as DBTenantAllowlist,
    CatalogAudit,
    FilteringRule,
    TenantRegion,
)

# ============================================
# SQLAlchemy Audit Models
# ============================================
from reinvention_ai_connectors.data_models.audit_models import (
    InvocationAudit,
    PolicyDecisionLog,
    TokenAccessAudit,
)

__all__ = [
    # Base & Session Management
    "Base",
    "engine",
    "SessionLocal",
    "get_db",
    "get_db_context",
    "init_db",
    "drop_db",
    # Enums
    "DBConnectorStatus",
    "ProviderType",
    "AuthType",
    "PIIHandling",
    "OperationType",
    "CatalogAuditAction",
    "FilteringRuleType",
    "InvocationStatus",
    "PolicyDecision",
    "TokenAccessResult",
    # Catalog Models
    "DBConnector",
    "DBOperation",
    "DBTenantAllowlist",
    "CatalogAudit",
    "FilteringRule",
    "TenantRegion",
    # Audit Models
    "InvocationAudit",
    "PolicyDecisionLog",
    "TokenAccessAudit",
]

