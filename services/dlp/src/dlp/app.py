"""FastAPI DLP service (P-16, Phase 12).

Endpoints
---------
* ``GET  /healthz``   -- liveness.
* ``GET  /readyz``    -- readiness.
* ``POST /v1/scan``   -- scan a payload; returns a
  :class:`~dlp.models.ScanResponse`.

Design
------
* No hard dependency on a specific scanner or profile store. The
  concrete :class:`~cf_dlp.Scanner` and the ``profiles`` mapping are
  DI'd at :func:`create_app` time so tests substitute an in-memory
  regex scanner + the three shipped profiles without patches.
* Per-tenant profile resolution: ``request.profile`` > tenant
  override > service default. If the resolved name is unknown, the
  service returns HTTP 400 -- profile typos should surface loudly.
* Counters. When ``cf-telemetry`` is installed with the
  ``prometheus`` extra, we register three counters
  (``cf_dlp_scans_total``, ``cf_dlp_hits_total``,
  ``cf_dlp_refusals_total``) so the Grafana dashboard has real
  series to render.
* Error shape. The shared ``cf_http.install_problem_detail_handler``
  is installed so every 4xx/5xx uses the ``ProblemDetail`` schema
  the console consumes through the gateway.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cf_http import install_problem_detail_handler
from fastapi import FastAPI, HTTPException

from cf_dlp import (
    PROFILE_PERMISSIVE,
    PROFILE_SHADOW,
    PROFILE_STRICT,
    Action,
    DlpProfile,
    RegexScanner,
    Scanner,
    scan_payload,
)

from dlp.models import ScanRequest, ScanResponse
from dlp.settings import Settings

# ---------------------------------------------------------------------------
# Default profile catalogue
# ---------------------------------------------------------------------------

DEFAULT_PROFILES: dict[str, DlpProfile] = {
    PROFILE_STRICT.name: PROFILE_STRICT,
    PROFILE_PERMISSIVE.name: PROFILE_PERMISSIVE,
    PROFILE_SHADOW.name: PROFILE_SHADOW,
}


# ---------------------------------------------------------------------------
# Optional metrics -- degrade cleanly when prometheus_client is absent
# ---------------------------------------------------------------------------


def _make_counters() -> dict[str, Any]:
    """Return a dict of counters, or a no-op stand-in if prometheus is off.

    Each app instance gets its **own** ``CollectorRegistry`` so that
    calling :func:`create_app` more than once in the same process (the
    default in unit tests, and legitimate in embedded / multi-tenant
    deployments) does not trip prometheus_client's global-registry
    duplicate-timeseries guard.
    """

    try:
        from prometheus_client import (  # type: ignore[import-not-found]
            CollectorRegistry,
            Counter,
        )
    except ImportError:  # pragma: no cover -- exercised in the no-metrics test

        class _Noop:
            def labels(self, **_: Any) -> "_Noop":
                return self

            def inc(self, _n: float = 1.0) -> None:  # noqa: D401
                return None

        noop = _Noop()
        return {"scans": noop, "hits": noop, "refusals": noop, "registry": None}

    registry = CollectorRegistry()
    return {
        "scans": Counter(
            "cf_dlp_scans_total",
            "DLP scans performed by tenant and resolved action.",
            ["tenant", "action", "profile"],
            registry=registry,
        ),
        "hits": Counter(
            "cf_dlp_hits_total",
            "DLP hits observed by tenant and data class.",
            ["tenant", "data_class"],
            registry=registry,
        ),
        "refusals": Counter(
            "cf_dlp_refusals_total",
            "DLP refusals by tenant and profile.",
            ["tenant", "profile"],
            registry=registry,
        ),
        "registry": registry,
    }


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_app(
    *,
    settings: Settings | None = None,
    scanner: Scanner | None = None,
    profiles: Mapping[str, DlpProfile] | None = None,
    tenant_overrides: Mapping[str, str] | None = None,
) -> FastAPI:
    """Build the FastAPI app.

    Parameters
    ----------
    settings
        Runtime configuration; defaults to :class:`Settings` from env.
    scanner
        DLP scanner; defaults to :class:`RegexScanner` with the
        shipped rule pack.
    profiles
        Name -> profile map. Defaults to the three shipped profiles.
    tenant_overrides
        ``tenant -> profile_name`` map. Missing tenants fall through
        to ``settings.default_profile``.
    """

    settings = settings or Settings()
    scanner = scanner or RegexScanner()
    profiles = dict(profiles) if profiles else DEFAULT_PROFILES
    overrides: dict[str, str] = dict(tenant_overrides or {})

    if settings.default_profile not in profiles:
        raise ValueError(
            f"default_profile {settings.default_profile!r} not present in profiles map "
            f"(known: {sorted(profiles)!r})"
        )

    counters = _make_counters()
    app = FastAPI(title="cf-dlp", version="0.1.0")

    # Expose the wiring so tests can peek without monkey-patching.
    app.state.settings = settings
    app.state.scanner = scanner
    app.state.profiles = profiles
    app.state.tenant_overrides = overrides
    app.state.counters = counters

    def _resolve_profile(request: ScanRequest) -> tuple[str, DlpProfile]:
        name = (
            request.profile
            or (overrides.get(request.tenant) if request.tenant else None)
            or settings.default_profile
        )
        if name not in profiles:
            raise HTTPException(
                status_code=400,
                detail=f"unknown DLP profile {name!r}",
            )
        return name, profiles[name]

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> dict[str, Any]:
        return {
            "status": "ready",
            "profiles": sorted(profiles),
            "default_profile": settings.default_profile,
        }

    @app.post("/v1/scan", response_model=ScanResponse)
    def scan(req: ScanRequest) -> ScanResponse:
        if settings.require_tenant and not req.tenant:
            raise HTTPException(status_code=400, detail="tenant is required")
        profile_name, profile = _resolve_profile(req)
        verdict = scan_payload(
            req.payload,
            profile=profile,
            scanner=scanner,
            declared=req.declared,
        )
        tenant_label = req.tenant or "unknown"
        counters["scans"].labels(
            tenant=tenant_label, action=verdict.action.value, profile=profile_name
        ).inc()
        for dc in verdict.data_classes:
            counters["hits"].labels(tenant=tenant_label, data_class=dc.value).inc()
        if verdict.action == Action.REFUSE:
            counters["refusals"].labels(
                tenant=tenant_label, profile=profile_name
            ).inc()
        return ScanResponse(
            action=verdict.action,
            hits=verdict.hits,
            data_classes=verdict.data_classes,
            redacted=verdict.redacted,
            reason=verdict.reason,
            profile_used=profile_name,
            tenant=req.tenant,
        )

    # Uniform error shape across the console gateway. Every DLP error
    # (unknown profile, missing tenant) now surfaces as a
    # ``ProblemDetail`` body, matching the control plane.
    install_problem_detail_handler(app)

    return app


__all__ = ["DEFAULT_PROFILES", "create_app"]
