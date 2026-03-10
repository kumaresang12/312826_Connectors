"""
Unit tests for OPAService and PolicyDecision.
"""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock
import httpx

from reinvention_ai_connectors.services.opa_service import OPAService, PolicyDecision
from reinvention_ai_connectors.schemas.invoke import InvokeRequest, Region, Classification


def _make_invoke_request(
    operation: str = "get_weather",
    region: str = "US-EAST",
    connector_id: str = "conn-1",
    invocation_id: str = "inv-1",
    trace_id: str = "trace-1",
    tenant_id: str = "tenant-1",
) -> InvokeRequest:
    return InvokeRequest(
        idempotency_key="run-1-step-1-1",
        tenant_id=tenant_id,
        region=Region(region),
        classification=Classification.PUBLIC,
        trace_id=trace_id,
        invocation_id=invocation_id,
        connector_id=connector_id,
        operation=operation,
        input={},
    )


class TestPolicyDecision:
    """Tests for PolicyDecision named tuple."""

    def test_policy_decision_allowed(self):
        d = PolicyDecision(allowed=True, decision_id="dec-1", reason=None)
        assert d.allowed is True
        assert d.decision_id == "dec-1"
        assert d.reason is None

    def test_policy_decision_denied_with_reason(self):
        d = PolicyDecision(allowed=False, decision_id="dec-2", reason="Not in allowlist")
        assert d.allowed is False
        assert d.reason == "Not in allowlist"


class TestOPAService:
    """Tests for OPAService."""

    def test_init_uses_settings_defaults(self):
        with patch("reinvention_ai_connectors.services.opa_service.settings") as mock_settings:
            mock_settings.OPA_URL = "http://opa:8181"
            mock_settings.OPA_TIMEOUT = 10
            svc = OPAService()
            assert svc.base_url == "http://opa:8181"
            assert svc.timeout == 10.0

    def test_init_custom_base_url_and_timeout(self):
        svc = OPAService(base_url="http://custom:8181", timeout=3.0)
        assert svc.base_url == "http://custom:8181"
        assert svc.timeout == 3.0

    def test_init_strips_trailing_slash_from_base_url(self):
        svc = OPAService(base_url="http://opa:8181/")
        assert svc.base_url == "http://opa:8181"

    def test_data_url(self):
        svc = OPAService(base_url="http://opa:8181")
        url = svc._data_url("connectors/allowlist")
        assert url == "http://opa:8181/v1/data/connectors/allowlist"

    @pytest.mark.asyncio
    async def test_evaluate_policy_allowed(self):
        """OPA returns allow=True in result."""
        request = _make_invoke_request(operation="op1", region="US-EAST")
        
        # Mock httpx.AsyncClient response
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "result": {
                "allow": True,
                "reason": None
            }
        }
        mock_response.raise_for_status = MagicMock()
        
        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.__aenter__.return_value = mock_client
            mock_client.__aexit__.return_value = AsyncMock()
            mock_client.post = AsyncMock(return_value=mock_response)
            mock_client_class.return_value = mock_client
            
            svc = OPAService(base_url="http://opa:8181", timeout=5.0)
            decision = await svc.evaluate_policy(request, "tenant-1")

        assert decision.allowed is True
        assert decision.decision_id is not None
