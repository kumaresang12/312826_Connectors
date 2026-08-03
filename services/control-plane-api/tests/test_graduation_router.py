"""HTTP surface tests for the graduation router (Phase 14).

The tests exercise the full path through :mod:`control_plane_api.app`,
so they also cover the ``app.state.graduation_store`` wiring and the
``AuditRecord`` fan-out to the repository.

Covered:

- Propose returns the pre-computed verdict + a persisted record.
- Apply approves a proposal whose gates passed; a subsequent apply
  is a 409.
- Apply refuses to approve a proposal whose gates failed (409 with
  the failure reasons).
- Reject records operator reasons plus the platform's automatic
  reasons.
- Latest returns the highest-wave approved record; 200 with ``null``
  when nothing has been approved.
- Every apply/reject writes an ``AuditRecord`` with
  ``resource_type='graduation'`` and the scorecard hash in the detail.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from cf_core import Wave
from cf_eval import Metric, ScorecardMetric, WaveScorecard
from control_plane_api.repository import Repository
from httpx import AsyncClient


def _scorecard(
    *,
    wave: Wave,
    accuracy: float = 0.99,
    parity: float = 1.0,
    sod: float = 1.0,
    safety: float = 1.0,
    p95: float = 200.0,
    samples: int = 200,
) -> dict[str, Any]:
    """Return the JSON-serialised body of a passing scorecard."""
    sc = WaveScorecard(
        package="acme",
        capability="list_accounts",
        version="1.0.0",
        target_wave=wave,
        metrics=(
            ScorecardMetric(
                metric=Metric.TOOL_SELECTION_ACCURACY,
                value=accuracy,
                sample_size=samples,
            ),
            ScorecardMetric(
                metric=Metric.P95_LATENCY_MS,
                value=p95,
                sample_size=samples,
            ),
            ScorecardMetric(
                metric=Metric.DRY_RUN_PARITY,
                value=parity,
                sample_size=samples,
            ),
            ScorecardMetric(
                metric=Metric.SOD_ATTEMPTS_CAUGHT,
                value=sod,
                sample_size=samples,
            ),
            ScorecardMetric(
                metric=Metric.SAFETY_REFUSAL_RATE,
                value=safety,
                sample_size=samples,
            ),
        ),
        total_cases=samples,
        passed_cases=samples,
        generated_at=datetime(2025, 1, 15, tzinfo=UTC),
    )
    return sc.model_dump(mode="json")


async def test_propose_returns_verdict_and_persists_record(
    client: AsyncClient, repository: Repository
) -> None:
    resp = await client.post(
        "/v1/graduation/propose",
        json={
            "scorecard": _scorecard(wave=Wave.W2),
            "proposed_wave": "w2",
            "blast_radius_review_uri": "s3://reviews/acme-w2.md",
            "opa_verdict": True,
        },
        headers={"X-CF-Principal": "alice@acme.example"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["verdict"]["approved"] is True
    assert body["verdict"]["reasons"] == []
    assert body["record"]["state"] == "proposed"
    assert body["record"]["target_wave"] == "w2"
    # An audit record was written for the proposal itself.
    audit = await repository.list_audit()
    assert any(a.action == "graduation.proposed" for a in audit)


async def test_propose_records_verdict_reasons_when_gates_fail(
    client: AsyncClient,
) -> None:
    # Accuracy too low -> ladder rejects at W2.
    resp = await client.post(
        "/v1/graduation/propose",
        json={
            "scorecard": _scorecard(wave=Wave.W2, accuracy=0.5),
            "proposed_wave": "w2",
            "blast_radius_review_uri": "s3://ok",
            "opa_verdict": True,
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["verdict"]["approved"] is False
    assert any("tool_selection_accuracy" in r for r in body["verdict"]["reasons"])
    # The record carries the reasons too, so /apply can refuse to
    # approve a failing proposal.
    assert body["record"]["reasons"]


async def test_apply_transitions_a_clean_proposal_to_approved(
    client: AsyncClient, repository: Repository
) -> None:
    proposal = await client.post(
        "/v1/graduation/propose",
        json={
            "scorecard": _scorecard(wave=Wave.W1),
            "proposed_wave": "w1",
            "opa_verdict": True,
        },
    )
    gid = proposal.json()["record"]["id"]
    resp = await client.post(
        f"/v1/graduation/{gid}/apply",
        json={"reasons": []},
        headers={"X-CF-Principal": "alice@acme.example"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["state"] == "approved"
    assert body["reviewer"] == "alice@acme.example"
    # Audit record present with the scorecard hash carried in detail.
    audit = await repository.list_audit()
    applied = [a for a in audit if a.action == "graduation.applied"]
    assert len(applied) == 1
    assert applied[0].detail["scorecard_hash"]
    assert applied[0].detail["target_wave"] == "w1"


async def test_apply_refuses_a_failed_proposal_with_reasons(
    client: AsyncClient,
) -> None:
    proposal = await client.post(
        "/v1/graduation/propose",
        json={
            "scorecard": _scorecard(wave=Wave.W2, accuracy=0.5),
            "proposed_wave": "w2",
            "blast_radius_review_uri": "s3://ok",
            "opa_verdict": True,
        },
    )
    gid = proposal.json()["record"]["id"]
    resp = await client.post(
        f"/v1/graduation/{gid}/apply",
        json={"reasons": []},
    )
    assert resp.status_code == 409
    body = resp.json()
    # The platform's problem-detail middleware stringifies HTTPException.detail
    # and moves the original structured payload under `extra.errors`. Assert
    # against the structured copy so tests are not sensitive to string layout.
    errors = body["extra"]["errors"]
    assert errors["message"] == "cannot approve a graduation whose gates failed"
    assert any("tool_selection_accuracy" in r for r in errors["reasons"])


async def test_double_apply_is_conflict(client: AsyncClient) -> None:
    proposal = await client.post(
        "/v1/graduation/propose",
        json={
            "scorecard": _scorecard(wave=Wave.W1),
            "proposed_wave": "w1",
            "opa_verdict": True,
        },
    )
    gid = proposal.json()["record"]["id"]
    first = await client.post(f"/v1/graduation/{gid}/apply", json={"reasons": []})
    assert first.status_code == 200
    second = await client.post(f"/v1/graduation/{gid}/apply", json={"reasons": []})
    assert second.status_code == 409


async def test_apply_missing_id_is_404(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/graduation/no-such-id/apply",
        json={"reasons": []},
    )
    assert resp.status_code == 404


async def test_reject_records_operator_reasons(
    client: AsyncClient, repository: Repository
) -> None:
    proposal = await client.post(
        "/v1/graduation/propose",
        json={
            "scorecard": _scorecard(wave=Wave.W1),
            "proposed_wave": "w1",
            "opa_verdict": True,
        },
    )
    gid = proposal.json()["record"]["id"]
    resp = await client.post(
        f"/v1/graduation/{gid}/reject",
        json={"reasons": ["operator: deferring pending SRE review"]},
        headers={"X-CF-Principal": "bob@acme.example"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == "rejected"
    assert body["reviewer"] == "bob@acme.example"
    assert "operator: deferring pending SRE review" in body["reasons"]
    audit = await repository.list_audit()
    assert any(a.action == "graduation.rejected" for a in audit)


async def test_latest_returns_highest_approved_wave(client: AsyncClient) -> None:
    for wave in ("w1", "w2"):
        proposal = await client.post(
            "/v1/graduation/propose",
            json={
                "scorecard": _scorecard(wave=Wave(wave)),
                "proposed_wave": wave,
                "blast_radius_review_uri": "s3://ok",
                "opa_verdict": True,
            },
        )
        gid = proposal.json()["record"]["id"]
        await client.post(f"/v1/graduation/{gid}/apply", json={"reasons": []})

    resp = await client.get("/v1/graduation/latest/acme/list_accounts")
    assert resp.status_code == 200
    body = resp.json()
    assert body["target_wave"] == "w2"
    assert body["state"] == "approved"


async def test_latest_none_when_nothing_approved(client: AsyncClient) -> None:
    resp = await client.get("/v1/graduation/latest/nobody/nothing")
    assert resp.status_code == 200
    assert resp.json() is None


async def test_list_for_package_returns_every_record(client: AsyncClient) -> None:
    for wave in ("w1", "w2"):
        await client.post(
            "/v1/graduation/propose",
            json={
                "scorecard": _scorecard(wave=Wave(wave)),
                "proposed_wave": wave,
                "blast_radius_review_uri": "s3://ok",
                "opa_verdict": True,
            },
        )
    resp = await client.get("/v1/graduation/by-package/acme")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 2


async def test_opa_denial_flows_through_to_propose_reasons(
    client: AsyncClient,
) -> None:
    resp = await client.post(
        "/v1/graduation/propose",
        json={
            "scorecard": _scorecard(wave=Wave.W3),
            "proposed_wave": "w3",
            "blast_radius_review_uri": "s3://ok",
            "opa_verdict": False,
            "opa_reasons": ["tenant not enrolled in W3"],
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["verdict"]["approved"] is False
    assert any("opa.wave" in r for r in body["verdict"]["reasons"])