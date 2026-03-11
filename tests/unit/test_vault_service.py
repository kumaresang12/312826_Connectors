"""
Unit tests for VaultService.
"""

import pytest
from unittest.mock import patch

from reinvention_ai_connectors.services.vault_service import VaultService


@pytest.mark.asyncio
async def test_vault_service_exchange_token_returns_token():
    """exchange_token returns token when token_ref is provided."""
    with patch("reinvention_ai_connectors.services.vault_service.settings") as mock_settings:
        mock_settings.VAULT_URL = "http://vault:8200"
        mock_settings.VAULT_ROLE = "role"
        mock_settings.VAULT_TIMEOUT = 5
        svc = VaultService()
    token = await svc.exchange_token("tenant:conn:prod", "tenant-1")
    assert token == "vault_token_placeholder"


@pytest.mark.asyncio
async def test_vault_service_exchange_token_raises_when_no_ref():
    """exchange_token raises ValueError when token_ref is None."""
    with patch("reinvention_ai_connectors.services.vault_service.settings") as mock_settings:
        mock_settings.VAULT_URL = "http://vault:8200"
        mock_settings.VAULT_ROLE = "role"
        mock_settings.VAULT_TIMEOUT = 5
        svc = VaultService()
    with pytest.raises(ValueError, match="token_ref is required"):
        await svc.exchange_token(None, "tenant-1")
