"""Tests for the JetStream layout module.

Purely offline: we verify the shape of the ``StreamSpec`` objects the
provisioner would apply, and that ``provision`` calls ``add_stream`` /
``update_stream`` correctly against a fake JetStream context.
"""

from __future__ import annotations

import pytest
from cf_bus import connector_streams, provision
from cf_bus.layout import StreamSpec


def test_connector_streams_shape() -> None:
    pair = connector_streams("orders")
    assert pair.events.name == "CONN_ORDERS"
    assert pair.events.subjects == ("conn.orders.>",)
    assert pair.events.retention == "interest"
    assert pair.events.duplicate_window_seconds == 120

    assert pair.dlq.name == "CONN_ORDERS_DLQ"
    assert pair.dlq.subjects == ("conn.orders.dlq",)
    assert pair.dlq.retention == "limits"
    assert pair.dlq.max_age_seconds == 14 * 24 * 3600


def test_connector_streams_normalises_dashes() -> None:
    """A dashed connector name maps to an underscore stream but a dashed subject."""
    pair = connector_streams("postgres-cdc")
    assert pair.events.name == "CONN_POSTGRES_CDC"
    assert pair.events.subjects == ("conn.postgres-cdc.>",)
    assert pair.dlq.name == "CONN_POSTGRES_CDC_DLQ"
    assert pair.dlq.subjects == ("conn.postgres-cdc.dlq",)


def test_connector_streams_rejects_empty_name() -> None:
    with pytest.raises(ValueError):
        connector_streams("   ")


def test_stream_spec_to_config_maps_fields() -> None:
    spec = StreamSpec(
        name="CONN_X",
        subjects=("conn.x.>",),
        retention="interest",
        max_age_seconds=0,
        duplicate_window_seconds=120,
        description="hi",
    )
    cfg = spec.to_config()
    assert cfg["name"] == "CONN_X"
    assert cfg["subjects"] == ["conn.x.>"]
    assert cfg["retention"] == "interest"
    assert cfg["max_age"] == 0
    assert cfg["duplicate_window"] == 120


class _FakeJS:
    """Fake JetStream context: records calls, simulates stream_info misses."""

    def __init__(self, existing: set[str] | None = None) -> None:
        self.existing = set(existing or ())
        self.added: list[dict] = []
        self.updated: list[dict] = []

    async def stream_info(self, name: str) -> object:
        if name in self.existing:
            return object()
        raise RuntimeError("not found")

    async def add_stream(self, **cfg: object) -> None:
        self.added.append(cfg)
        assert isinstance(cfg["name"], str)
        self.existing.add(cfg["name"])

    async def update_stream(self, **cfg: object) -> None:
        self.updated.append(cfg)


async def test_provision_creates_missing_streams() -> None:
    js = _FakeJS()
    pair = connector_streams("orders")
    touched = await provision(js, pair.all())
    assert touched == ["CONN_ORDERS", "CONN_ORDERS_DLQ"]
    assert [c["name"] for c in js.added] == ["CONN_ORDERS", "CONN_ORDERS_DLQ"]
    assert js.updated == []


async def test_provision_updates_existing_streams() -> None:
    js = _FakeJS(existing={"CONN_ORDERS"})
    pair = connector_streams("orders")
    touched = await provision(js, pair.all())
    assert touched == ["CONN_ORDERS", "CONN_ORDERS_DLQ"]
    assert [c["name"] for c in js.updated] == ["CONN_ORDERS"]
    assert [c["name"] for c in js.added] == ["CONN_ORDERS_DLQ"]
