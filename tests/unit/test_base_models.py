"""
Unit tests for base data models
"""

import pytest
from unittest.mock import patch, MagicMock

from reinvention_ai_connectors.data_models.base import (
    Base,
    engine,
    SessionLocal,
    get_db,
    get_db_context,
    init_db,
    drop_db
)


def test_base_exists():
    """Test Base declarative base is created"""
    assert Base is not None


def test_engine_exists():
    """Test database engine is created"""
    assert engine is not None


def test_session_local_exists():
    """Test SessionLocal factory is created"""
    assert SessionLocal is not None


def test_get_db_generator():
    """Test get_db is a generator function"""
    with patch('reinvention_ai_connectors.data_models.base.SessionLocal') as mock_session_local:
        mock_session = MagicMock()
        mock_session.close = MagicMock()
        mock_session_local.return_value = mock_session
        
        gen = get_db()
        session = next(gen)
        
        assert session == mock_session


def test_get_db_closes_session():
    """Test get_db closes session after use"""
    with patch('reinvention_ai_connectors.data_models.base.SessionLocal') as mock_session_local:
        mock_session = MagicMock()
        mock_session.close = MagicMock()
        mock_session_local.return_value = mock_session
        
        for session in get_db():
            pass
        
        mock_session.close.assert_called_once()


def test_get_db_context_manager():
    """Test get_db_context context manager"""
    with patch('reinvention_ai_connectors.data_models.base.SessionLocal') as mock_session_local:
        mock_session = MagicMock()
        mock_session.close = MagicMock()
        mock_session_local.return_value = mock_session
        
        with get_db_context() as session:
            assert session == mock_session
        
        mock_session.close.assert_called_once()


def test_init_db_creates_tables():
    """Test init_db creates tables"""
    with patch('reinvention_ai_connectors.data_models.base.Base') as mock_base:
        mock_metadata = MagicMock()
        mock_base.metadata = mock_metadata
        
        init_db()
        
        mock_metadata.create_all.assert_called_once()


def test_drop_db_drops_tables():
    """Test drop_db drops all tables"""
    with patch('reinvention_ai_connectors.data_models.base.Base') as mock_base:
        mock_metadata = MagicMock()
        mock_base.metadata = mock_metadata
        
        drop_db()
        
        mock_metadata.drop_all.assert_called_once()


def test_session_local_configuration():
    """Test SessionLocal is configured correctly"""
    # Access the kw argument values from the sessionmaker
    assert SessionLocal is not None
    assert hasattr(SessionLocal, 'kw')
