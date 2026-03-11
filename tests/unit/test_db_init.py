"""
Unit tests for db_init module
"""

import pytest
from unittest.mock import patch, MagicMock
from io import StringIO

from reinvention_ai_connectors.data_models.db_init import (
    show_tables,
    initialize_database,
    drop_database,
    reset_database
)


@pytest.fixture
def mock_input():
    """Mock input function"""
    with patch('builtins.input') as mock:
        yield mock


@pytest.fixture
def mock_print():
    """Mock print function"""
    with patch('builtins.print') as mock:
        yield mock


def test_show_tables(mock_print):
    """Test show_tables displays table list"""
    with patch('reinvention_ai_connectors.data_models.db_init.Base') as mock_base:
        mock_base.metadata.tables.keys.return_value = ['connectors', 'operations']
        
        show_tables()
        
        assert mock_print.called


@patch('reinvention_ai_connectors.data_models.db_init.init_db')
def test_initialize_database_confirmed(mock_init_db, mock_input, mock_print):
    """Test initialize_database with user confirmation"""
    mock_input.return_value = 'yes'
    
    initialize_database()
    
    mock_init_db.assert_called_once()


@patch('reinvention_ai_connectors.data_models.db_init.init_db')
def test_initialize_database_cancelled(mock_init_db, mock_input, mock_print):
    """Test initialize_database cancelled by user"""
    mock_input.return_value = 'no'
    
    initialize_database()
    
    mock_init_db.assert_not_called()


@patch('reinvention_ai_connectors.data_models.db_init.drop_db')
def test_drop_database_confirmed(mock_drop_db, mock_input, mock_print):
    """Test drop_database with correct confirmation"""
    mock_input.return_value = 'DELETE ALL DATA'
    
    drop_database()
    
    mock_drop_db.assert_called_once()


@patch('reinvention_ai_connectors.data_models.db_init.drop_db')
def test_drop_database_cancelled(mock_drop_db, mock_input, mock_print):
    """Test drop_database cancelled with incorrect confirmation"""
    mock_input.return_value = 'yes'
    
    drop_database()
    
    mock_drop_db.assert_not_called()


@patch('reinvention_ai_connectors.data_models.db_init.drop_db')
@patch('reinvention_ai_connectors.data_models.db_init.init_db')
def test_reset_database_confirmed(mock_init_db, mock_drop_db, mock_input, mock_print):
    """Test reset_database with confirmation"""
    mock_input.return_value = 'DELETE ALL DATA'
    
    reset_database()
    
    mock_drop_db.assert_called_once()
    mock_init_db.assert_called_once()


@patch('reinvention_ai_connectors.data_models.db_init.init_db')
@patch('reinvention_ai_connectors.data_models.db_init.drop_db')
def test_reset_database_cancelled(mock_drop_db, mock_init_db, mock_input, mock_print):
    """Test reset_database cancelled"""
    mock_input.return_value = 'no'
    
    reset_database()
    
    mock_drop_db.assert_not_called()
    mock_init_db.assert_not_called()
