"""
Unit tests for PolicyEvaluator (OPA policy evaluator).
"""

import pytest
from unittest.mock import patch

from reinvention_ai_connectors.opa_validation.policy_evaluator import PolicyEvaluator


class TestPolicyEvaluator:
    """Tests for PolicyEvaluator."""

    def test_init_loads_settings(self):
        with patch("reinvention_ai_connectors.opa_validation.policy_evaluator.settings") as mock_settings:
            mock_settings.OPA_URL = "http://opa:8181"
            mock_settings.OPA_TIMEOUT = 5
            evaluator = PolicyEvaluator()
            assert evaluator.opa_url == "http://opa:8181"
            assert evaluator.opa_timeout == 5

    @pytest.mark.asyncio
    async def test_evaluate_allowlist_policy_returns_stub(self):
        evaluator = PolicyEvaluator()
        result = await evaluator.evaluate_allowlist_policy(
            tenant_id="t1",
            connector_id="c1",
            operation="op1",
        )
        assert result["allowed"] is True
        assert "reason" in result

    @pytest.mark.asyncio
    async def test_evaluate_quota_policy_returns_stub(self):
        evaluator = PolicyEvaluator()
        result = await evaluator.evaluate_quota_policy(
            tenant_id="t1",
            connector_id="c1",
        )
        assert result["allowed"] is True
        assert result["quota_remaining"] == 100

    @pytest.mark.asyncio
    async def test_evaluate_residency_policy_returns_stub(self):
        evaluator = PolicyEvaluator()
        result = await evaluator.evaluate_residency_policy(
            tenant_id="t1",
            region="US-EAST",
        )
        assert result["allowed"] is True
        assert result["region"] == "US-EAST"
