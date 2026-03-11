"""
Pytest configuration and fixtures
"""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch
import sys
import os

# Set testing environment variable to prevent database connections
os.environ['TESTING'] = 'true'

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))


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
    session.execute = AsyncMock()
    session.add = MagicMock()
    yield session


@pytest.fixture
def mock_tenant_id():
    """Mock tenant ID for testing"""
    return "test_tenant"


