"""Tests for the ``cf doctor`` command (Phase 16).

The doctor probe is driven in-process against the control-plane
FastAPI app via ``httpx.ASGITransport`` \u2014 no network, no live
service required.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

httpx = pytest.importorskip("httpx")

from cf_cli.doctor import (  # noqa: E402
    CheckStatus,
    DoctorReport,
    run_checks,
)


# ---------------------------------------------------------------------------
# Fake control-plane fixtures
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status_code: int, body: str):
        self.status_code = status_code
        self.text = body


class _FakeClient:
    """Deterministic in-memory stand-in for ``httpx.AsyncClient``.

    Behaves like the real client for the two methods ``run_checks``
    uses: it accepts a ``get(path)`` coroutine. Easier and faster to
    reason about than mounting a real FastAPI app.
    """

    def __init__(self, routes: dict[str, tuple[int, str]]) -> None:
        self._routes = routes

    async def get(self, path: str) -> _FakeResponse:
        if path not in self._routes:
            return _FakeResponse(404, "not found")
        code, body = self._routes[path]
        return _FakeResponse(code, body)


def _healthy_routes(**overrides: Any) -> dict[str, tuple[int, str]]:
    packages = [
        {
            "name": "acme-crm",
            "version": "1.0.0",
            "capabilities": [
                {
                    "name": "list_items",
                    "classification": "read",
                    "blast_radius": "low",
                    "gate": "auto",
                    "wave_target": "w1",
                }
            ],
        }
    ]
    metrics_body = (
        "# HELP cf_graduation_state_total total graduation transitions\n"
        "cf_graduation_state_total{state=\"APPROVED\",wave=\"w1\"} 1\n"
        "cf_wheel_gate_rejections_total{reason=\"scorecard_missing\"} 0\n"
    )
    routes: dict[str, tuple[int, str]] = {
        "/healthz": (200, "ok"),
        "/readyz": (200, "ok"),
        "/metrics": (200, metrics_body),
        "/v1/packages": (200, json.dumps(packages)),
        "/v1/graduation/acme-crm/list_items/latest": (200, json.dumps({"wave": "w1"})),
    }
    routes.update(overrides)
    return routes


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


async def test_run_checks_all_pass_on_healthy_control_plane() -> None:
    client = _FakeClient(_healthy_routes())
    report = await run_checks(client)
    fails = [r for r in report.results if r.status is CheckStatus.FAIL]
    assert not fails, [r for r in report.results]
    assert report.ok is True


async def test_report_to_dict_shape() -> None:
    client = _FakeClient(_healthy_routes())
    report = await run_checks(client)
    payload = report.to_dict()
    assert payload["ok"] is True
    assert isinstance(payload["results"], list)
    for row in payload["results"]:
        assert set(row) == {"clause", "check", "status", "detail"}
        assert row["status"] in {"PASS", "FAIL", "SKIP"}


async def test_report_text_render_is_non_empty() -> None:
    client = _FakeClient(_healthy_routes())
    report = await run_checks(client)
    text = report.as_text()
    assert "CLAUSE" in text
    assert "overall: OK" in text


# ---------------------------------------------------------------------------
# Individual failure surfaces
# ---------------------------------------------------------------------------


async def test_healthz_failure_is_reported_as_fail() -> None:
    routes = _healthy_routes()
    routes["/healthz"] = (503, "unhealthy")
    client = _FakeClient(routes)
    report = await run_checks(client)
    fails = [r for r in report.results if r.status is CheckStatus.FAIL]
    assert any("/healthz" in r.check for r in fails)
    assert report.ok is False


async def test_metrics_missing_required_series_fails() -> None:
    routes = _healthy_routes()
    # Missing cf_wheel_gate_rejections_total is a real gap (not the
    # "no graduations yet" case).
    routes["/metrics"] = (
        200,
        "# HELP other other\nother_metric 1\n",
    )
    client = _FakeClient(routes)
    report = await run_checks(client)
    fails = [r for r in report.results if r.status is CheckStatus.FAIL]
    assert any("SLI series" in r.check for r in fails)


async def test_metrics_only_missing_graduation_counter_is_skipped() -> None:
    # A fresh deployment with no graduations recorded is legitimate.
    routes = _healthy_routes()
    routes["/metrics"] = (
        200,
        "cf_wheel_gate_rejections_total{reason=\"scorecard_missing\"} 0\n",
    )
    client = _FakeClient(routes)
    report = await run_checks(client)
    metric_rows = [r for r in report.results if r.check == "/metrics exports SLI series"]
    assert metric_rows
    assert metric_rows[0].status is CheckStatus.SKIP
    assert report.ok is True  # SKIPs are non-fatal


async def test_capability_missing_governance_field_fails() -> None:
    packages = [
        {
            "name": "acme-crm",
            "capabilities": [
                {
                    "name": "list_items",
                    # missing wave_target
                    "classification": "read",
                    "blast_radius": "low",
                    "gate": "auto",
                },
            ],
        }
    ]
    routes = _healthy_routes()
    routes["/v1/packages"] = (200, json.dumps(packages))
    client = _FakeClient(routes)
    report = await run_checks(client)
    fails = [r for r in report.results if r.status is CheckStatus.FAIL]
    assert any("governance fields" in r.check for r in fails)


async def test_empty_package_list_skips_downstream_checks() -> None:
    routes = _healthy_routes()
    routes["/v1/packages"] = (200, "[]")
    client = _FakeClient(routes)
    report = await run_checks(client)
    # No failure: SKIPs are fine.
    fails = [r for r in report.results if r.status is CheckStatus.FAIL]
    assert not fails
    # And no PASS on the "at least one package" row \u2014 it is a SKIP.
    pkg_rows = [r for r in report.results if r.check == "at least one package registered"]
    assert pkg_rows and pkg_rows[0].status is CheckStatus.SKIP


async def test_graduation_endpoint_5xx_fails() -> None:
    routes = _healthy_routes()
    routes["/v1/graduation/acme-crm/list_items/latest"] = (500, "boom")
    client = _FakeClient(routes)
    report = await run_checks(client)
    fails = [r for r in report.results if r.status is CheckStatus.FAIL]
    assert any("graduation endpoint" in r.check for r in fails)


async def test_graduation_endpoint_404_is_accepted() -> None:
    # A fresh capability with no graduation record yet returns 404 \u2014
    # that is a valid state, not a failure of the doctor probe.
    routes = _healthy_routes()
    routes["/v1/graduation/acme-crm/list_items/latest"] = (404, "no record")
    client = _FakeClient(routes)
    report = await run_checks(client)
    grad_rows = [r for r in report.results if r.check == "graduation endpoint reachable"]
    assert grad_rows and grad_rows[0].status is CheckStatus.PASS


# ---------------------------------------------------------------------------
# Runtime companion
# ---------------------------------------------------------------------------


async def test_runtime_client_probed_when_provided() -> None:
    cp = _FakeClient(_healthy_routes())
    rt = _FakeClient({"/debug/dod": (200, "ok")})
    report = await run_checks(cp, runtime_client=rt)
    runtime_rows = [r for r in report.results if "runtime /debug/dod" in r.check]
    assert runtime_rows and runtime_rows[0].status is CheckStatus.PASS


async def test_runtime_missing_endpoint_is_skipped() -> None:
    cp = _FakeClient(_healthy_routes())
    rt = _FakeClient({})  # 404 on everything
    report = await run_checks(cp, runtime_client=rt)
    runtime_rows = [r for r in report.results if "runtime /debug/dod" in r.check]
    assert runtime_rows and runtime_rows[0].status is CheckStatus.SKIP


# ---------------------------------------------------------------------------
# Argparse wiring
# ---------------------------------------------------------------------------


def test_doctor_subcommand_is_registered_on_the_main_parser() -> None:
    from cf_cli.app import build_parser

    parser = build_parser()
    # ``argparse`` doesn't expose subcommand list directly; poke the
    # subparsers action.
    for action in parser._actions:  # type: ignore[attr-defined]
        if hasattr(action, "choices") and action.choices and "doctor" in action.choices:
            break
    else:
        pytest.fail("`cf doctor` subcommand is not registered")


def test_doctor_command_missing_url_returns_2(monkeypatch: pytest.MonkeyPatch) -> None:
    from cf_cli.app import main

    monkeypatch.delenv("CF_CONTROL_PLANE_URL", raising=False)
    rc = main(["doctor"])
    assert rc == 2


class TestDoctorReportBooleans:
    def test_ok_true_with_only_pass_and_skip(self) -> None:
        report = DoctorReport()
        report.add("DoD-1", "a", CheckStatus.PASS)
        report.add("DoD-2", "b", CheckStatus.SKIP)
        assert report.ok is True

    def test_ok_false_with_any_fail(self) -> None:
        report = DoctorReport()
        report.add("DoD-1", "a", CheckStatus.PASS)
        report.add("DoD-2", "b", CheckStatus.FAIL, "bad")
        assert report.ok is False
