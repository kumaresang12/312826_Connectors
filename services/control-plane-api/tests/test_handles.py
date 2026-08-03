"""Tests for Connection Handles (B-D1; docs/connectors/connector_discovery.md §2).

Contract:

* ``to_handle`` is deterministic, opaque, ``cxn_``-prefixed, and stable
  across calls for the same instance id.
* Distinct instance ids map to distinct handles.
* ``ConnectorInstanceOut`` surfaces a ``handle`` derived from its ``id``
  (so ``GET /v1/connectors`` carries the handle for the console + the MCP
  dispatcher to resolve against).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from control_plane_api.handles import HANDLE_PREFIX, is_handle, to_handle
from control_plane_api.records import ConnectorInstanceRecord
from control_plane_api.schemas import ConnectorInstanceOut


class TestToHandle:
    def test_prefix_and_opaque(self) -> None:
        h = to_handle(str(uuid.uuid4()))
        assert h.startswith(HANDLE_PREFIX)
        assert is_handle(h)
        # Opaque: nothing after the prefix looks like the raw id.
        assert "-" not in h[len(HANDLE_PREFIX) :]

    def test_deterministic_and_stable(self) -> None:
        instance_id = str(uuid.uuid4())
        assert to_handle(instance_id) == to_handle(instance_id)

    def test_distinct_ids_distinct_handles(self) -> None:
        assert to_handle(str(uuid.uuid4())) != to_handle(str(uuid.uuid4()))

    def test_non_uuid_id_still_encodes(self) -> None:
        h = to_handle("aws-s3-eu")
        assert h.startswith(HANDLE_PREFIX)
        assert is_handle(h)


class TestInstanceOutHandle:
    def test_out_exposes_handle_from_id(self) -> None:
        rec = ConnectorInstanceRecord(
            tenant_id="acme",
            name="aws-s3-eu",
            package_name="aws-s3",
            package_version="1.0.0",
            display_name="AWS S3 (EU)",
            default_capability="list_objects",
            config={"region": "eu-west-1"},
        )
        out = ConnectorInstanceOut.model_validate(rec)
        dumped = out.model_dump()
        assert dumped["handle"] == to_handle(rec.id)
        assert dumped["handle"].startswith(HANDLE_PREFIX)

    def test_handle_is_serialised_in_json(self) -> None:
        rec = ConnectorInstanceRecord(
            tenant_id="acme",
            name="gh-acme",
            package_name="github",
            package_version="2.1.0",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        payload = ConnectorInstanceOut.model_validate(rec).model_dump(mode="json")
        assert payload["handle"] == to_handle(rec.id)
