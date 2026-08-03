"""Tests for `PolicyGuard`."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from cf_sdk import GuardInputs, PolicyDenied, PolicyGuard

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Decision:
    allow: bool
    reasons: tuple[str, ...] = ()


class _FakeFGA:
    def __init__(self, *, allow: bool, reason: str = "") -> None:
        self._allow = allow
        self._reason = reason
        self.calls: list[object] = []

    async def check(self, request: object) -> _FGAResult:
        self.calls.append(request)
        return _FGAResult(self._allow, self._reason)


@dataclass(frozen=True)
class _FGAResult:
    allowed: bool
    reason: str = ""


class _FakeEvaluator:
    """One-shot evaluator that returns a fixed decision on every call."""

    def __init__(self, decision: _Decision) -> None:
        self.decision = decision
        self.calls: list[dict[str, object]] = []

    async def evaluate(self, **kwargs: object) -> _Decision:
        self.calls.append(kwargs)
        return self.decision


def _guard(
    *,
    fga_allow: bool = True,
    sod_allow: bool = True,
    blast_allow: bool = True,
    wave_allow: bool = True,
    residency_allow: bool | None = None,
) -> tuple[PolicyGuard, _FakeFGA, list[_FakeEvaluator]]:
    fga = _FakeFGA(allow=fga_allow, reason="test fga")
    sod = _FakeEvaluator(_Decision(sod_allow, () if sod_allow else ("sod deny",)))
    blast = _FakeEvaluator(_Decision(blast_allow, () if blast_allow else ("blast deny",)))
    wave = _FakeEvaluator(_Decision(wave_allow, () if wave_allow else ("wave deny",)))
    residency = (
        None
        if residency_allow is None
        else _FakeEvaluator(
            _Decision(residency_allow, () if residency_allow else ("residency deny",))
        )
    )
    guard = PolicyGuard(
        fga_client=fga,
        sod=sod,
        blast_radius=blast,
        wave=wave,
        residency=residency,
    )
    return guard, fga, [sod, blast, wave] + ([residency] if residency else [])


def _inputs(**overrides: object) -> GuardInputs:
    base = {
        "tenant_id": "acme",
        "caller_id": "alice",
        "connector": "sf",
        "capability": "create_order",
        "classification": "ACTION",
    }
    base.update(overrides)
    return GuardInputs(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Fast-path: READ classification skips enforcement
# ---------------------------------------------------------------------------


async def test_read_classification_skips_guard() -> None:
    guard, fga, evaluators = _guard(fga_allow=False, sod_allow=False)
    await guard.enforce(_inputs(classification="READ"))
    assert fga.calls == []
    for ev in evaluators:
        assert ev.calls == []


# ---------------------------------------------------------------------------
# FGA denies short-circuit the fan-out
# ---------------------------------------------------------------------------


async def test_fga_deny_raises_before_policy_fanout() -> None:
    guard, fga, evaluators = _guard(fga_allow=False)
    with pytest.raises(PolicyDenied) as excinfo:
        await guard.enforce(_inputs())
    assert "fga" in "".join(excinfo.value.reasons)
    assert len(fga.calls) == 1
    for ev in evaluators:
        assert ev.calls == []


# ---------------------------------------------------------------------------
# First OPA deny wins
# ---------------------------------------------------------------------------


async def test_sod_deny_short_circuits() -> None:
    guard, _, evaluators = _guard(sod_allow=False)
    sod, blast, wave = evaluators[0], evaluators[1], evaluators[2]
    with pytest.raises(PolicyDenied) as excinfo:
        await guard.enforce(_inputs())
    assert "sod deny" in excinfo.value.reasons
    assert len(sod.calls) == 1
    assert blast.calls == []
    assert wave.calls == []


async def test_blast_deny_after_sod_allow() -> None:
    guard, _, evaluators = _guard(blast_allow=False)
    sod, blast, wave = evaluators[0], evaluators[1], evaluators[2]
    with pytest.raises(PolicyDenied) as excinfo:
        await guard.enforce(_inputs())
    assert "blast deny" in excinfo.value.reasons
    assert len(sod.calls) == 1
    assert len(blast.calls) == 1
    assert wave.calls == []


async def test_wave_deny_after_sod_and_blast_allow() -> None:
    guard, _, _evaluators = _guard(wave_allow=False)
    with pytest.raises(PolicyDenied) as excinfo:
        await guard.enforce(_inputs())
    assert "wave deny" in excinfo.value.reasons


# ---------------------------------------------------------------------------
# All-allow path returns quietly
# ---------------------------------------------------------------------------


async def test_all_allow_returns_none() -> None:
    guard, fga, evaluators = _guard()
    result = await guard.enforce(_inputs())
    assert result is None
    assert len(fga.calls) == 1
    for ev in evaluators:
        assert len(ev.calls) == 1


# ---------------------------------------------------------------------------
# Residency evaluator only fires when configured AND residency is declared
# ---------------------------------------------------------------------------


async def test_residency_deny_when_configured() -> None:
    guard, _, _ = _guard(residency_allow=False)
    with pytest.raises(PolicyDenied) as excinfo:
        await guard.enforce(_inputs(residency="EU", tenant_residency="US"))
    assert "residency deny" in excinfo.value.reasons


async def test_residency_skipped_when_no_manifest_residency() -> None:
    guard, _, evaluators = _guard(residency_allow=False)
    await guard.enforce(_inputs())
    # residency evaluator was configured but shouldn't have been called.
    assert evaluators[-1].calls == []


# ---------------------------------------------------------------------------
# PolicyDenied is a TerminalError so the executor's existing handler catches it.
# ---------------------------------------------------------------------------


def test_policy_denied_is_terminal_error() -> None:
    from cf_sdk import TerminalError

    err = PolicyDenied("alice→sf.create_order", ("nope",))
    assert isinstance(err, TerminalError)
    assert "alice" in str(err)
    assert err.reasons == ("nope",)