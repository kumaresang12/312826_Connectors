"""Auth-broker construction for the runtime worker.

Bridge between :class:`WorkerSettings` and the Phase 10 ``cf-auth``
broker plane. Kept as its own module so the worker's core files
(``worker.py``, ``executor.py``) never import Vault directly.

The default path (``vault_broker_url == \"\"``) returns an
``InMemoryAuthBroker`` \u2014 identical behaviour to Phase 2 local dev,
just funnelled through the broker protocol so telemetry hooks fire
uniformly.

Metric hooks
------------

`resolver_hooks_from_settings` wires the two hook callbacks the
resolver uses to update ``cf_vault_lease_*`` metrics without hard-
coupling ``cf-auth`` to ``cf-telemetry``:

- ``on_mint``: increments the lease-count gauge and observes the
  freshly-minted TTL histogram.
- ``on_mint_failure``: increments the mint-failure counter with the
  broker's ``reason_code``.
"""

from __future__ import annotations

from datetime import datetime

from cf_auth import (
    AuthBroker,
    BrokerBackedSecretResolver,
    BrokeredCredential,
    InMemoryAuthBroker,
    StaticTokenProvider,
    VaultAuthBroker,
)
from cf_telemetry import (
    VAULT_LEASE_COUNT,
    VAULT_LEASE_TTL,
    VAULT_MINT_FAILURES,
)

from runtime_worker.settings import WorkerSettings

_SERVICE = "runtime-worker"


def build_broker(settings: WorkerSettings) -> AuthBroker:
    """Construct an :class:`AuthBroker` from :class:`WorkerSettings`.

    - Empty ``vault_broker_url`` \u21d2 :class:`InMemoryAuthBroker`
      (default; suitable for local dev, unit tests, chaos).
    - Populated ``vault_broker_url`` \u21d2 :class:`VaultAuthBroker` with
      a :class:`StaticTokenProvider`. Production deployments swap the
      provider for a SPIFFE-JWT-SVID exchange at wire-up time; the
      swap is one line in the deployment config and does not require
      rebuilding the worker image.
    """
    if not settings.vault_broker_url:
        return InMemoryAuthBroker()
    if not settings.vault_broker_token:
        raise RuntimeError(
            "vault_broker_url is set but vault_broker_token is empty; "
            "supply a token (or an SPIFFE-backed TokenProvider) before "
            "starting the worker."
        )
    return VaultAuthBroker(
        url=settings.vault_broker_url,
        token_provider=StaticTokenProvider(settings.vault_broker_token),
        skew_seconds=settings.vault_broker_skew_seconds,
    )


def _on_mint(profile: str, credential: BrokeredCredential) -> None:
    """Update lease-count gauge + TTL histogram after a successful mint."""
    # Static credentials (api_key, oauth2 access tokens without a Vault
    # lease) still get their expires_at reported when present; skipping
    # them entirely would hide OAuth token TTLs.
    VAULT_LEASE_COUNT.labels(_SERVICE, profile).inc()
    if credential.expires_at is not None:
        ttl = (credential.expires_at - datetime.now(credential.expires_at.tzinfo)).total_seconds()
        if ttl > 0:
            VAULT_LEASE_TTL.labels(_SERVICE, profile).observe(ttl)


def _on_mint_failure(profile: str, reason: str) -> None:
    VAULT_MINT_FAILURES.labels(_SERVICE, profile, reason).inc()


def build_resolver(
    *,
    broker: AuthBroker,
    tenant: str,
    connector: str,
    run_id: str,
) -> BrokerBackedSecretResolver:
    """Build a per-run :class:`BrokerBackedSecretResolver`.

    Wires the metric hooks so every worker process reports lease
    lifecycle to Prometheus without connectors needing to know.
    """
    return BrokerBackedSecretResolver(
        broker=broker,
        tenant=tenant,
        connector=connector,
        run_id=run_id,
        on_mint=_on_mint,
        on_mint_failure=_on_mint_failure,
    )


__all__ = ["build_broker", "build_resolver"]
