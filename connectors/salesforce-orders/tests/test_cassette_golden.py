"""Cassette-driven golden test for ``salesforce-orders``.

This is the Phase 6 golden-fixture seam in action: the ``CassettePlayer``
imported from ``cf_sdk`` is a drop-in for the connector's ``HTTPClient``
Protocol, so the connector's own pagination logic walks a pre-recorded
Salesforce interaction with zero network. If the connector's URL shape
ever drifts (a real refactor risk on declarative REST) the cassette
diff will fail this test, forcing a conscious re-record.

The cassette itself lives under ``tests/cassettes/`` and is intended
to be reviewed as data, not code.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cf_core import SecretRef
from cf_sdk import (
    CassettePlayer,
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    RunContext,
)

from cf_connector_salesforce_orders import SalesforceOrdersConnector

CASSETTE_DIR = Path(__file__).parent / "cassettes"


def _make_config():
    from cf_core import ConnectionConfig  # local import to keep top clean

    return ConnectionConfig(
        connector="salesforce-orders",
        connector_version="0.1.0",
        tenant="acme",
        values={
            "base_url": "https://acme.my.salesforce.com",
            "api_version": "v60.0",
        },
        secret_refs={
            "token": SecretRef(uri="vault://kv/data/tenants/acme/salesforce#token"),
        },
    )


def _make_context() -> RunContext:
    resolver = InMemorySecretResolver()
    resolver.register(
        "vault://kv/data/tenants/acme/salesforce#token", "tok-xyz"
    )
    return RunContext(
        run_id="run-1",
        tenant="acme",
        trace_id="trace-1",
        idempotency_key="idem-1",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=1,
        secrets=resolver,
        checkpoint=InMemoryCheckpointHandle(),
    )


@pytest.mark.asyncio
async def test_list_orders_replays_two_page_cassette() -> None:
    cassette = CASSETTE_DIR / "list_orders_two_pages.json"
    player = CassettePlayer.from_path(cassette)
    connector = SalesforceOrdersConnector(http=player)

    cfg = _make_config()
    plan = await connector.plan(
        cfg,
        "list_orders",
        {"since": "2025-01-01T00:00:00Z", "limit": 200},
    )

    records = [
        rec
        async for rec in connector.execute(_make_context(), cfg, plan)
    ]

    # Three records across two pages.
    assert [r["Id"] for r in records] == ["001A", "001B", "001C"]
    # Cassette fully drained.
    player.assert_fully_consumed()
