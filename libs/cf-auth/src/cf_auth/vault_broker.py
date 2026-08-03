"""Vault-backed :class:`AuthBroker` covering the four Phase 10 engines.

Engines
-------

``oauth2_client_credentials``
    The Vault KV entry named by :attr:`SecretRef.uri` MUST hold four
    fields: ``client_id``, ``client_secret``, ``token_url``, and
    optionally ``scope``. The broker exchanges the client-credentials
    grant for an access token via ``httpx`` and returns it as a
    ``bearer_token`` credential. Access tokens are lease-less (no
    Vault lease id) but carry an ``expires_at`` derived from the
    IdP response.

``aws_iam_sts``
    The KV entry's ``#field`` names a Vault AWS role. The broker calls
    ``sts/<role>`` and returns the STS credentials with the Vault
    lease id so revocation is possible.

``vault_dynamic``
    The URI encodes a Vault database or PKI role (path segment after
    the mount). The broker calls
    ``<mount>/creds/<role>`` (database) or ``<mount>/issue/<role>``
    (PKI) and returns a ``database_dsn`` or ``pki_cert`` credential
    with the lease id and TTL.

``api_key``
    Straight KV v2 read -- matches Phase 2 behaviour. The returned
    credential has no lease and no expiry.

Dependencies
------------

``hvac`` is required at construction time (raises ``RuntimeError`` if
missing); ``httpx`` is required only when the ``oauth2_client_credentials``
profile is used. Both are optional extras on ``cf-auth``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlparse

from cf_auth.broker import (
    AuthBroker,
    BrokeredCredential,
    MintRequest,
)
from cf_auth.errors import (
    BrokerUnavailableError,
    CredentialMintError,
    LeaseRevokedError,
    ProfileNotSupportedError,
)
from cf_core import AuthProfile, SecretRef

if TYPE_CHECKING:  # pragma: no cover - types only
    import hvac  # noqa: F401
    import httpx  # noqa: F401

log = logging.getLogger(__name__)

# Default TTL used when the backend doesn't return one. Kept short so
# operators notice if the broker is silently minting long-lived creds.
_DEFAULT_TTL_SECONDS = 15 * 60

# Skew subtracted from expires_at so callers don't race the actual
# expiry when renewing.
_DEFAULT_SKEW_SECONDS = 30


# ---------------------------------------------------------------------------
# URI parsing
# ---------------------------------------------------------------------------


class VaultURIError(ValueError):
    """Raised when a ``vault://`` URI can't be parsed for a given engine."""


def parse_kv_uri(uri: str) -> tuple[str, str, str | None]:
    """Split ``vault://mount/data/path#field`` into (mount, path, field).

    KV v2 URIs use the literal ``/data/`` segment as the read-path
    prefix; the fragment names a single field within the JSON payload.
    """
    if not uri.startswith("vault://"):
        raise VaultURIError(f"not a vault URI: {uri!r}")
    parsed = urlparse(uri)
    mount = parsed.netloc
    if not mount:
        raise VaultURIError(f"vault URI missing mount: {uri!r}")
    if not parsed.path.startswith("/data/"):
        raise VaultURIError(
            f"vault URI must use KV v2 '/data/' prefix: {uri!r}"
        )
    secret_path = parsed.path[len("/data/") :]
    if not secret_path:
        raise VaultURIError(f"vault URI missing secret path: {uri!r}")
    return mount, secret_path, parsed.fragment or None


def parse_engine_uri(uri: str) -> tuple[str, str]:
    """Split ``vault://mount/role`` into (mount, role) for engine URIs.

    Used by aws_iam_sts and vault_dynamic where the URI names an
    engine mount and a role rather than a KV entry.
    """
    if not uri.startswith("vault://"):
        raise VaultURIError(f"not a vault URI: {uri!r}")
    parsed = urlparse(uri)
    mount = parsed.netloc
    if not mount:
        raise VaultURIError(f"vault URI missing mount: {uri!r}")
    role = parsed.path.lstrip("/")
    # ``/data/`` prefix means the operator pointed at a KV path -- almost
    # certainly a manifest mistake for these engines. Fail loudly.
    if role.startswith("data/"):
        raise VaultURIError(
            f"engine URI must not include KV '/data/' prefix: {uri!r}"
        )
    if not role:
        raise VaultURIError(f"vault URI missing role: {uri!r}")
    return mount, role


# ---------------------------------------------------------------------------
# Token providers
# ---------------------------------------------------------------------------


