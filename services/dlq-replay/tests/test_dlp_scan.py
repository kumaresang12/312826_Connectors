"""Phase 12 tests: DLP scanning of DLQ entries at ingest time."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from cf_dlp import (
    PROFILE_PERMISSIVE,
    PROFILE_STRICT,
    Action,
    RegexScanner,
)
from dlq_replay import InMemoryDLQStore
from dlq_replay.store import ingest_envelope, scan_dlq_records
from runtime_worker import RunRequest, RunResult


def _make_request(**overrides: object) -> RunRequest:
    base: dict[str, object] = {
        "run_id": "run-1",
        "tenant": "acme",
        "connector": "salesforce-orders",
        "connector_version": "0.1.0",
        "capability": "list_orders",
        "idempotency_key": "idem-1",
        "trace_id": "trace-1",
        "deadline": datetime.now(UTC) + timedelta(minutes=5),
    }
    base.update(overrides)
    return RunRequest(**base)  # type: ignore[arg-type]


def _make_result(request: RunRequest, *, status: str = "terminal_error") -> RunResult:
    return RunResult(
        run_id=request.run_id,
        tenant=request.tenant,
        connector=request.connector,
        capability=request.capability,
        status=status,
        records=[],
        error_type="TerminalError",
        error_message="poison record",
        attempts=1,
    )


def _envelope(request: RunRequest, result: RunResult) -> bytes:
    return json.dumps(
        {
            "request": request.model_dump(mode="json"),
            "result": result.model_dump(mode="json"),
        }
    ).encode("utf-8")


def test_scan_dlq_records_allow_on_clean_result() -> None:
    req = _make_request()
    res = _make_result(req)
    safe, action, dcs = scan_dlq_records(
        res, scanner=RegexScanner(), profile=PROFILE_STRICT
    )
    assert action == Action.ALLOW
    assert dcs == ()
    assert safe is res


def test_scan_dlq_records_redacts_pii_in_records() -> None:
    req = _make_request()
    res = _make_result(req).model_copy(
        update={
            "records": [{"email": "jane@example.com", "id": 7}],
            "error_message": "delivery to jane@example.com failed",
        }
    )
    safe, action, dcs = scan_dlq_records(
        res, scanner=RegexScanner(), profile=PROFILE_STRICT
    )
    assert action == Action.REDACT
    assert "pii" in dcs
    assert safe.records[0]["email"] == "[EMAIL]"
    assert safe.records[0]["id"] == 7
    assert "jane@example.com" not in (safe.error_message or "")


def test_scan_dlq_records_refuses_and_quarantines_phi() -> None:
    req = _make_request()
    res = _make_result(req).model_copy(
        update={
            "records": [
                {"note": "patient MRN: 1234567 admitted"},
                {"note": "batch BATCH-ABC1234 filed"},
            ],
            "error_message": "some error",
        }
    )
    safe, action, dcs = scan_dlq_records(
        res, scanner=RegexScanner(), profile=PROFILE_STRICT
    )
    assert action == Action.REFUSE
    assert "phi" in dcs
    assert safe.records == []
    assert safe.error_message is not None
    assert "DLP-REFUSED" in safe.error_message
    assert "phi" in safe.error_message


def test_permissive_profile_never_refuses_a_dlq_entry() -> None:
    req = _make_request()
    res = _make_result(req).model_copy(
        update={"records": [{"mrn": "MRN: 1234567"}]}
    )
    safe, action, _ = scan_dlq_records(
        res, scanner=RegexScanner(), profile=PROFILE_PERMISSIVE
    )
    assert action == Action.REDACT
    assert safe.records[0]["mrn"] != "MRN: 1234567"


@pytest.mark.asyncio
async def test_ingest_envelope_without_dlp_matches_phase11_behaviour() -> None:
    store = InMemoryDLQStore(capacity=10)
    req = _make_request()
    res = _make_result(req).model_copy(
        update={"error_message": "email jane@example.com"}
    )
    entry = await ingest_envelope(store, _envelope(req, res))
    assert entry.dlp_action is None
    assert entry.dlp_data_classes == ()
    assert entry.result.error_message == "email jane@example.com"


@pytest.mark.asyncio
async def test_ingest_envelope_redacts_with_strict_profile() -> None:
    store = InMemoryDLQStore(capacity=10)
    req = _make_request()
    res = _make_result(req).model_copy(
        update={
            "records": [{"email": "jane@example.com"}],
            "error_message": "delivery to jane@example.com failed",
        }
    )
    entry = await ingest_envelope(
        store,
        _envelope(req, res),
        dlp_scanner=RegexScanner(),
        dlp_profile=PROFILE_STRICT,
    )
    assert entry.dlp_action == "redact"
    assert "pii" in entry.dlp_data_classes
    assert entry.result.records[0]["email"] == "[EMAIL]"


@pytest.mark.asyncio
async def test_ingest_envelope_refuses_phi_entry() -> None:
    store = InMemoryDLQStore(capacity=10)
    req = _make_request()
    res = _make_result(req).model_copy(
        update={"records": [{"note": "MRN: 1234567"}]}
    )
    entry = await ingest_envelope(
        store,
        _envelope(req, res),
        dlp_scanner=RegexScanner(),
        dlp_profile=PROFILE_STRICT,
    )
    assert entry.dlp_action == "refuse"
    assert "phi" in entry.dlp_data_classes
    assert entry.result.records == []


@pytest.mark.asyncio
async def test_ingest_envelope_missing_scanner_disables_dlp() -> None:
    """Passing only one of the two DLP knobs is treated as 'not wired'."""
    store = InMemoryDLQStore(capacity=10)
    req = _make_request()
    res = _make_result(req).model_copy(
        update={"records": [{"email": "jane@example.com"}]}
    )
    entry = await ingest_envelope(
        store,
        _envelope(req, res),
        dlp_scanner=None,
        dlp_profile=PROFILE_STRICT,
    )
    assert entry.dlp_action is None
    assert entry.result.records[0]["email"] == "jane@example.com"
