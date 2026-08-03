"""Unit tests for the Phase 10 auth-broker plane.

Covers:

- `InMemoryAuthBroker.mint` returns credentials of the right kind per
  auth profile and honours `supported` restrictions.
- `renew` extends `expires_at`; a revoked lease raises
  `LeaseRevokedError`.
- `BrokerBackedSecretResolver.resolve` caches per-run, transparently
  renews before expiry, and re-mints after a revocation.
- `resolve_credential` gives structured payloads for STS / dynamic.
- `revoke_all` best-effort tears down leases at end-of-run.

`VaultAuthBroker` is exercised via `client_factory=` injection so no
real Vault is required.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cf_auth import (
    AuthBroker,
    BrokerBackedSecretResolver,
    BrokeredCredential,
    InMemoryAuthBroker,
    LeaseRevokedError,
    MintRequest,
    ProfileNotSupportedError,
    StaticTokenProvider,
    VaultAuthBroker,
    parse_kv_uri,
    parse_engine_uri,
)
from cf_core import SecretRef


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ref(uri: str, profile: str | None = None) -> SecretRef:
    return SecretRef(uri=uri, auth_profile=profile)  # type: ignore[arg-type]


def _mint_request(ref: SecretRef, *, ttl: int | None = None) -> MintRequest:
    return MintRequest(
        tenant="acme",
        connector="salesforce",
        run_id="run-1",
        ref=ref,
        ttl_seconds=ttl,
    )


# ---------------------------------------------------------------------------
# InMemoryAuthBroker
# ---------------------------------------------------------------------------


class TestInMemoryBroker:
    def test_satisfies_protocol(self) -> None:
        assert isinstance(InMemoryAuthBroker(), AuthBroker)

    @pytest.mark.asyncio
    async def test_mint_api_key_has_no_lease(self) -> None:
        broker = InMemoryAuthBroker()
        cred = await broker.mint(_mint_request(_ref("vault://kv/data/x", "api_key")))
        assert cred.kind == "api_key"
        assert cred.lease_id is None
        assert cred.expires_at is None
        assert cred.renewable is False

    @pytest.mark.asyncio
    async def test_mint_oauth2_returns_bearer_with_ttl(self) -> None:
        clock = datetime(2025, 1, 1, tzinfo=UTC)
        broker = InMemoryAuthBroker(now=lambda: clock)
        cred = await broker.mint(
            _mint_request(_ref("vault://kv/data/oauth/x", "oauth2_client_credentials"))
        )
        assert cred.kind == "bearer_token"
        assert cred.lease_id is not None
        assert cred.expires_at is not None
        assert cred.expires_at > clock

    @pytest.mark.asyncio
    async def test_mint_sts_returns_structured_value(self) -> None:
        broker = InMemoryAuthBroker()
        cred = await broker.mint(
            _mint_request(_ref("vault://aws/prod-role", "aws_iam_sts"))
        )
        assert cred.kind == "aws_sts"
        assert isinstance(cred.value, dict)
        assert set(cred.value) >= {"access_key", "secret_key", "session_token"}

    @pytest.mark.asyncio
    async def test_unsupported_profile_raises(self) -> None:
        broker = InMemoryAuthBroker(supported={"api_key"})
        with pytest.raises(ProfileNotSupportedError):
            await broker.mint(
                _mint_request(_ref("vault://kv/data/x", "oauth2_client_credentials"))
            )

    @pytest.mark.asyncio
    async def test_default_none_profile_falls_back_to_api_key(self) -> None:
        # Refs written before Phase 10 have auth_profile=None.
        broker = InMemoryAuthBroker(supported={"api_key"})
        cred = await broker.mint(_mint_request(_ref("vault://kv/data/legacy")))
        assert cred.kind == "api_key"

    @pytest.mark.asyncio
    async def test_renew_extends_expiry(self) -> None:
        clock = datetime(2025, 1, 1, tzinfo=UTC)
        broker = InMemoryAuthBroker(now=lambda: clock, ttl=timedelta(minutes=5))
        cred = await broker.mint(
            _mint_request(_ref("vault://aws/prod-role", "aws_iam_sts"))
        )
        original = cred.expires_at
        clock = clock + timedelta(minutes=2)
        # Re-bind broker's clock so renew sees the new "now".
        broker._now = lambda: clock  # type: ignore[assignment]
        renewed = await broker.renew(cred)
        assert renewed.expires_at is not None
        assert original is not None
        assert renewed.expires_at > original

    @pytest.mark.asyncio
    async def test_renew_raises_after_out_of_band_revocation(self) -> None:
        broker = InMemoryAuthBroker()
        cred = await broker.mint(
            _mint_request(_ref("vault://aws/prod-role", "aws_iam_sts"))
        )
        assert cred.lease_id is not None
        assert broker.revoke_lease_by_id(cred.lease_id) is True
        with pytest.raises(LeaseRevokedError):
            await broker.renew(cred)

    @pytest.mark.asyncio
    async def test_revoke_is_idempotent(self) -> None:
        broker = InMemoryAuthBroker()
        cred = await broker.mint(
            _mint_request(_ref("vault://aws/prod-role", "aws_iam_sts"))
        )
        await broker.revoke(cred)
        await broker.revoke(cred)  # second call is a no-op

    @pytest.mark.asyncio
    async def test_supported_profiles_reports_configured_set(self) -> None:
        broker = InMemoryAuthBroker(supported={"api_key", "vault_dynamic"})
        assert await broker.supported_profiles() == {"api_key", "vault_dynamic"}


# ---------------------------------------------------------------------------
# BrokerBackedSecretResolver
# ---------------------------------------------------------------------------


def _make_resolver(
    broker: AuthBroker, **kwargs: object
) -> BrokerBackedSecretResolver:
    return BrokerBackedSecretResolver(
        broker=broker,
        tenant="acme",
        connector="salesforce",
        run_id="run-1",
        **kwargs,  # type: ignore[arg-type]
    )


class TestBrokerBackedResolver:
    @pytest.mark.asyncio
    async def test_resolve_returns_string_for_bearer(self) -> None:
        broker = InMemoryAuthBroker()
        resolver = _make_resolver(broker)
        value = await resolver.resolve(
            _ref("vault://kv/data/x", "oauth2_client_credentials")
        )
        assert isinstance(value, str)
        assert value.startswith("bearer-")

    @pytest.mark.asyncio
    async def test_resolve_returns_json_string_for_structured(self) -> None:
        broker = InMemoryAuthBroker()
        resolver = _make_resolver(broker)
        value = await resolver.resolve(_ref("vault://aws/role", "aws_iam_sts"))
        # Structured payloads coerce to a stable JSON string.
        assert value.startswith("{") and "access_key" in value

    @pytest.mark.asyncio
    async def test_resolve_credential_gives_structured_value(self) -> None:
        broker = InMemoryAuthBroker()
        resolver = _make_resolver(broker)
        cred = await resolver.resolve_credential(_ref("vault://aws/role", "aws_iam_sts"))
        assert isinstance(cred.value, dict)
        assert "access_key" in cred.value

    @pytest.mark.asyncio
    async def test_resolve_caches_within_run(self) -> None:
        broker = InMemoryAuthBroker()
        resolver = _make_resolver(broker)
        ref = _ref("vault://aws/role", "aws_iam_sts")
        first = await resolver.resolve_credential(ref)
        second = await resolver.resolve_credential(ref)
        # Same lease id => broker was NOT called a second time.
        assert first.lease_id == second.lease_id

    @pytest.mark.asyncio
    async def test_expired_credential_is_renewed(self) -> None:
        clock = datetime(2025, 1, 1, tzinfo=UTC)
        broker = InMemoryAuthBroker(
            now=lambda: clock, ttl=timedelta(seconds=60)
        )
        resolver = _make_resolver(broker, now=lambda: clock)
        ref = _ref("vault://aws/role", "aws_iam_sts")
        first = await resolver.resolve_credential(ref)
        original_expiry = first.expires_at
        # Fast-forward past expiry; resolver should renew.
        clock = clock + timedelta(seconds=120)
        broker._now = lambda: clock  # type: ignore[assignment]
        resolver._now = lambda: clock  # type: ignore[assignment]
        second = await resolver.resolve_credential(ref)
        # Same lease id (renew, not re-mint) but later expiry.
        assert second.lease_id == first.lease_id
        assert original_expiry is not None
        assert second.expires_at is not None
        assert second.expires_at > original_expiry

    @pytest.mark.asyncio
    async def test_revoked_lease_triggers_remint(self) -> None:
        clock = datetime(2025, 1, 1, tzinfo=UTC)
        broker = InMemoryAuthBroker(
            now=lambda: clock, ttl=timedelta(seconds=60)
        )
        resolver = _make_resolver(broker, now=lambda: clock)
        ref = _ref("vault://aws/role", "aws_iam_sts")
        first = await resolver.resolve_credential(ref)
        # Simulate out-of-band revocation of the current lease.
        assert first.lease_id is not None
        assert broker.revoke_lease_by_id(first.lease_id) is True
        # Force cache expiry so the resolver tries renew (which will fail
        # with LeaseRevokedError) and then falls through to a fresh mint.
        clock = clock + timedelta(seconds=120)
        broker._now = lambda: clock  # type: ignore[assignment]
        resolver._now = lambda: clock  # type: ignore[assignment]
        second = await resolver.resolve_credential(ref)
        assert second.lease_id != first.lease_id  # new lease

    @pytest.mark.asyncio
    async def test_on_mint_hook_is_called(self) -> None:
        events: list[tuple[str, BrokeredCredential]] = []
        broker = InMemoryAuthBroker()
        resolver = _make_resolver(
            broker,
            on_mint=lambda profile, cred: events.append((profile, cred)),
        )
        await resolver.resolve(_ref("vault://aws/role", "aws_iam_sts"))
        assert len(events) == 1
        assert events[0][0] == "aws_iam_sts"

    @pytest.mark.asyncio
    async def test_on_mint_failure_hook_is_called(self) -> None:
        events: list[tuple[str, str]] = []
        broker = InMemoryAuthBroker(supported={"api_key"})
        resolver = _make_resolver(
            broker,
            on_mint_failure=lambda profile, reason: events.append((profile, reason)),
        )
        with pytest.raises(ProfileNotSupportedError):
            await resolver.resolve(_ref("vault://x/role", "vault_dynamic"))
        assert events == [("vault_dynamic", "profile_not_supported")]

    @pytest.mark.asyncio
    async def test_revoke_all_clears_cache(self) -> None:
        broker = InMemoryAuthBroker()
        resolver = _make_resolver(broker)
        await resolver.resolve(_ref("vault://aws/role", "aws_iam_sts"))
        await resolver.revoke_all()
        assert resolver._cache == {}  # noqa: SLF001 - test-only inspection


# ---------------------------------------------------------------------------
# VaultAuthBroker (via client_factory injection)
# ---------------------------------------------------------------------------


class _FakeKVv2:
    def __init__(self, payloads: dict[str, dict[str, object]]) -> None:
        self._payloads = payloads

    def read_secret_version(self, *, path: str, mount_point: str) -> dict[str, object]:
        return self._payloads[f"{mount_point}/{path}"]


class _FakeSecrets:
    def __init__(self, kv_payloads: dict[str, dict[str, object]]) -> None:
        class _KV:
            v2 = _FakeKVv2(kv_payloads)
        self.kv = _KV()


class _FakeClient:
    def __init__(self, kv_payloads: dict[str, dict[str, object]]) -> None:
        self.secrets = _FakeSecrets(kv_payloads)


class TestVaultBrokerAPIKey:
    @pytest.mark.asyncio
    async def test_api_key_read_returns_field_string(self) -> None:
        payloads = {
            "kv/tenants/acme/salesforce": {"data": {"data": {"token": "s3cret"}}}
        }
        broker = VaultAuthBroker(
            url="http://vault",
            token_provider=StaticTokenProvider("root"),
            client_factory=lambda _u, _t: _FakeClient(payloads),
        )
        cred = await broker.mint(
            _mint_request(
                _ref("vault://kv/data/tenants/acme/salesforce#token", "api_key")
            )
        )
        assert cred.kind == "api_key"
        assert cred.value == "s3cret"
        assert cred.lease_id is None
        assert cred.renewable is False

    @pytest.mark.asyncio
    async def test_missing_field_raises_credential_mint_error(self) -> None:
        from cf_auth import CredentialMintError

        payloads = {
            "kv/tenants/acme/salesforce": {"data": {"data": {"other": "x"}}}
        }
        broker = VaultAuthBroker(
            url="http://vault",
            token_provider=StaticTokenProvider("root"),
            client_factory=lambda _u, _t: _FakeClient(payloads),
        )
        with pytest.raises(CredentialMintError):
            await broker.mint(
                _mint_request(
                    _ref("vault://kv/data/tenants/acme/salesforce#token", "api_key")
                )
            )


class TestVaultBrokerOAuth2:
    @pytest.mark.asyncio
    async def test_oauth2_client_credentials_flow(self) -> None:
        # KV holds client_id / client_secret / token_url; the httpx
        # factory returns a canned response.
        payloads = {
            "kv/tenants/acme/oauth": {
                "data": {
                    "data": {
                        "client_id": "cid",
                        "client_secret": "csec",
                        "token_url": "https://idp/token",
                        "scope": "read",
                    }
                }
            }
        }

        class _FakeResp:
            status_code = 200

            def json(self) -> dict[str, object]:
                return {"access_token": "abc.def.ghi", "expires_in": 300}

        class _FakeHTTP:
            def __init__(self) -> None:
                self.calls: list[dict[str, str]] = []

            async def post(self, url: str, data: dict[str, str]) -> _FakeResp:
                self.calls.append({"url": url, **data})
                return _FakeResp()

            async def aclose(self) -> None:
                return None

        http = _FakeHTTP()
        broker = VaultAuthBroker(
            url="http://vault",
            token_provider=StaticTokenProvider("root"),
            client_factory=lambda _u, _t: _FakeClient(payloads),
            http_factory=lambda: http,
        )
        cred = await broker.mint(
            _mint_request(
                _ref(
                    "vault://kv/data/tenants/acme/oauth",
                    "oauth2_client_credentials",
                )
            )
        )
        assert cred.kind == "bearer_token"
        assert cred.value == "abc.def.ghi"
        assert cred.expires_at is not None
        assert http.calls[0]["url"] == "https://idp/token"
        assert http.calls[0]["scope"] == "read"


# ---------------------------------------------------------------------------
# URI parsers
# ---------------------------------------------------------------------------


class TestURIParsers:
    def test_kv_uri_round_trip(self) -> None:
        mount, path, field = parse_kv_uri(
            "vault://kv/data/tenants/acme/salesforce#token"
        )
        assert (mount, path, field) == ("kv", "tenants/acme/salesforce", "token")

    def test_engine_uri_round_trip(self) -> None:
        mount, role = parse_engine_uri("vault://aws/prod-role")
        assert (mount, role) == ("aws", "prod-role")

    def test_engine_uri_rejects_kv_prefix(self) -> None:
        from cf_auth import VaultURIError

        with pytest.raises(VaultURIError):
            parse_engine_uri("vault://aws/data/prod-role")
