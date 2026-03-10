"""
Unit tests for FilteringService.
"""

import pytest
from reinvention_ai_connectors.services.filtering_service import FilteringService, FilteredResponse
from reinvention_ai_connectors.schemas.invoke import RedactionSummary


class TestFilteringService:
    """Tests for FilteringService."""

    def test_init(self):
        svc = FilteringService()
        assert svc is not None

    @pytest.mark.asyncio
    async def test_filter_response_returns_payload_and_summary(self):
        svc = FilteringService()
        response = {"key": "value"}
        result = await svc.filter_response(
            response=response,
            tenant_id="tenant-1",
            classification="Public",
        )
        assert isinstance(result, FilteredResponse)
        assert result.filtered_payload == response
        assert result.redaction_summary is not None
        assert result.redaction_summary.original_size_bytes == len(str(response))
        assert result.redaction_summary.content_truncated is False

    @pytest.mark.asyncio
    async def test_detect_pii_returns_list(self):
        svc = FilteringService()
        result = await svc.detect_pii({"a": 1}, "tenant-1")
        assert isinstance(result, list)
        assert result == []
