"""Adapter that presents an :class:`AuthBroker` as a ``SecretResolver``.

The Phase 2 connector contract is ``ctx.secrets.resolve(ref) -> str``.
Phase 10 keeps that contract identical -- the runtime just swaps the
implementation from ``VaultSecretResolver`` (direct KV) to
``BrokerBackedSecretResolver`` (broker mint + coerce to string).

Design notes
------------

- **String coercion at the boundary.** ``resolve()`` returns a string
  so existing connectors (which pass the value straight to an HTTP
  Authorization header, a DB DSN, etc.) don't need to change. For
  non-string credentials (STS, PKI) the resolver emits a stable JSON
  encoding; connectors that need structured access call
  :meth:`resolve_credential` and read ``.value`` directly.

- **Per-run cache keyed by ref URI.** A resolver instance lives for
  exactly one run (see ``RunContext``). Cache values never touch disk
  and never cross runs.

- **Renew-then-mint retry on revocation.** When a cached credential
  has expired, we first call :meth:`AuthBroker.renew`; if that raises
  :class:`LeaseRevokedError` we fall through to a fresh :meth:`mint`.
  This is the anti-fragile behaviour the Phase 10 chaos test asserts.

- **Metrics.** Every mint / renew / revoke reports to the Prometheus
  counters in ``cf-telemetry`` (see ``instruments.py``). The adapter
  is the single point where the runtime observes lease lifecycle, so
  even connectors that only ever call ``resolve()`` produce accurate
  telemetry.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Callable

from cf_auth.broker import (
    AuthBroker,
    BrokeredCredential,
    MintRequest,
)
from cf_auth.errors import LeaseRevokedError
from cf_core import SecretRef

log = logging.getLogger(__name__)


class BrokerBackedSecretResolver:
    """A ``SecretResolver`` that delegates to an :class:`AuthBroker`.

    Parameters
    ----------
    broker:
        The broker to delegate to. Shared across resolver instances.
    tenant, connector, run_id:
        The three coordinates every mint request needs. Provided by
        the runtime worker from the current ``RunRequest``.
    on_mint:
        Optional callback ``(profile, credential) -> None`` invoked
        after every successful mint. Used by the worker to update the
        lease-lifecycle Prometheus metrics without hard-coupling
        ``cf-auth`` to ``cf-telemetry``.
    on_mint_failure:
        Optional callback ``(profile, reason_code) -> None`` invoked
        when a mint raises. Same rationale as ``on_mint``.
    now:
        Injected clock, primarily for tests.
    """

    __slots__ = (
        "_broker",
        "_cache",
        "_connector",
        "_now",
        "_on_mint",
        "_on_mint_failure",
        "_run_id",
        "_tenant",
    )

    def __init__(
        self,
        *,
        broker: AuthBroker,
        tenant: str,
        connector: str,
        run_id: str,
        on_mint: Callable[[str, BrokeredCredential], None] | None = None,
        on_mint_failure: Callable[[str, str], None] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._broker = broker
        self._tenant = tenant
        self._connector = connector
        self._run_id = run_id
        self._on_mint = on_mint
        self._on_mint_failure = on_mint_failure
        self._now = now or (lambda: datetime.now(UTC))
        # Per-run cache: ref.uri -> BrokeredCredential. When the cached
        # credential expires we renew or re-mint transparently.
        self._cache: dict[str, BrokeredCredential] = {}

    # ------------------------------------------------------------------
    # SecretResolver.resolve
    # ------------------------------------------------------------------

    async def resolve(self, ref: SecretRef) -> str:
        credential = await self.resolve_credential(ref)
        return self._as_string(credential)

    async def resolve_credential(self, ref: SecretRef) -> BrokeredCredential:
        """Return the live :class:`BrokeredCredential` for ``ref``.

        Connectors that need the lease id or structured value (STS,
        PKI, dynamic DB) call this directly; the standard
        ``ctx.secrets.resolve(ref)`` path funnels through here too.
        """
        cached = self._cache.get(ref.uri)
        if cached is not None and self._still_valid(cached):
            return cached
        if cached is not None:
            # Try to renew before minting fresh: cheaper for the backend
            # and preserves the lease id for connectors that captured it.
            try:
                renewed = await self._broker.renew(cached)
                if self._still_valid(renewed):
                    self._cache[ref.uri] = renewed
                    return renewed
            except LeaseRevokedError:
                # Fall through to a fresh mint.
                log.info(
                    "lease revoked for %s; re-minting", ref.uri, extra={"ref": ref.uri}
                )
        credential = await self._mint(ref)
        self._cache[ref.uri] = credential
        return credential

    # ------------------------------------------------------------------
    # Teardown
    # ------------------------------------------------------------------

    async def revoke_all(self) -> None:
        """Revoke every lease this resolver has ever cached.

        Called by the runtime worker at end-of-run so short-TTL creds
        don't linger past their usefulness. Best-effort: revoke
        failures are logged, not raised.
        """
        while self._cache:
            _uri, credential = self._cache.popitem()
            try:
                await self._broker.revoke(credential)
            except Exception:  # noqa: BLE001 - best-effort teardown
                log.warning(
                    "revoke failed during resolver teardown", exc_info=True
                )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _mint(self, ref: SecretRef) -> BrokeredCredential:
        request = MintRequest(
            tenant=self._tenant,
            connector=self._connector,
            run_id=self._run_id,
            ref=ref,
        )
        profile = ref.effective_profile
        try:
            credential = await self._broker.mint(request)
        except Exception as exc:  # noqa: BLE001 - report + re-raise
            reason = getattr(exc, "reason_code", type(exc).__name__)
            if self._on_mint_failure is not None:
                try:
                    self._on_mint_failure(profile, reason)
                except Exception:  # noqa: BLE001 - metrics never break runs
                    log.debug("on_mint_failure hook raised", exc_info=True)
            raise
        if self._on_mint is not None:
            try:
                self._on_mint(profile, credential)
            except Exception:  # noqa: BLE001
                log.debug("on_mint hook raised", exc_info=True)
        return credential

    def _still_valid(self, credential: BrokeredCredential) -> bool:
        if credential.expires_at is None:
            return True
        # ``expires_at`` from the broker already has the skew subtracted,
        # so we compare against the raw current time.
        return credential.expires_at > self._now()

    def _as_string(self, credential: BrokeredCredential) -> str:
        if isinstance(credential.value, str):
            return credential.value
        # Structured payloads (STS, PKI, dynamic DB) are encoded as a
        # deterministic JSON string. Connectors that care about the
        # structure call ``resolve_credential`` instead.
        return json.dumps(
            credential.value, sort_keys=True, separators=(",", ":")
        )


__all__ = ["BrokerBackedSecretResolver"]
