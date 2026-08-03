"""Smoke tests for the policy-plane FastAPI routes."""

from __future__ import annotations

from pathlib import Path

import pytest
from cf_authz import InMemoryFGAClient, Tuple, parse_fga_model
from cf_policy import InMemoryBundleStore, PolicyEngine, load_bundles_from_dir
from httpx import ASGITransport, AsyncClient
from policy_plane import create_app

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BUNDLES_DIR = _REPO_ROOT / "deploy" / "policy" / "opa"
_MODEL_PATH = _REPO_ROOT / "deploy" / "policy" / "openfga" / "model.fga"


@pytest.fixture()
async def app_client() -> AsyncClient:
    # Build a fully preloaded engine + FGA client so the tests are
    # deterministic and don't depend on startup ordering.
    store = InMemoryBundleStore()
    engine = PolicyEngine(store)
    for bundle in load_bundles_from_dir(_BUNDLES_DIR):
        await store.put(bundle)
        await engine.compile_bundle(bundle)

    fga = InMemoryFGAClient(parse_fga_model(_MODEL_PATH.read_text(encoding="utf-8")))
    await fga.write(
        (
            Tuple(user="caller:alice", relation="member", object="tenant:acme"),
            Tuple(user="tenant:acme", relation="tenant", object="connector:sf"),
            Tuple(
                user="connector:sf",
                relation="connector",
                object="tool:sf__create_order",
            ),
        )
    )

    app = create_app(engine=engine, fga_client=fga)
    # `startup` still runs but our injected values are already there,
    # so the defaults never overwrite them.
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://policy-plane"
    ) as client:
        yield client


async def test_healthz(app_client: AsyncClient) -> None:
    resp = await app_client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_authz_check_allows_via_tenant_membership(
    app_client: AsyncClient,
) -> None:
    resp = await app_client.post(
        "/v1/authz/check",
        json={
            "tuple": {
                "user": "caller:alice",
                "relation": "can_invoke",
                "object": "tool:sf__create_order",
            }
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["allowed"] is True


async def test_authz_check_denies_non_member(app_client: AsyncClient) -> None:
    resp = await app_client.post(
        "/v1/authz/check",
        json={
            "tuple": {
                "user": "caller:zed",
                "relation": "can_invoke",
                "object": "tool:sf__create_order",
            }
        },
    )
    assert resp.status_code == 200
    assert resp.json()["allowed"] is False


async def test_policy_evaluate_sod_deny_on_conflict(
    app_client: AsyncClient,
) -> None:
    resp = await app_client.post(
        "/v1/policy/evaluate",
        json={
            "tenant_id": None,
            "bundle": "sod",
            "package": "cf.sod",
            "payload": {"caller": {"sod_conflict": True}},
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["allow"] is False
    assert any("sod violation" in r for r in body["reasons"])


async def test_policy_evaluate_sod_allow_on_no_conflict(
    app_client: AsyncClient,
) -> None:
    resp = await app_client.post(
        "/v1/policy/evaluate",
        json={
            "bundle": "sod",
            "package": "cf.sod",
            "payload": {"caller": {"sod_conflict": False}},
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["allow"] is True


async def test_policy_evaluate_missing_bundle_denies(
    app_client: AsyncClient,
) -> None:
    resp = await app_client.post(
        "/v1/policy/evaluate",
        json={
            "bundle": "does_not_exist",
            "package": "cf.nowhere",
            "payload": {},
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["allow"] is False
    assert any("no bundle found" in r for r in body["reasons"])
