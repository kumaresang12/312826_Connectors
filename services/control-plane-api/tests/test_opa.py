"""OPA client tests. `HTTPOPAClient` isn't network-tested here (offline)."""

from __future__ import annotations

import pytest
from control_plane_api.opa import AllowAllOPAClient, HTTPOPAClient, build_default_client


@pytest.mark.asyncio
async def test_allow_all_client_returns_allow() -> None:
    decision = await AllowAllOPAClient().evaluate("cf.egress", {"host": "x"})
    assert decision.allow is True
    assert decision.reasons == ()


def test_build_default_client_no_url_returns_stub() -> None:
    assert isinstance(build_default_client(None), AllowAllOPAClient)


def test_build_default_client_with_url_returns_http_client() -> None:
    assert isinstance(build_default_client("http://opa:8181"), HTTPOPAClient)
