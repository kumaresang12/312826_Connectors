"""
Unit tests for data model enums
"""

import pytest
from reinvention_ai_connectors.data_models.enums import (
    ConnectorStatus,
    ProviderType,
    AuthType,
    PIIHandling,
    OperationType,
    CatalogAuditAction,
    FilteringRuleType,
    InvocationStatus,
    PolicyDecision,
    TokenAccessResult,
    TransportType
)


def test_connector_status_values():
    """Test ConnectorStatus enum values"""
    assert ConnectorStatus.ACTIVE.value == "active"
    assert ConnectorStatus.DEPRECATED.value == "deprecated"
    assert ConnectorStatus.RETIRED.value == "retired"


def test_provider_type_values():
    """Test ProviderType enum values"""
    assert ProviderType.SAAS.value == "saas"
    assert ProviderType.API.value == "api"
    assert ProviderType.MCP.value == "mcp"
    assert ProviderType.CUSTOM.value == "custom"


def test_auth_type_values():
    """Test AuthType enum values"""
    assert AuthType.OAUTH2.value == "oauth2"
    assert AuthType.API_KEY.value == "api_key"
    assert AuthType.BASIC.value == "basic"
    assert AuthType.NONE.value == "none"


def test_pii_handling_values():
    """Test PIIHandling enum values"""
    assert PIIHandling.SUPPORTED.value == "supported"
    assert PIIHandling.NOT_SUPPORTED.value == "not_supported"


def test_operation_type_values():
    """Test OperationType enum values"""
    assert OperationType.READ.value == "read"
    assert OperationType.WRITE.value == "write"
    assert OperationType.DELETE.value == "delete"


def test_catalog_audit_action_values():
    """Test CatalogAuditAction enum values"""
    assert CatalogAuditAction.REGISTER.value == "register"
    assert CatalogAuditAction.DEPRECATE.value == "deprecate"
    assert CatalogAuditAction.RETIRE.value == "retire"
    assert CatalogAuditAction.UPDATE.value == "update"


def test_filtering_rule_type_values():
    """Test FilteringRuleType enum values"""
    assert FilteringRuleType.CONTENT_TYPE.value == "content_type"
    assert FilteringRuleType.PII.value == "pii"
    assert FilteringRuleType.SIZE.value == "size"
    assert FilteringRuleType.CUSTOM_REGEX.value == "custom_regex"


def test_invocation_status_values():
    """Test InvocationStatus enum values"""
    assert InvocationStatus.SUCCESS.value == "success"
    assert InvocationStatus.FAILURE.value == "failure"
    assert InvocationStatus.DENIED.value == "denied"


def test_policy_decision_values():
    """Test PolicyDecision enum values"""
    assert PolicyDecision.ALLOW.value == "allow"
    assert PolicyDecision.DENY.value == "deny"


def test_token_access_result_values():
    """Test TokenAccessResult enum values"""
    assert TokenAccessResult.SUCCESS.value == "success"
    assert TokenAccessResult.FAILURE.value == "failure"


def test_transport_type_values():
    """Test TransportType enum values"""
    assert TransportType.HTTPS.value == "https"
    assert TransportType.SSE.value == "sse"
    assert TransportType.STREAMABLE_HTTP.value == "streamable-http"
    assert TransportType.WEB_SOCKETS.value == "web-sockets"


def test_connector_status_is_string():
    """Test ConnectorStatus inherits from str"""
    assert isinstance(ConnectorStatus.ACTIVE, str)


def test_provider_type_is_string():
    """Test ProviderType inherits from str"""
    assert isinstance(ProviderType.API, str)


def test_all_enums_unique_values():
    """Test that enum values are unique within each enum"""
    connector_statuses = set(s.value for s in ConnectorStatus)
    assert len(connector_statuses) == len(ConnectorStatus)
    
    provider_types = set(p.value for p in ProviderType)
    assert len(provider_types) == len(ProviderType)
    
    auth_types = set(a.value for a in AuthType)
    assert len(auth_types) == len(AuthType)
