"""System endpoints (Phase B of the web-console API plan).

Endpoints
---------

* ``GET /v1/system/version``  \u2014 service name, code version, optional git
  sha + build time (best-effort from env).
* ``GET /v1/system/doctor``   \u2014 readiness on steroids: runs a small
  clause library against the live process (repository responds,
  proxy targets configured, graduation store present, artifact dir
  writable) and returns a structured report the console renders as
  green/yellow/red bullets.

The doctor clause library mirrors the ``cf doctor`` CLI clauses so the
same checks power the console and the developer's local shell. Each
clause returns a :class:`DoctorCheck` with a status of ``ok``,
``warn``, or ``fail``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version as _pkg_version
from pathlib import Path

from fastapi import APIRouter, Request

from control_plane_api.schemas import DoctorCheck, DoctorReport, VersionResponse
from control_plane_api.settings import get_settings

router = APIRouter(prefix="/v1/system", tags=["system"])


# ---------------------------------------------------------------------------
# Version
# ---------------------------------------------------------------------------


def _resolve_version() -> str:
    """Look up the installed package version, falling back to ``0.0.0``.

    The gateway lives in ``services/control-plane-api``; its dist name
    is ``control-plane-api``. In dev checkouts the distribution isn't
    installed so we degrade gracefully rather than 500ing on the
    version endpoint.
    """

    for candidate in ("control-plane-api", "control_plane_api"):
        try:
            return _pkg_version(candidate)
        except PackageNotFoundError:
            continue
    return "0.0.0"


@router.get(
    "/version",
    response_model=VersionResponse,
    summary="Service version + build metadata",
)
async def get_version() -> VersionResponse:
    """Return static build metadata for the running service."""

    settings = get_settings()
    build_time_raw = os.environ.get("CF_CONTROL_BUILD_TIME")
    build_time: datetime | None = None
    if build_time_raw:
        # Accept anything ``datetime.fromisoformat`` can parse; degrade
        # to ``None`` if the operator set something weird.
        try:
            build_time = datetime.fromisoformat(build_time_raw)
        except ValueError:
            build_time = None
    return VersionResponse(
        service=settings.service_name,
        version=_resolve_version(),
        git_sha=os.environ.get("CF_CONTROL_GIT_SHA") or None,
        build_time=build_time,
    )


# ---------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------


async def _check_repository(request: Request) -> DoctorCheck:
    """Repository is responsive.

    Uses ``list_tenants`` \u2014 same cheap call ``/readyz`` does \u2014 so a
    broken DSN surfaces here before the console tries to write.
    """

    try:
        await request.app.state.repository.list_tenants()
    except Exception as exc:  # pragma: no cover - failure path
        return DoctorCheck(
            name="repository",
            status="fail",
            detail=f"list_tenants failed: {exc!r}",
        )
    return DoctorCheck(name="repository", status="ok", detail="")


def _check_artifact_dir() -> DoctorCheck:
    """Artifact directory exists and is writable.

    Package upload lands here; a read-only filesystem makes the
    packages router 500 on multipart uploads, so we surface it early.
    """

    settings = get_settings()
    path = Path(settings.artifact_dir)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return DoctorCheck(
            name="artifact_dir",
            status="fail",
            detail=f"cannot create {path}: {exc}",
        )
    if not os.access(path, os.W_OK):
        return DoctorCheck(
            name="artifact_dir",
            status="fail",
            detail=f"{path} is not writable",
        )
    return DoctorCheck(name="artifact_dir", status="ok", detail=str(path))


def _check_proxy_targets() -> DoctorCheck:
    """Report which satellite proxy URLs are configured.

    Missing URLs are a ``warn`` (not ``fail``) so a slim deployment
    that only ships the gateway still boots green \u2014 the affected
    routes return their own 503 with a ``ProblemDetail`` body.
    """

    settings = get_settings()
    attrs = (
        "dlq_replay_url",
        "approvals_url",
        "schema_proxy_url",
        "webhooks_url",
        "dlp_url",
        "northbound_rest_url",
    )
    configured = [a for a in attrs if getattr(settings, a, None)]
    missing = [a for a in attrs if not getattr(settings, a, None)]
    if not configured:
        return DoctorCheck(
            name="proxy_targets",
            status="warn",
            detail="no satellite URLs configured; console proxy routes return 503",
        )
    if missing:
        return DoctorCheck(
            name="proxy_targets",
            status="warn",
            detail=f"missing: {', '.join(missing)}",
        )
    return DoctorCheck(
        name="proxy_targets",
        status="ok",
        detail=f"all configured ({len(configured)} targets)",
    )


def _check_graduation_store(request: Request) -> DoctorCheck:
    """Graduation store is wired.

    Phase 14 attaches the store to ``app.state``; a missing attribute
    means the wheel gate has no wave gate.
    """

    store = getattr(request.app.state, "graduation_store", None)
    if store is None:
        return DoctorCheck(
            name="graduation_store",
            status="fail",
            detail="app.state.graduation_store is missing",
        )
    return DoctorCheck(
        name="graduation_store",
        status="ok",
        detail=type(store).__name__,
    )


def _check_signature_verifier(request: Request) -> DoctorCheck:
    """Signature verifier mode is a policy choice, not a failure.

    We surface the mode so the console can badge the platform's
    security posture at a glance.
    """

    verifier = getattr(request.app.state, "signature_verifier", None)
    if verifier is None:
        return DoctorCheck(
            name="signature_verifier",
            status="fail",
            detail="verifier is missing",
        )
    settings = get_settings()
    status_val = "warn" if settings.signature_mode == "permissive" else "ok"
    return DoctorCheck(
        name="signature_verifier",
        status=status_val,
        detail=f"mode={settings.signature_mode}",
    )


@router.get(
    "/doctor",
    response_model=DoctorReport,
    summary="Aggregate health-check report for the console",
)
async def get_doctor(request: Request) -> DoctorReport:
    """Run every clause and roll up an overall status.

    ``fail`` in any clause \u2192 overall ``fail``.
    Otherwise ``warn`` in any clause \u2192 overall ``warn``.
    All clean \u2192 ``ok``.
    """

    checks = [
        await _check_repository(request),
        _check_artifact_dir(),
        _check_proxy_targets(),
        _check_graduation_store(request),
        _check_signature_verifier(request),
    ]
    if any(c.status == "fail" for c in checks):
        overall = "fail"
    elif any(c.status == "warn" for c in checks):
        overall = "warn"
    else:
        overall = "ok"
    return DoctorReport(status=overall, checks=checks)


# Silence an unused-import warning when only UTC is referenced through
# ``datetime.fromisoformat``.
_ = UTC


__all__ = ["router"]
