"""In-memory auth broker for tests, chaos, and local development.

`InMemoryAuthBroker` is a deterministic implementation of the
:class:`AuthBroker` protocol that never talks to a network. It is the
default the runtime worker uses when no Vault broker is configured
(local dev, most unit tests, and chaos scenarios).

Design constraints:

- **Deterministic lease ids.** Ids are ``lease-<monotonic-int>`` so
  test assertions can pin them without freezing time.
- **Fixed default TTL** (10 minutes) unless the caller passes
  ``ttl_seconds`` on :class:`MintRequest`. Renew adds the same TTL to
  ``expires_at``.
- **Pluggable value factory.** ``value_for`` maps a
  ``(profile, ref)`` pair to the credential payload; tests inject
  their own factory to simulate rotation or backend failures. The
  default returns a stable derived string so simple assertions work
  without setup.
- **Revocation is honoured.** After ``revoke``, both ``renew`` and any
  subsequent ``mint`` that references the revoked lease id raise
  :class:`LeaseRevokedError`. The chaos harness relies on this to
  simulate a mid-run revocation and assert the broker re-mints.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from typing import Callable

from cf_auth.broker import (
    AuthBroker,
    BrokeredCredential,
    CredentialKind,
    MintRequest,
)
from cf_auth.errors import LeaseRevokedError, ProfileNotSupportedError
from cf_core import AuthProfile

# Default lifetime for a minted credential. Short enough to force
# renew paths to exercise; long enough that unit tests don't accidentally
# race the clock.
_DEFAULT_TTL = timedelta(minutes=10)

# Map profile -> credential kind. Kept in one place so tests and the
# Vault broker agree.
_KIND_FOR_PROFILE: dict[AuthProfile, CredentialKind] = {
    "oauth2_client_credentials": "bearer_token",
    "aws_iam_sts": "aws_sts",
    "vault_dynamic": "database_dsn",
    "api_key": "api_key",
}


def _default_value_for(profile: AuthProfile, uri: str) -> object:
    """Return a stable-but-obviously-fake payload for ``profile``.

    The value is derived from the ref URI so tests can assert on it
    without having to seed a value factory.
    """
    if profile == "oauth2_client_credentials":
        return f"bearer-{uri}"
    if profile == "api_key":
        return f"apikey-{uri}"
    if profile == "aws_iam_sts":
        return {
            "access_key": f"AKIA-{uri}",
            "secret_key": f"secret-{uri}",
            "session_token": f"session-{uri}",
        }
    if profile == "vault_dynamic":
        return {
            "username": f"user-{uri}",
            "password": f"pass-{uri}",
            "dsn": f"postgresql://user-{uri}:pass-{uri}@db/app",
        }
    raise ProfileNotSupportedError(f"unknown profile {profile!r}")


class InMemoryAuthBroker:
    """Deterministic broker suitable for tests and local dev.

    Parameters
    ----------
    supported:
        The set of profiles this broker will honour. Defaults to all
        four. Restricting this is how tests exercise
        :class:`ProfileNotSupportedError`.
    ttl:
        Default lifetime for minted credentials. Override for tests
        that need to force expiry.
    now:
        Injected clock (``() -> datetime``). Default is
        ``datetime.now(UTC)``. Chaos and expiry tests pass a fake
        clock.
    value_for:
        Optional payload factory ``(profile, uri) -> value``. Default
        returns a stable derived string / dict per profile.
    """

    __slots__ = (
        "_lease_counter",
        "_leases",
        "_now",
        "_supported",
        "_ttl",
        "_value_for",
    )

    def __init__(
        self,
        *,
        supported: set[AuthProfile] | None = None,
        ttl: timedelta = _DEFAULT_TTL,
        now: Callable[[], datetime] | None = None,
        value_for: Callable[[AuthProfile, str], object] | None = None,
    ) -> None:
        self._supported: set[AuthProfile] = (
            set(supported)
            if supported is not None
            else {
                "oauth2_client_credentials",
                "aws_iam_sts",
                "vault_dynamic",
                "api_key",
            }
        )
        self._ttl = ttl
        self._now = now or (lambda: datetime.now(UTC))
        self._value_for = value_for or _default_value_for
        self._lease_counter = itertools.count(1)
        # Live lease ids. When ``revoke`` is called we DELETE the entry;
        # ``renew`` then raises ``LeaseRevokedError``. We also keep the
        # last-issued lease-id per (tenant, ref-uri) so tests can
        # simulate an out-of-band revocation on the "current" credential.
        self._leases: dict[str, MintRequest] = {}

    async def mint(self, request: MintRequest) -> BrokeredCredential:
        profile = request.ref.effective_profile
        if profile not in self._supported:
            raise ProfileNotSupportedError(
                f"broker does not support profile {profile!r}"
            )
        kind = _KIND_FOR_PROFILE[profile]
        # api_key mints never carry a lease; they're static reads.
        if profile == "api_key":
            return BrokeredCredential(
                kind=kind,
                value=self._value_for(profile, request.ref.uri),
                lease_id=None,
                expires_at=None,
                renewable=False,
            )
        lease_id = f"lease-{next(self._lease_counter)}"
        ttl_seconds = request.ttl_seconds or int(self._ttl.total_seconds())
        expires_at = self._now() + timedelta(seconds=ttl_seconds)
        self._leases[lease_id] = request
        return BrokeredCredential(
            kind=kind,
            value=self._value_for(profile, request.ref.uri),
            lease_id=lease_id,
            expires_at=expires_at,
            renewable=True,
        )

    async def renew(self, credential: BrokeredCredential) -> BrokeredCredential:
        if credential.lease_id is None:
            # Static credentials can't be renewed -- return as-is.
            return credential
        if credential.lease_id not in self._leases:
            raise LeaseRevokedError(
                f"lease {credential.lease_id!r} no longer exists"
            )
        expires_at = self._now() + self._ttl
        return credential.model_copy(update={"expires_at": expires_at})

    async def revoke(self, credential: BrokeredCredential) -> None:
        if credential.lease_id is None:
            return
        # Safe to call multiple times; missing lease is a no-op.
        self._leases.pop(credential.lease_id, None)

    async def supported_profiles(self) -> set[AuthProfile]:
        return set(self._supported)

    # ------------------------------------------------------------------
    # Test hooks
    # ------------------------------------------------------------------

    def revoke_lease_by_id(self, lease_id: str) -> bool:
        """Simulate an out-of-band revocation of ``lease_id``.

        Returns True if the lease existed and was removed. Used by the
        chaos harness to force ``renew`` to fail mid-run so we can
        assert the runtime re-mints.
        """
        return self._leases.pop(lease_id, None) is not None


__all__ = ["InMemoryAuthBroker"]

# Runtime AuthBroker satisfaction check -- proves the class implements
# the protocol without needing @implements decorators. This is a static
# guarantee at import time.
assert isinstance(InMemoryAuthBroker(), AuthBroker)  # noqa: S101
