"""
Pytest configuration and fixtures
"""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch


@pytest.fixture
def client():
    """Test client fixture - imports lazily to avoid module-level errors"""
    with patch('reinvention_ai_connectors.db_operations.database.engine'):
        from fastapi.testclient import TestClient
        from reinvention_ai_connectors.main import app
        return TestClient(app)


@pytest.fixture
async def db_session():
    """Database session fixture for testing"""
    session = AsyncMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.close = AsyncMock()
    yield session


@pytest.fixture
def mock_tenant_id():
    """Mock tenant ID for testing"""
    return "test_tenant"


@pytest.fixture(autouse=True)
def mock_database_engine():
    """Auto-mock database engine to prevent connection attempts during test collection"""
    with patch('reinvention_ai_connectors.db_operations.database.create_async_engine'):
        yield

