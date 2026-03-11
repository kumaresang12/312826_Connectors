"""
Unit tests for database module
"""

import pytest
from unittest.mock import AsyncMock, patch

from reinvention_ai_connectors.db_operations.database import get_db, AsyncSessionLocal


@pytest.mark.asyncio
async def test_get_db():
    """Test get_db yields a session"""
    with patch('reinvention_ai_connectors.db_operations.database.AsyncSessionLocal') as mock_session_local:
        mock_session = AsyncMock()
        mock_session.close = AsyncMock()
        
        # Setup async context manager
        async_cm = AsyncMock()
        async_cm.__aenter__.return_value = mock_session
        async_cm.__aexit__.return_value = None
        mock_session_local.return_value = async_cm
        
        async for session in get_db():
            assert session is not None
            break


@pytest.mark.asyncio
async def test_get_db_closes_session():
    """Test get_db closes session after use"""
    with patch('reinvention_ai_connectors.db_operations.database.AsyncSessionLocal') as mock_session_local:
        mock_session = AsyncMock()
        mock_session.close = AsyncMock()
        
        # Setup async context manager
        async_cm = AsyncMock()
        async_cm.__aenter__.return_value = mock_session
        async_cm.__aexit__.return_value = None
        mock_session_local.return_value = async_cm
        
        async for session in get_db():
            pass
        
        mock_session.close.assert_called_once()


def test_async_session_local_exists():
    """Test AsyncSessionLocal is properly configured"""
    assert AsyncSessionLocal is not None


def test_base_exists():
    """Test Base declarative base exists"""
    from reinvention_ai_connectors.db_operations.database import Base
    assert Base is not None
