"""`PolicyGuard` \u2014 the runtime-edge policy check.

The guard is called by the runtime worker **before** every
`plugin.validate()`: an `ACTION`-classified capability requires both a
matching FGA tuple (entitlement) AND an OPA `allow` decision (rule).
On deny, `PolicyGuard.enforce` raises `PolicyDenied` \u2014 the executor
converts that into a terminal run outcome and audits it.

Design notes:

- The guard uses **duck-typed** clients (`_FGAClient`, `_PolicyClient`)
  so it doesn't drag `cf-authz` and `cf-policy` into every connector's
  install closure. A caller can implement either surface locally (e.g.
  a fake for tests) as long as it exposes the two methods we call.
- Read-only capabilities (`classification="READ"`) skip the entire
  policy check by default; the roadmap only mandates enforcement for
  `WRITE` and `ACTION`.
- The guard is stateless; wire one per worker process at startup.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from cf_sdk.errors import TerminalError


class PolicyDenied(TerminalError):
    """Raised when the policy plane denies a run.

    `reasons` is copied verbatim from the OPA / FGA response so the
    audit trail records exactly what the policy said.
    """

    def __init__(self, subject: str, reasons: tuple[str, ...]) -> None:
        joined = "; ".join(reasons) if reasons else "policy denied"
        super().__init__(f"policy denied for {subject}: {joined}")
        self.subject = subject
        self.reasons = reasons


@dataclass(frozen=True, slots=True)
class GuardInputs:
    """Everything the guard needs to make a decision.

    Kept flat so callers can build one from a `RunRequest` + the
    capability metadata surfaced by `cf-core` without pulling in
    those types directly.
    """

    tenant_id: str | None
    caller_id: str
    connector: str
    capability: str
    classification: str  # "READ" | "WRITE" | "ACTION"
    blast_radius: str = "SINGLE_TENANT"
    wave_target: str = "FOUNDATION"
    sod_tags: tuple[str, ...] = ()
    residency: str | None = None
    # Precomputed policy inputs. The guard is happy to be given these
    # so a caller can override defaults per-run (e.g. wave enrolment
    # comes from the tenant record, not the manifest).
    held_duties: tuple[str, ...] = ()
    tenant_residency: str | None = None
    tenant_risk_tier: str = "LOW"
    tenant_wave: str = "FOUNDATION"


@runtime_checkable
class _FGAClient(Protocol):
    async def check(self, request: Any) -> Any: ...


@runtime_checkable
class _PolicyClient(Protocol):
    """Something with a `.sod`, `.blast_radius`, `.wave` etc. \u2014 or a
    single `evaluate` method taking `(bundle, payload)`.

    We accept the coarser shape here so tests can pass a lambda-ish
    fake without wiring the full evaluator suite.
    """


class PolicyGuard:
    """Enforce the two-tier policy at the runtime edge.

    The guard is intentionally small \u2014 the heavy lifting lives in
    `cf-authz` and `cf-policy`. All this class does is:

    1. Skip enforcement for `READ` capabilities.
    2. Ask the FGA client whether `caller#can_invoke@tool` holds.
    3. If yes, fan out to the OPA-bundle evaluators (sod, blast_radius,
       wave, residency). Any deny \u2192 raise `PolicyDenied`.

    The `change_window` evaluator is deliberately excluded from the
    default fan-out: it needs request-time and window metadata that
    only the scheduler has, so the scheduler calls it directly and
    hands the caller a signed approval token.
    """

    def __init__(
        self,
        *,
        fga_client: _FGAClient,
        sod: Any,
        blast_radius: Any,
        wave: Any,
        residency: Any | None = None,
    ) -> None:
        self._fga = fga_client
        self._sod = sod
        self._blast = blast_radius
        self._wave = wave
        self._residency = residency

    async def enforce(self, inputs: GuardInputs) -> None:
        """Raise `PolicyDenied` when either tier denies; return quietly on allow.

        `READ` classification is a fast-path skip: the roadmap only
        mandates gating on `WRITE` and `ACTION`. Individual deployments
        can subclass the guard and override this if they want stricter
        posture.
        """
        if inputs.classification == "READ":
            return

        await self._check_fga(inputs)

        # Fan-out policy bundles. First deny wins so we don't pay for
        # bundles we're about to ignore.
        decision = await self._sod.evaluate(
            tenant_id=inputs.tenant_id,
            held_duties=inputs.held_duties,
            sod_tags=inputs.sod_tags,
        )
        if not decision.allow:
            raise PolicyDenied(self._subject(inputs), decision.reasons)

        decision = await self._blast.evaluate(
            tenant_id=inputs.tenant_id,
            blast_radius=inputs.blast_radius,
            risk_tier=inputs.tenant_risk_tier,
        )
        if not decision.allow:
            raise PolicyDenied(self._subject(inputs), decision.reasons)

        decision = await self._wave.evaluate(
            tenant_id=inputs.tenant_id,
            wave_target=inputs.wave_target,
            tenant_wave=inputs.tenant_wave,
        )
        if not decision.allow:
            raise PolicyDenied(self._subject(inputs), decision.reasons)

        if self._residency is not None and inputs.residency is not None:
            decision = await self._residency.evaluate(
                tenant_id=inputs.tenant_id,
                tenant_residency=inputs.tenant_residency or inputs.residency,
                manifest_residency=inputs.residency,
                data_class="PII",  # conservative default
            )
            if not decision.allow:
                raise PolicyDenied(self._subject(inputs), decision.reasons)

    async def _check_fga(self, inputs: GuardInputs) -> None:
        # Deferred so `cf_authz` stays optional at import time. Real
        # deployments always have it; connectors that don't import the
        # SDK's `guard` module never pay this cost.
        from cf_authz import CheckRequest, Tuple  # noqa: PLC0415

        req = CheckRequest(
            tuple=Tuple(
                user=f"caller:{inputs.caller_id}",
                relation="can_invoke",
                object=f"tool:{inputs.connector}__{inputs.capability}",
            )
        )
        resp = await self._fga.check(req)
        if not resp.allowed:
            raise PolicyDenied(
                self._subject(inputs),
                (f"fga: {resp.reason}",) if resp.reason else ("fga deny",),
            )

    @staticmethod
    def _subject(inputs: GuardInputs) -> str:
        return f"{inputs.caller_id}\u2192{inputs.connector}.{inputs.capability}"


__all__ = ["GuardInputs", "PolicyDenied", "PolicyGuard"]
