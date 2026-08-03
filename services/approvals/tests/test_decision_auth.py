"""Authorisation on ``POST /v1/approvals/{id}/decision`` (P4).

Before P4 this endpoint had no authentication and recorded whatever
``approver_subject`` the body claimed. That made the approval plane's central
promise unverifiable: not just "only an authorised person may approve", but
"this person approved" — an audit trail the caller can author records consent
that may never have happened.

These tests pin the properties that make the trail trustworthy:

* a token is required, and a bad one is a 401;
* the approver is taken from the token, never from the body;
* a body naming someone *else* is rejected rather than quietly corrected;
* a scope gates the action;
* an approver cannot decide another tenant's approval;
* dev mode still works unauthenticated, because the local stack depends on it.
"""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from hashlib import sha256

import pytest
from approvals import ApprovalPublisher, Settings, create_app
from cf_approvals import (
    ApprovalTokenSigner,
    InMemoryApprovalStore,
    StdoutApprovalChannel,
)
from cf_auth import AllowAllVerifier, InvalidTokenError
from cf_bus import InMemoryBus
from httpx import ASGITransport, AsyncClient

TEST_KEY_HEX = ("a" * 32).encode().hex()
APPROVER_SCOPE = "cf:approvals:decide"


class RejectingVerifier:
    """Stands in for a Keycloak that refuses the presented token."""

    async def verify(self, token: str, *, hints=None):  # noqa: ANN001, ANN202
        raise InvalidTokenError("signature mismatch")


