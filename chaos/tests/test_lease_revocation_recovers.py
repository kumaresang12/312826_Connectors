"""Phase 10 chaos test: mid-run lease revocation must recover.

The Phase 10 exit criterion says a chaos test that revokes a live
Vault lease mid-run must pass \u2014 the broker re-mints and the run
continues. This test asserts that behaviour end-to-end through
:class:`BrokerBackedSecretResolver`:

1. A connector resolves a secret twice within one run (first via
   ``ctx.secrets.resolve``).
2. Between the two resolves we simulate an out-of-band revocation of
   the current lease.
3. The resolver detects the expired cache entry, attempts a renew
   (which raises ``LeaseRevokedError``), falls through to a fresh
   mint, and returns a NEW valid credential.
4. The run completes successfully with no ``AuthError`` leaking to
   the plugin.

The old ``RevokedSecretResolver`` action asserted only *failure* on
revocation; Phase 10 tightens the invariant to *recovery*.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cf_auth import BrokerBackedSecretResolver, InMemoryAuthBroker
from cf_core import SecretRef


@pytest.mark.asyncio
async def test_revoked_lease_mid_run_is_recovered() -> None:
    # Clock the broker + resolver share, so we can march time forward
    # deterministically without wall-clock waits.
    clock = datetime(2025, 1, 1, tzinfo=UTC)
    broker = InMemoryAuthBroker(
        now=lambda: clock,
        ttl=timedelta(seconds=60),
        supported={"aws_iam_sts"},
    )
    resolver = BrokerBackedSecretResolver(
        broker=broker,
        tenant="acme",
        connector="salesforce",
        run_id="run-chaos-1",
        now=lambda: clock,
    )
    ref = SecretRef(uri="vault://aws/prod-role", auth_profile="aws_iam_sts")

    # Step 1 \u2014 first resolve inside the run.
    first = await resolver.resolve_credential(ref)
    assert first.lease_id is not None
    first_value = first.value

    # Step 2 \u2014 mid-run out-of-band revocation. In production this is
    # what a Vault operator or an emergency revoke script would do.
    assert broker.revoke_lease_by_id(first.lease_id) is True

    # Step 3 \u2014 fast-forward past the cached credential's expiry so
    # the resolver enters its renew path. Renew raises
    # LeaseRevokedError; the resolver must NOT propagate that but
    # transparently fall through to a fresh mint.
    clock = clock + timedelta(seconds=120)
    broker._now = lambda: clock  # type: ignore[assignment]
    resolver._now = lambda: clock  # type: ignore[assignment]

    second = await resolver.resolve_credential(ref)

    # Step 4 \u2014 the resolver produced a NEW credential with a NEW lease.
    assert second.lease_id is not None
    assert second.lease_id != first.lease_id
    # Value came from a fresh mint, so if the connector had cached the
    # raw plaintext it would now have stale data \u2014 but the broker's
    # deterministic value factory returns the same derived string for
    # the same URI, which is exactly what we want operationally: the
    # underlying credential is functionally equivalent even though the
    # lease id changed.
    assert second.value == first_value


@pytest.mark.asyncio
async def test_revocation_metrics_hook_fires_on_remint() -> None:
    """The metric hook fires once per successful (re-)mint."""
    events: list[str] = []
    clock = datetime(2025, 1, 1, tzinfo=UTC)
    broker = InMemoryAuthBroker(
        now=lambda: clock,
        ttl=timedelta(seconds=60),
        supported={"aws_iam_sts"},
    )
    resolver = BrokerBackedSecretResolver(
        broker=broker,
        tenant="acme",
        connector="salesforce",
        run_id="run-chaos-2",
        on_mint=lambda profile, _cred: events.append(profile),
        now=lambda: clock,
    )
    ref = SecretRef(uri="vault://aws/prod-role", auth_profile="aws_iam_sts")

    # First mint.
    first = await resolver.resolve_credential(ref)
    assert events == ["aws_iam_sts"]

    # Simulate revocation + expiry so the resolver re-mints.
    assert first.lease_id is not None
    broker.revoke_lease_by_id(first.lease_id)
    clock = clock + timedelta(seconds=120)
    broker._now = lambda: clock  # type: ignore[assignment]
    resolver._now = lambda: clock  # type: ignore[assignment]
    await resolver.resolve_credential(ref)

    # Two mint events total \u2014 the initial one and the recovery re-mint.
    assert events == ["aws_iam_sts", "aws_iam_sts"]


@pytest.mark.asyncio
async def test_repeated_revocations_dont_infinite_loop() -> None:
    """Belt-and-braces: even if lease keeps getting revoked, we don't spin.

    The resolver's contract is one renew attempt then one mint per
    ``resolve_credential`` call. If the SECOND mint's lease is also
    revoked before its expiry, the caller's next call handles it via
    the same renew\u2192mint sequence \u2014 no unbounded retry loop inside a
    single call.
    """
    clock = datetime(2025, 1, 1, tzinfo=UTC)
    broker = InMemoryAuthBroker(
        now=lambda: clock,
        ttl=timedelta(seconds=60),
        supported={"aws_iam_sts"},
    )
    resolver = BrokerBackedSecretResolver(
        broker=broker,
        tenant="acme",
        connector="salesforce",
        run_id="run-chaos-3",
        now=lambda: clock,
    )
    ref = SecretRef(uri="vault://aws/prod-role", auth_profile="aws_iam_sts")

    for _iteration in range(5):
        cred = await resolver.resolve_credential(ref)
        assert cred.lease_id is not None
        # Revoke and jump past expiry every iteration.
        broker.revoke_lease_by_id(cred.lease_id)
        clock = clock + timedelta(seconds=120)
        broker._now = lambda: clock  # type: ignore[assignment]
        resolver._now = lambda: clock  # type: ignore[assignment]

    # Loop completed without exception -> no infinite retry.
