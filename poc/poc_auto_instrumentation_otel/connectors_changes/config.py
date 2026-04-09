"""
Application configuration
"""

from pydantic_settings import BaseSettings
from pydantic import field_validator
from typing import List, Union


class Settings(BaseSettings):
    """Application settings"""

    # Application
    APP_NAME: str = "Connectors API"
    VERSION: str = "1.0.0"
    REGION: str = "US-EAST"
    DEBUG: bool = False
    DISABLE_AUTH: bool = False  # Never set True in production

    # Database
    DATABASE_URL: str = "postgresql://postgres-1:postgres-1@localhost:5432/postgres-1"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_IDEMPOTENCY_TTL: int = 3600  # 1 hour

    # OPA
    OPA_URL: str = "http://localhost:8181"
    OPA_TIMEOUT: int = 5
    OPA_POLICY_DECISION_PATH: str = "connectors/allowlist"

    # Vault
    VAULT_URL: str = "http://localhost:8200"
    VAULT_ROLE: str = "connectors-role"
    VAULT_TIMEOUT: int = 5

    # Kafka (Events)
    KAFKA_BOOTSTRAP_SERVERS: str = "localhost:9092"
    KAFKA_TOPIC_PREFIX: str = "connectors"

    # Security
    JWT_SECRET_KEY: str = ""
    JWT_ALGORITHM: str = "HS256"
    ALLOWED_ORIGINS: Union[str, List[str]] = ["*"]

    @field_validator("ALLOWED_ORIGINS", mode="before")
    @classmethod
    def parse_allowed_origins(cls, v):
        if isinstance(v, str):
            # If it's a single string like "*", return as list
            if v.strip() in ["*", '["*"]']:
                return ["*"]
            # If it's comma-separated, split it
            return [origin.strip() for origin in v.split(",")]
        return v

    # Response Filtering
    MAX_PAYLOAD_SIZE_MB: int = 10
    PII_DETECTION_ENABLED: bool = True

    # Performance
    REQUEST_TIMEOUT_SECONDS: int = 30
    MAX_REQUEST_TIMEOUT: int = 300

    # Tools API Integration (for testing distributed tracing)
    TOOLS_API_URL: str = "http://reinvention_ai-api:8000"
    TOOLS_API_TIMEOUT: int = 10

    # Keycloak JWT Token
    KEYCLOAK_URL: str = "http://localhost:8080"
    KEYCLOAK_REALM: str = "jwt-test-realm"
    KEYCLOAK_CLIENT_ID: str = "account"

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()

