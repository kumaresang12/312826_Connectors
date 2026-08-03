"""Wheel-gate tests for the graduation scorecard hook (Phase 14).

Assertion: the control plane refuses a publish whose capability's
declared wave outruns the highest approved scorecard.

The key exit-criterion clause the roadmap pins on Phase 14:

    a synthetic "skip W2" attempt is rejected with a clear error
    citing the missing scorecard.

This suite exercises both:

1. :func:`assert_manifest_matches_graduations` directly (unit-level).
2. The router end-to-end (upload a manifest via `POST /v1/packages`
   in JSON dry-run mode and observe the 409).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from cf_core import (
    Capability,
    CapabilityMode,
    ConfigField,
    ConfigSchema,
    ConnectorPackage,
    DeliverySemantic,
    Wave,
)
from cf_eval import Metric, ScorecardMetric, WaveScorecard
from control_plane_api.graduation import (
    GraduationRecord,
    GraduationState,
    InMemoryGraduationStore,
    ManifestScorecardMismatchError,
    assert_manifest_matches_graduations,
    scorecard_key,
)
from httpx import AsyncClient


def _cap(name: str, wave: Wave | None) -> Capability:
    return Capability(
        name=name,
        display_name=name.replace("_", " ").title(),
        description="test cap",
        mode=CapabilityMode.BATCH,
        delivery_semantic=DeliverySemantic.AT_LEAST_ONCE,
        wave_target=wave,
    )


def _package(
    *,
    name: str = "acme",
    version: str = "1.0.0",
    pkg_wave: Wave | None = Wave.W3,
    cap_waves: tuple[tuple[str, Wave | None], ...] = (("list_accounts", Wave.W1),),
) -> ConnectorPackage:
    return ConnectorPackage(
        name=name,
        version=version,
        display_name=name.title(),
        vendor="acme",
        description="test",
        config_schema=ConfigSchema(fields=(ConfigField(name="url", type="string"),)),
        capabilities=tuple(_cap(cname, cw) for cname, cw in cap_waves),
        wave_target=pkg_wave,
        min_sdk_version="0.1.0",
    )


def _approved_record(
    *,
    package: str,
    capability: str,
    version: str,
    target_wave: Wave,
) -> GraduationRecord:
    sc = WaveScorecard(
        package=package,
        capability=capability,
        version=version,
        target_wave=target_wave,
        metrics=(
            ScorecardMetric(
                metric=Metric.TOOL_SELECTION_ACCURACY, value=0.99, sample_size=200
            ),
            ScorecardMetric(
                metric=Metric.P95_LATENCY_MS, value=100.0, sample_size=200
            ),
        ),
        total_cases=200,
        passed_cases=198,
        generated_at=datetime(2025, 1, 15, tzinfo=UTC),
    )
    # A record that will be marked APPROVED right after construction.
    return GraduationRecord(
        package=package,
        capability=capability,
        version=version,
        target_wave=target_wave,
        scorecard_hash=scorecard_key(sc),
    )


class TestAssertManifestMatchesGraduations:
    async def test_foundation_capabilities_always_pass(self) -> None:
        # A capability at FOUNDATION needs no scorecard.
        pkg = _package(cap_waves=(("noop", Wave.FOUNDATION), ("readonly", None)))
        store = InMemoryGraduationStore()
        # No approved records exist — but FOUNDATION is exempt.
        await assert_manifest_matches_graduations(pkg, store)

    async def test_capability_without_scorecard_rejected(self) -> None:
        pkg = _package(cap_waves=(("list_accounts", Wave.W1),))
        store = InMemoryGraduationStore()
        with pytest.raises(ManifestScorecardMismatchError) as excinfo:
            await assert_manifest_matches_graduations(pkg, store)
        msg = str(excinfo.value)
        assert "list_accounts" in msg
        assert "w1" in msg
        assert "eval-harness" in msg  # actionable next step

    async def test_capability_matching_wave_passes(self) -> None:
        pkg = _package(cap_waves=(("list_accounts", Wave.W2),))
        store = InMemoryGraduationStore()
        rec = await store.propose(
            _approved_record(
                package="acme",
                capability="list_accounts",
                version="1.0.0",
                target_wave=Wave.W2,
            )
        )
        await store.apply_decision(
            rec.id, state=GraduationState.APPROVED, reviewer="alice"
        )
        await assert_manifest_matches_graduations(pkg, store)

    async def test_higher_scorecard_supports_lower_wave(self) -> None:
        # A W3 scorecard is sufficient to publish a W2 capability.
        pkg = _package(cap_waves=(("list_accounts", Wave.W2),))
        store = InMemoryGraduationStore()
        rec = await store.propose(
            _approved_record(
                package="acme",
                capability="list_accounts",
                version="1.0.0",
                target_wave=Wave.W3,
            )
        )
        await store.apply_decision(
            rec.id, state=GraduationState.APPROVED, reviewer="alice"
        )
        await assert_manifest_matches_graduations(pkg, store)

    async def test_capability_wave_outruns_scorecard_rejected(self) -> None:
        # Approved at W1; capability targets W2. This is the roadmap's
        # "skip W2" case in miniature — a capability attempting to
        # advance beyond its eval-harness verdict.
        pkg = _package(cap_waves=(("list_accounts", Wave.W2),))
        store = InMemoryGraduationStore()
        rec = await store.propose(
            _approved_record(
                package="acme",
                capability="list_accounts",
                version="1.0.0",
                target_wave=Wave.W1,
            )
        )
        await store.apply_decision(
            rec.id, state=GraduationState.APPROVED, reviewer="alice"
        )
        with pytest.raises(ManifestScorecardMismatchError) as excinfo:
            await assert_manifest_matches_graduations(pkg, store)
        msg = str(excinfo.value)
        assert "list_accounts" in msg
        assert "w2" in msg
        assert "w1" in msg  # references the currently-approved lower wave

    async def test_only_the_first_offender_is_reported(self) -> None:
        # Two failing capabilities; the helper raises on the first one
        # so the operator gets an actionable single message.
        pkg = _package(
            cap_waves=(("list_accounts", Wave.W1), ("delete_account", Wave.W2))
        )
        store = InMemoryGraduationStore()
        with pytest.raises(ManifestScorecardMismatchError) as excinfo:
            await assert_manifest_matches_graduations(pkg, store)
        # Whichever capability the iteration lands on first, only its
        # name is in the message — this is by design.
        msg = str(excinfo.value)
        assert ("list_accounts" in msg) ^ ("delete_account" in msg)


async def test_upload_refuses_when_no_scorecard_exists(client: AsyncClient) -> None:
    """End-to-end: uploading a manifest with a W1 capability but no
    approved scorecard for it is a 409 on the JSON dry-run path.
    """
    pkg = _package(cap_waves=(("list_accounts", Wave.W1),))
    resp = await client.post(
        "/v1/packages",
        json={"manifest": pkg.model_dump(mode="json")},
        headers={"X-CF-Principal": "alice@acme.example"},
    )
    assert resp.status_code == 409, resp.text
    detail: Any = resp.json()["detail"]
    # Detail is the ManifestScorecardMismatchError message.
    assert "list_accounts" in detail
    assert "eval-harness" in detail


async def test_upload_accepts_when_scorecard_matches(client: AsyncClient) -> None:
    # Seed an approved record for (acme, list_accounts, W1) via the
    # graduation router, then upload the manifest.
    scorecard_body: dict[str, Any] = WaveScorecard(
        package="acme",
        capability="list_accounts",
        version="1.0.0",
        target_wave=Wave.W1,
        metrics=(
            ScorecardMetric(
                metric=Metric.TOOL_SELECTION_ACCURACY, value=0.99, sample_size=50
            ),
            ScorecardMetric(
                metric=Metric.P95_LATENCY_MS, value=100.0, sample_size=50
            ),
        ),
        total_cases=50,
        passed_cases=49,
        generated_at=datetime(2025, 1, 15, tzinfo=UTC),
    ).model_dump(mode="json")

    proposal = await client.post(
        "/v1/graduation/propose",
        json={
            "scorecard": scorecard_body,
            "proposed_wave": "w1",
            "opa_verdict": True,
        },
        headers={"X-CF-Principal": "alice@acme.example"},
    )
    assert proposal.status_code == 201
    gid = proposal.json()["record"]["id"]
    applied = await client.post(f"/v1/graduation/{gid}/apply", json={"reasons": []})
    assert applied.status_code == 200

    pkg = _package(cap_waves=(("list_accounts", Wave.W1),))
    resp = await client.post(
        "/v1/packages",
        json={"manifest": pkg.model_dump(mode="json")},
        headers={"X-CF-Principal": "alice@acme.example"},
    )
    assert resp.status_code == 201, resp.text


async def test_upload_of_foundation_only_manifest_needs_no_scorecard(
    client: AsyncClient,
) -> None:
    # A connector whose capabilities all target FOUNDATION (or are
    # unset) publishes without ever running the eval-harness.
    pkg = _package(
        pkg_wave=Wave.FOUNDATION,
        cap_waves=(("noop", Wave.FOUNDATION), ("readonly", None)),
    )
    resp = await client.post(
        "/v1/packages",
        json={"manifest": pkg.model_dump(mode="json")},
    )
    assert resp.status_code == 201, resp.text