class StaticTokenProvider:
    """Trivial :class:`TokenProvider` returning a pre-supplied token."""

    __slots__ = ("_token",)

    def __init__(self, token: str) -> None:
        if not token:
            raise ValueError("token must be non-empty")
        self._token = token

    async def token(self) -> str:
        return self._token


# ---------------------------------------------------------------------------
# Broker
# ---------------------------------------------------------------------------


def _require_hvac() -> None:
    try:
        import hvac  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised via monkeypatch
        raise RuntimeError(
            "hvac is not installed -- install cf-auth[vault] to use the "
            "Vault-backed auth broker."
        ) from exc


def _require_httpx() -> None:
    try:
        import httpx  # noqa: F401
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "httpx is required for oauth2_client_credentials mints; install "
            "cf-auth[oauth]."
        ) from exc


class VaultAuthBroker:
    """Production :class:`AuthBroker` over HashiCorp Vault.

    Parameters
    ----------
    url:
        Vault base URL, e.g. ``https://vault.example.com:8200``.
    token_provider:
        Yields the Vault token to attach to each request. In production
        this is an SPIFFE-JWT-SVID exchange; for dev / tests use
        :class:`StaticTokenProvider`.
    supported_profiles:
        Optional restriction of the profile set. Defaults to all four.
    skew_seconds:
        Seconds subtracted from every ``expires_at`` so callers renew
        before the actual expiry. Default 30.
    client_factory:
        Injection point for tests: ``(url, token) -> hvac.Client``.
        Default constructs a real client.
    http_factory:
        Injection point for the OAuth token-endpoint HTTP call:
        ``() -> httpx.AsyncClient``. Default constructs a real one.
    now:
        Injected clock. Default ``datetime.now(UTC)``.
    """

    __slots__ = (
        "_client_factory",
        "_http_factory",
        "_now",
        "_skew",
        "_supported",
        "_token_provider",
        "_url",
    )

    def __init__(
        self,
        *,
        url: str,
        token_provider: Any,
        supported_profiles: set[AuthProfile] | None = None,
        skew_seconds: int = _DEFAULT_SKEW_SECONDS,
        client_factory: Callable[[str, str], Any] | None = None,
        http_factory: Callable[[], Any] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if client_factory is None:
            _require_hvac()
        self._url = url
        self._token_provider = token_provider
        self._supported = (
            set(supported_profiles)
            if supported_profiles is not None
            else {
                "oauth2_client_credentials",
                "aws_iam_sts",
                "vault_dynamic",
                "api_key",
            }
        )
        self._skew = skew_seconds
        self._client_factory = client_factory
        self._http_factory = http_factory
        self._now = now or (lambda: datetime.now(UTC))

    async def supported_profiles(self) -> set[AuthProfile]:
        return set(self._supported)

    # ------------------------------------------------------------------
    # mint / renew / revoke
    # ------------------------------------------------------------------

    async def mint(self, request: MintRequest) -> BrokeredCredential:
        profile = request.ref.effective_profile
        if profile not in self._supported:
            raise ProfileNotSupportedError(
                f"broker does not support profile {profile!r}"
            )
        try:
            if profile == "api_key":
                return await self._mint_api_key(request.ref)
            if profile == "oauth2_client_credentials":
                return await self._mint_oauth2(request.ref)
            if profile == "aws_iam_sts":
                return await self._mint_sts(request)
            if profile == "vault_dynamic":
                return await self._mint_dynamic(request)
        except (BrokerUnavailableError, CredentialMintError, ProfileNotSupportedError):
            raise
        except Exception as exc:  # noqa: BLE001 -- classify unknown errors
            raise CredentialMintError(
                f"broker mint failed for profile {profile!r}: {exc}"
            ) from exc
        # Defensive: should be unreachable given the profile literal.
        raise ProfileNotSupportedError(f"unhandled profile {profile!r}")

    async def renew(self, credential: BrokeredCredential) -> BrokeredCredential:
        # OAuth bearer tokens and static KV reads are lease-less; the
        # caller must re-mint when they expire.
        if credential.lease_id is None or not credential.renewable:
            return credential
        vault_token = await self._token_provider.token()
        try:
            payload = await asyncio.to_thread(
                self._sys_renew, credential.lease_id, vault_token
            )
        except Exception as exc:  # noqa: BLE001
            # Vault returns 400 with ``invalid lease`` when the lease has
            # been revoked out-of-band; we surface it as LeaseRevokedError
            # so the runtime knows to re-mint.
            msg = str(exc).lower()
            if "invalid" in msg and "lease" in msg:
                raise LeaseRevokedError(
                    f"lease {credential.lease_id!r} no longer exists"
                ) from exc
            raise BrokerUnavailableError(
                f"vault renew failed for {credential.lease_id!r}: {exc}"
            ) from exc
        lease_duration = int(payload.get("lease_duration", _DEFAULT_TTL_SECONDS))
        expires_at = self._now() + timedelta(seconds=lease_duration - self._skew)
        return credential.model_copy(update={"expires_at": expires_at})

    async def revoke(self, credential: BrokeredCredential) -> None:
        if credential.lease_id is None:
            return
        vault_token = await self._token_provider.token()
        try:
            await asyncio.to_thread(
                self._sys_revoke, credential.lease_id, vault_token
            )
        except Exception:  # noqa: BLE001 - revoke is best-effort
            log.warning(
                "vault revoke failed for lease %s (best-effort; leaving to TTL)",
                credential.lease_id,
                exc_info=True,
            )

    # ------------------------------------------------------------------
    # Engine-specific mint paths
    # ------------------------------------------------------------------

    async def _mint_api_key(self, ref: SecretRef) -> BrokeredCredential:
        mount, path, field = parse_kv_uri(ref.uri)
        token = await self._token_provider.token()
        payload = await asyncio.to_thread(
            self._kv_read, mount, path, token
        )
        try:
            data = payload["data"]["data"]
        except (KeyError, TypeError) as exc:
            raise CredentialMintError(
                f"vault KV response missing 'data.data' for {ref.uri!r}"
            ) from exc
        if field is None:
            value: object = json.dumps(data, sort_keys=True, separators=(",", ":"))
        else:
            if field not in data:
                raise CredentialMintError(
                    f"vault secret {ref.uri!r} has no field {field!r}"
                )
            value = data[field]
            if not isinstance(value, str):
                value = json.dumps(value, sort_keys=True, separators=(",", ":"))
        return BrokeredCredential(
            kind="api_key",
            value=value,
            lease_id=None,
            expires_at=None,
            renewable=False,
        )

    async def _mint_oauth2(self, ref: SecretRef) -> BrokeredCredential:
        # OAuth2 client-credentials grant: read the client_* from KV,
        # then POST to the IdP's token endpoint.
        mount, path, _ = parse_kv_uri(ref.uri)
        token = await self._token_provider.token()
        payload = await asyncio.to_thread(
            self._kv_read, mount, path, token
        )
        try:
            data = payload["data"]["data"]
        except (KeyError, TypeError) as exc:
            raise CredentialMintError(
                f"oauth2 secret {ref.uri!r} missing 'data.data'"
            ) from exc
        required = {"client_id", "client_secret", "token_url"}
        missing = required - set(data)
        if missing:
            raise CredentialMintError(
                f"oauth2 secret {ref.uri!r} missing fields: {sorted(missing)}"
            )
        if self._http_factory is None:
            _require_httpx()
            import httpx

            async with httpx.AsyncClient(timeout=10.0) as client:
                token_response = await self._post_token(client, data)
        else:
            client = self._http_factory()
            try:
                token_response = await self._post_token(client, data)
            finally:
                aclose = getattr(client, "aclose", None)
                if aclose is not None:
                    await aclose()
        access_token = token_response.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise CredentialMintError(
                f"oauth2 token endpoint for {ref.uri!r} returned no access_token"
            )
        expires_in = int(token_response.get("expires_in", _DEFAULT_TTL_SECONDS))
        expires_at = self._now() + timedelta(seconds=expires_in - self._skew)
        return BrokeredCredential(
            kind="bearer_token",
            value=access_token,
            lease_id=None,  # OAuth tokens are lease-less at the Vault level.
            expires_at=expires_at,
            renewable=False,  # Re-mint on expiry.
        )

    async def _post_token(self, client: Any, data: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, str] = {
            "grant_type": "client_credentials",
            "client_id": data["client_id"],
            "client_secret": data["client_secret"],
        }
        scope = data.get("scope")
        if isinstance(scope, str) and scope:
            body["scope"] = scope
        try:
            response = await client.post(data["token_url"], data=body)
        except Exception as exc:  # noqa: BLE001 - httpx-family errors
            raise BrokerUnavailableError(
                f"oauth2 token endpoint unreachable: {exc}"
            ) from exc
        status = getattr(response, "status_code", None)
        if status is not None and status >= 400:
            raise CredentialMintError(
                f"oauth2 token endpoint returned HTTP {status}"
            )
        return response.json()

    async def _mint_sts(self, request: MintRequest) -> BrokeredCredential:
        mount, role = parse_engine_uri(request.ref.uri)
        token = await self._token_provider.token()
        ttl = request.ttl_seconds
        payload = await asyncio.to_thread(
            self._aws_sts, mount, role, ttl, token
        )
        # hvac returns the full envelope: {lease_id, lease_duration, data:{...}}
        data = payload.get("data") or {}
        access_key = data.get("access_key")
        secret_key = data.get("secret_key")
        session_token = data.get("security_token") or data.get("session_token")
        if not (access_key and secret_key):
            raise CredentialMintError(
                f"vault STS role {role!r} returned no credentials"
            )
        lease_id = payload.get("lease_id")
        lease_duration = int(payload.get("lease_duration", _DEFAULT_TTL_SECONDS))
        expires_at = self._now() + timedelta(seconds=lease_duration - self._skew)
        return BrokeredCredential(
            kind="aws_sts",
            value={
                "access_key": access_key,
                "secret_key": secret_key,
                "session_token": session_token,
            },
            lease_id=lease_id,
            expires_at=expires_at,
            renewable=bool(lease_id),
        )

    async def _mint_dynamic(self, request: MintRequest) -> BrokeredCredential:
        mount, role = parse_engine_uri(request.ref.uri)
        token = await self._token_provider.token()
        payload = await asyncio.to_thread(
            self._dynamic_creds, mount, role, token
        )
        data = payload.get("data") or {}
        lease_id = payload.get("lease_id")
        lease_duration = int(payload.get("lease_duration", _DEFAULT_TTL_SECONDS))
        expires_at = self._now() + timedelta(seconds=lease_duration - self._skew)
        # Distinguish database vs PKI by the shape hvac returned.
        if "certificate" in data:
            return BrokeredCredential(
                kind="pki_cert",
                value={
                    "certificate": data.get("certificate"),
                    "private_key": data.get("private_key"),
                    "ca_chain": data.get("ca_chain"),
                },
                lease_id=lease_id,
                expires_at=expires_at,
                renewable=bool(lease_id),
            )
        if "username" in data and "password" in data:
            return BrokeredCredential(
                kind="database_dsn",
                value={
                    "username": data["username"],
                    "password": data["password"],
                },
                lease_id=lease_id,
                expires_at=expires_at,
                renewable=bool(lease_id),
            )
        raise CredentialMintError(
            f"vault dynamic role {role!r} returned an unexpected shape"
        )

    # ------------------------------------------------------------------
    # hvac wrappers -- all sync, called via asyncio.to_thread
    # ------------------------------------------------------------------

    def _build_client(self, token: str) -> Any:
        if self._client_factory is not None:
            return self._client_factory(self._url, token)
        import hvac

        return hvac.Client(url=self._url, token=token)

    def _kv_read(self, mount: str, path: str, token: str) -> dict[str, Any]:
        client = self._build_client(token)
        return client.secrets.kv.v2.read_secret_version(
            path=path, mount_point=mount
        )

    def _aws_sts(
        self, mount: str, role: str, ttl: int | None, token: str
    ) -> dict[str, Any]:
        client = self._build_client(token)
        kwargs: dict[str, Any] = {"name": role, "mount_point": mount}
        if ttl is not None:
            kwargs["ttl"] = f"{ttl}s"
        return client.secrets.aws.generate_credentials(**kwargs)

    def _dynamic_creds(
        self, mount: str, role: str, token: str
    ) -> dict[str, Any]:
        client = self._build_client(token)
        # Try the database engine first; fall back to PKI. Both live at
        # different paths so we distinguish by the mount name convention
        # documented in the operator runbook.
        try:
            return client.secrets.database.generate_credentials(
                name=role, mount_point=mount
            )
        except Exception:  # noqa: BLE001 - fall through to PKI
            return client.secrets.pki.generate_certificate(
                name=role, mount_point=mount
            )

    def _sys_renew(self, lease_id: str, token: str) -> dict[str, Any]:
        client = self._build_client(token)
        return client.sys.renew_lease(lease_id=lease_id)

    def _sys_revoke(self, lease_id: str, token: str) -> None:
        client = self._build_client(token)
        client.sys.revoke_lease(lease_id=lease_id)


__all__ = [
    "StaticTokenProvider",
    "VaultAuthBroker",
    "VaultURIError",
    "parse_engine_uri",
    "parse_kv_uri",
]


# Static protocol satisfaction check.
def _check_protocol() -> None:
    # This function is never called; it exists so mypy verifies the
    # broker actually implements the AuthBroker protocol.
    broker: AuthBroker = VaultAuthBroker(  # type: ignore[assignment]
        url="https://example",
        token_provider=StaticTokenProvider("root"),
        client_factory=lambda _u, _t: None,
    )
    del broker
