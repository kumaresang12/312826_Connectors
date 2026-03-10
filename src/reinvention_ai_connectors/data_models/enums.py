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


class CatalogAuditAction(str, Enum):
    """Catalog audit action"""
    REGISTER = "register"
    DEPRECATE = "deprecate"
    RETIRE = "retire"
    UPDATE = "update"


class FilteringRuleType(str, Enum):
    """Filtering rule type"""
    CONTENT_TYPE = "content_type"
    PII = "pii"
    SIZE = "size"
    CUSTOM_REGEX = "custom_regex"


class InvocationStatus(str, Enum):
    """Invocation status"""
    SUCCESS = "success"
    FAILURE = "failure"
    DENIED = "denied"


class PolicyDecision(str, Enum):
    """Policy decision"""
    ALLOW = "allow"
    DENY = "deny"


class TokenAccessResult(str, Enum):
    """Token access result"""
    SUCCESS = "success"
    FAILURE = "failure"


class TransportType(str, Enum):
    """Transport mechanism used by the connector"""
    HTTPS = "https"
    SSE = "sse"
    STREAMABLE_HTTP = "streamable-http"
    WEB_SOCKETS = "web-sockets" 