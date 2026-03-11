"""
Unit tests for CatalogService
"""

import pytest
from reinvention_ai_connectors.services.catalog_service import CatalogService


@pytest.mark.asyncio
async def test_catalog_service_init():
    """Test CatalogService initialization"""
    service = CatalogService()
    assert service is not None