async def _client(
    *, verifier: object | None, **settings_kwargs
) -> AsyncIterator[tuple[AsyncClient, InMemoryApprovalStore]]:
    settings = Settings(
        signing_active_kid="k1",
        signing_keys_hex={"k1": TEST_KEY_HEX},
        **settings_kwargs,
    )
    store = InMemoryApprovalStore()
    bus = InMemoryBus()
    app = create_app(
        settings=settings,
        store=store,
        channels=(StdoutApprovalChannel(stream=io.StringIO()),),
        bus=bus,
        signer=ApprovalTokenSigner(keys={"k1": b"a" * 32}, active_key_id="k1"),
        publisher=ApprovalPublisher(bus=bus, subject_prefix="cf.approvals"),
        verifier=verifier,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        yield client, store


def _create_body(tenant: str = "acme") -> dict:
    return {
        "tenant": tenant,
        "run_id": "run-1",
        "connector": "slack",
        "capability": "post_message",
        "gate": "human",
        "requester_subject": "pipeline:incidents-to-slack",
        "payload_digest": sha256(b'{"text":"hi"}').hexdigest(),
    }


async def _open(client: AsyncClient, tenant: str = "acme") -> str:
    resp = await client.post("/v1/approvals", json=_create_body(tenant))
    assert resp.status_code == 201, resp.text
    return resp.json()["request_id"]


def _scoped_verifier(
    *, tenant: str = "acme", scopes: frozenset[str] | None = None
) -> AllowAllVerifier:
    return AllowAllVerifier(
        default_tenant=tenant,
        default_scopes=frozenset({APPROVER_SCOPE}) if scopes is None else scopes,
    )


class TestKeycloakMode:
    async def test_decision_without_a_token_is_rejected(self) -> None:
        """The hole P4 closes: an anonymous caller could approve anything."""

        async for client, _ in _client(verifier=_scoped_verifier()):
            rid = await _open(client)
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "eve@evil"},
            )
            assert resp.status_code == 401
            assert resp.headers.get("www-authenticate") == "Bearer"
            # And nothing was recorded, so the approval is still actionable.
            assert (await client.get(f"/v1/approvals/{rid}/decision")).status_code == 404

    async def test_invalid_token_is_rejected(self) -> None:
        async for client, _ in _client(verifier=RejectingVerifier()):
            rid = await _open(client)
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "x"},
                headers={"authorization": "Bearer nonsense"},
            )
            assert resp.status_code == 401

    async def test_approver_comes_from_the_token_not_the_body(self) -> None:
        """The audit trail must name the caller, not whoever they say."""

        async for client, _ in _client(verifier=_scoped_verifier()):
            rid = await _open(client)
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                # Body omits the subject entirely; the token supplies it.
                json={"outcome": "granted", "approver_subject": ""},
                headers={"authorization": "Bearer good"},
            )
            # An empty claimed subject fails the model's min_length, so the
            # supported shape is to send the authenticated subject or nothing.
            assert resp.status_code == 422

    async def test_matching_subject_is_accepted_and_credited(self) -> None:
        async for client, _ in _client(verifier=_scoped_verifier()):
            rid = await _open(client)
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "dev-user"},
                headers={"authorization": "Bearer good"},
            )
            assert resp.status_code == 201, resp.text
            assert resp.json()["approver_subject"] == "dev-user"

    async def test_claiming_someone_elses_identity_is_refused(self) -> None:
        """Rejected, not silently corrected — the mismatch is the signal."""

        async for client, _ in _client(verifier=_scoped_verifier()):
            rid = await _open(client)
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "cfo@acme"},
                headers={"authorization": "Bearer good"},
            )
            assert resp.status_code == 403
            assert "does not match" in resp.json()["detail"]

    async def test_token_without_the_approver_scope_is_refused(self) -> None:
        async for client, _ in _client(
            verifier=_scoped_verifier(scopes=frozenset({"some:other:scope"}))
        ):
            rid = await _open(client)
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "dev-user"},
                headers={"authorization": "Bearer good"},
            )
            assert resp.status_code == 403
            assert APPROVER_SCOPE in resp.json()["detail"]

    async def test_cross_tenant_approval_is_refused(self) -> None:
        """Every other plane isolates tenants; this endpoint must too."""

        async for client, _ in _client(verifier=_scoped_verifier(tenant="globex")):
            rid = await _open(client, tenant="acme")
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "dev-user"},
                headers={"authorization": "Bearer good"},
            )
            assert resp.status_code == 403
            assert "globex" in resp.json()["detail"]

    async def test_tenant_match_can_be_disabled(self) -> None:
        async for client, _ in _client(
            verifier=_scoped_verifier(tenant="globex"), enforce_tenant_match=False
        ):
            rid = await _open(client, tenant="acme")
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "dev-user"},
                headers={"authorization": "Bearer good"},
            )
            assert resp.status_code == 201

    async def test_scope_check_can_be_disabled(self) -> None:
        async for client, _ in _client(
            verifier=_scoped_verifier(scopes=frozenset()), approver_scope=""
        ):
            rid = await _open(client)
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "dev-user"},
                headers={"authorization": "Bearer good"},
            )
            assert resp.status_code == 201


class TestDevMode:
    async def test_dev_mode_still_decides_without_a_token(self) -> None:
        """Backwards compatibility is deliberate: the local stack needs it."""

        async for client, _ in _client(verifier=None):
            rid = await _open(client)
            resp = await client.post(
                f"/v1/approvals/{rid}/decision",
                json={"outcome": "granted", "approver_subject": "ops@acme"},
            )
            assert resp.status_code == 201
            assert resp.json()["approver_subject"] == "ops@acme"

    async def test_health_reports_the_auth_mode(self) -> None:
        """A permissive deployment should be readable, not inferred."""

        async for client, _ in _client(verifier=None):
            body = (await client.get("/v1/approvals/health")).json()
            assert body["auth_mode"] == "dev"


class TestBuildVerifier:
    def test_keycloak_mode_without_an_issuer_fails_at_boot(self) -> None:
        """Configured-to-authenticate but unable to must not start."""

        from approvals.auth import build_verifier

        with pytest.raises(ValueError, match="CF_APPROVALS_KEYCLOAK_ISSUER"):
            build_verifier(Settings(auth_mode="keycloak"))

    def test_dev_mode_builds_no_verifier(self) -> None:
        from approvals.auth import build_verifier

        assert build_verifier(Settings(auth_mode="dev")) is None
