"""
Unit tests for Events API endpoints.
"""

import pytest
from unittest.mock import patch, MagicMock, AsyncMock
from fastapi.testclient import TestClient

from reinvention_ai_connectors.main import app
from reinvention_ai_connectors.services.auth_service import get_current_tenant


async def mock_get_current_tenant():
    return "tenant-1"


class TestEventsAPI:
    """Tests for GET /v1/events/."""

    def test_list_events_returns_200(self):
        """List events returns 200 and list of event types."""
        events = [
            {"event_type": "connector.invoked", "description": "Connector invocation event"},
            {"event_type": "connector.denied", "description": "Connector invocation denied"},
        ]
        mock_svc = MagicMock()
        mock_svc.list_event_types = AsyncMock(return_value=events)

        with patch("reinvention_ai_connectors.api_endpoints.events.EventsService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_current_tenant] = mock_get_current_tenant
                client = TestClient(app)
                response = client.get("/v1/events/")
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) >= 1
        assert "event_type" in data[0]
        assert "description" in data[0]

    def test_list_events_returns_500_on_service_error(self):
        """List events returns 500 when service raises."""
        mock_svc = MagicMock()
        mock_svc.list_event_types = AsyncMock(side_effect=Exception("Service error"))

        with patch("reinvention_ai_connectors.api_endpoints.events.EventsService", return_value=mock_svc):
            try:
                app.dependency_overrides[get_current_tenant] = mock_get_current_tenant
                client = TestClient(app)
                response = client.get("/v1/events/")
            finally:
                app.dependency_overrides.clear()

        assert response.status_code == 500
