"""``cf doctor`` \u2014 verify a live control plane against the v1.0 DoD.

The Phase 16 spec adds this command as the "single command an operator
can run to prove the deployed control plane still satisfies the v1.0
DoD" (\u00a76 clauses 1\u20136). Each check maps to one clause; the command
prints a table (or JSON) and exits non-zero on any failure.

Design goals:

- **Testable in-process**: every check takes an ``httpx.AsyncClient``
  instance so tests can drive it against a FastAPI app via
  ``ASGITransport``. The CLI entry point builds a real client from
  ``--control-plane`` / ``$CF_CONTROL_PLANE_URL`` and delegates.
- **Degrades gracefully**: an unreachable endpoint yields a ``FAIL``,
  not a stack trace. A 404 on a not-yet-shipped endpoint yields
  ``SKIP`` when the check is optional.
- **Deterministic output**: text or JSON, no ANSI colours by default.

The command is import-side-effect free \u2014 importing this module does
not open any sockets.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

# httpx is a hard dep of the CLI's HTTP surface (already used by
# ``tools/publish_connector.py``). We import it lazily so importing
# this module does not fail in an environment without httpx.


class CheckStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    SKIP = "SKIP"


@dataclass(frozen=True)
class CheckResult:
    """One row in the DoD table."""

    clause: str
    check: str
    status: CheckStatus
    detail: str = ""


@dataclass
class DoctorReport:
    """Aggregate view over a run of ``cf doctor``."""

    results: list[CheckResult] = field(default_factory=list)

    def add(
        self, clause: str, check: str, status: CheckStatus, detail: str = ""
    ) -> None:
        self.results.append(
            CheckResult(clause=clause, check=check, status=status, detail=detail)
        )

    @property
    def ok(self) -> bool:
        return all(r.status is not CheckStatus.FAIL for r in self.results)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "results": [
                {
                    "clause": r.clause,
                    "check": r.check,
                    "status": r.status.value,
                    "detail": r.detail,
                }
                for r in self.results
            ],
        }

    def as_text(self) -> str:
        # Simple aligned table. No colour \u2014 stdout may not be a TTY.
        widths = [
            max(6, max(len(r.clause) for r in self.results) if self.results else 6),
            max(20, max(len(r.check) for r in self.results) if self.results else 20),
            4,
        ]
        lines = []
        header = f"{'CLAUSE':<{widths[0]}}  {'CHECK':<{widths[1]}}  STATUS  DETAIL"
        lines.append(header)
        lines.append("-" * len(header))
        for r in self.results:
            lines.append(
                f"{r.clause:<{widths[0]}}  {r.check:<{widths[1]}}  "
                f"{r.status.value:<6}  {r.detail}"
            )
        lines.append("")
        lines.append(f"overall: {'OK' if self.ok else 'FAIL'}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


REQUIRED_GOVERNANCE_FIELDS = ("classification", "blast_radius", "gate", "wave_target")
REQUIRED_METRICS_SUBSTRINGS = (
    "cf_graduation_state_total",
    "cf_wheel_gate_rejections_total",
)


async def run_checks(
    client: Any,
    *,
    runtime_client: Any | None = None,
) -> DoctorReport:
    """Run every DoD check against ``client``.

    ``client`` must be an ``httpx.AsyncClient`` (or equivalent) already
    scoped to the control-plane base URL.
    """
    report = DoctorReport()

    await _check_healthz(client, report)
    await _check_readyz(client, report)
    await _check_metrics(client, report)
    packages = await _check_packages_listed(client, report)
    if packages is not None:
        await _check_capability_governance_fields(packages, report)
        await _check_graduation_latest_reachable(client, packages, report)
    if runtime_client is not None:
        await _check_runtime_debug_dod(runtime_client, report)

    return report


async def _get(client: Any, path: str) -> tuple[int, str]:
    """Return (status_code, text). Never raises."""
    try:
        resp = await client.get(path)
        return resp.status_code, resp.text
    except Exception as exc:  # pragma: no cover - error surface
        return 0, f"transport error: {exc!r}"


async def _check_healthz(client: Any, report: DoctorReport) -> None:
    code, _ = await _get(client, "/healthz")
    if code == 200:
        report.add("DoD-1", "/healthz returns 200", CheckStatus.PASS)
    else:
        report.add(
            "DoD-1",
            "/healthz returns 200",
            CheckStatus.FAIL,
            f"got status {code}",
        )


async def _check_readyz(client: Any, report: DoctorReport) -> None:
    code, _ = await _get(client, "/readyz")
    if code == 200:
        report.add("DoD-1", "/readyz returns 200", CheckStatus.PASS)
    else:
        report.add(
            "DoD-1",
            "/readyz returns 200",
            CheckStatus.FAIL,
            f"got status {code}",
        )


async def _check_metrics(client: Any, report: DoctorReport) -> None:
    code, body = await _get(client, "/metrics")
    if code != 200:
        report.add(
            "DoD-5",
            "/metrics exports SLI series",
            CheckStatus.FAIL,
            f"status {code}",
        )
        return
    missing = [m for m in REQUIRED_METRICS_SUBSTRINGS if m not in body]
    if not missing:
        report.add(
            "DoD-5",
            "/metrics exports SLI series",
            CheckStatus.PASS,
            f"found {len(REQUIRED_METRICS_SUBSTRINGS)} required series",
        )
    else:
        # The graduation counter is only emitted after the first
        # graduation write, so a fresh deployment can legitimately miss
        # it. We report SKIP with the detail rather than FAIL to keep
        # ``cf doctor`` honest.
        if missing == ["cf_graduation_state_total"]:
            report.add(
                "DoD-5",
                "/metrics exports SLI series",
                CheckStatus.SKIP,
                (
                    "cf_graduation_state_total not emitted yet "
                    "(no graduations recorded on this instance)"
                ),
            )
        else:
            report.add(
                "DoD-5",
                "/metrics exports SLI series",
                CheckStatus.FAIL,
                f"missing: {missing}",
            )


async def _check_packages_listed(
    client: Any, report: DoctorReport
) -> list[dict[str, Any]] | None:
    code, body = await _get(client, "/v1/packages")
    if code != 200:
        report.add(
            "DoD-2",
            "/v1/packages returns 200",
            CheckStatus.FAIL,
            f"status {code}",
        )
        return None
    try:
        packages = json.loads(body)
    except json.JSONDecodeError as exc:
        report.add(
            "DoD-2",
            "/v1/packages returns JSON",
            CheckStatus.FAIL,
            f"decode error: {exc}",
        )
        return None
    if not isinstance(packages, list):
        report.add(
            "DoD-2",
            "/v1/packages returns a list",
            CheckStatus.FAIL,
            f"got {type(packages).__name__}",
        )
        return None
    if not packages:
        # A fresh deployment with no packages published is a valid
        # state; skip governance / graduation checks that depend on it.
        report.add(
            "DoD-2",
            "at least one package registered",
            CheckStatus.SKIP,
            "no packages listed yet",
        )
        return []
    report.add(
        "DoD-2",
        "at least one package registered",
        CheckStatus.PASS,
        f"{len(packages)} package(s)",
    )
    return packages


async def _check_capability_governance_fields(
    packages: list[dict[str, Any]], report: DoctorReport
) -> None:
    if not packages:
        return
    total = 0
    missing_by_pkg: dict[str, list[str]] = {}
    for pkg in packages:
        for cap in pkg.get("capabilities", []) or []:
            total += 1
            missing = [f for f in REQUIRED_GOVERNANCE_FIELDS if f not in cap]
            if missing:
                missing_by_pkg.setdefault(pkg.get("name", "?"), []).extend(missing)
    if total == 0:
        report.add(
            "DoD-6",
            "capabilities declare governance fields",
            CheckStatus.SKIP,
            "no capabilities listed",
        )
        return
    if not missing_by_pkg:
        report.add(
            "DoD-6",
            "capabilities declare governance fields",
            CheckStatus.PASS,
            f"{total} capability(ies) all declare {REQUIRED_GOVERNANCE_FIELDS}",
        )
    else:
        report.add(
            "DoD-6",
            "capabilities declare governance fields",
            CheckStatus.FAIL,
            f"missing on: {sorted(missing_by_pkg)}",
        )


async def _check_graduation_latest_reachable(
    client: Any, packages: list[dict[str, Any]], report: DoctorReport
) -> None:
    if not packages:
        return
    # Pick the first (package, capability) pair we can find and probe
    # the endpoint. A 200 or 404 both count as "reachable"; a 5xx or
    # transport error fails.
    for pkg in packages:
        pkg_name = pkg.get("name")
        for cap in pkg.get("capabilities", []) or []:
            cap_name = cap.get("name")
            if pkg_name and cap_name:
                path = f"/v1/graduation/{pkg_name}/{cap_name}/latest"
                code, _ = await _get(client, path)
                if code in (200, 404):
                    report.add(
                        "DoD-6",
                        "graduation endpoint reachable",
                        CheckStatus.PASS,
                        f"{path} -> {code}",
                    )
                    return
                report.add(
                    "DoD-6",
                    "graduation endpoint reachable",
                    CheckStatus.FAIL,
                    f"{path} -> {code}",
                )
                return
    report.add(
        "DoD-6",
        "graduation endpoint reachable",
        CheckStatus.SKIP,
        "no (package, capability) pair to probe",
    )


async def _check_runtime_debug_dod(client: Any, report: DoctorReport) -> None:
    """Optional companion probe against a runtime-worker /debug/dod."""
    code, _ = await _get(client, "/debug/dod")
    if code == 200:
        report.add(
            "DoD-2",
            "runtime /debug/dod reachable",
            CheckStatus.PASS,
        )
    elif code == 404:
        report.add(
            "DoD-2",
            "runtime /debug/dod reachable",
            CheckStatus.SKIP,
            "runtime does not expose /debug/dod",
        )
    else:
        report.add(
            "DoD-2",
            "runtime /debug/dod reachable",
            CheckStatus.FAIL,
            f"status {code}",
        )


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------


def add_doctor_subparser(subparsers: Any) -> None:
    p = subparsers.add_parser(
        "doctor",
        help="Verify a live control plane against the v1.0 DoD.",
        description=(
            "Probe a running control-plane API and print a table of "
            "\u00a76 Definition-of-Done clauses with per-clause pass/fail. "
            "Exits 0 on all-pass (SKIPs are non-fatal), 1 on any FAIL."
        ),
    )
    p.add_argument(
        "--control-plane",
        default=os.environ.get("CF_CONTROL_PLANE_URL"),
        help=(
            "Base URL of the control-plane API. Defaults to "
            "$CF_CONTROL_PLANE_URL."
        ),
    )
    p.add_argument(
        "--runtime",
        default=os.environ.get("CF_RUNTIME_URL"),
        help=(
            "Optional runtime-worker base URL. When set, /debug/dod is "
            "probed for the runtime-side DoD checks."
        ),
    )
    p.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="Per-request timeout in seconds (default: 5).",
    )


def doctor_command(args: argparse.Namespace) -> int:
    if not args.control_plane:
        print(
            "cf doctor: --control-plane is required (or set $CF_CONTROL_PLANE_URL)",
            file=sys.stderr,
        )
        return 2

    try:
        import httpx  # noqa: PLC0415
    except ImportError:
        print(
            "cf doctor: httpx is required; install with `uv sync --extra http`",
            file=sys.stderr,
        )
        return 1

    async def _run() -> DoctorReport:
        async with httpx.AsyncClient(
            base_url=args.control_plane, timeout=args.timeout
        ) as cp_client:
            rt_client_cm: Any = None
            if args.runtime:
                rt_client_cm = httpx.AsyncClient(
                    base_url=args.runtime, timeout=args.timeout
                )
                await rt_client_cm.__aenter__()
            try:
                return await run_checks(
                    cp_client,
                    runtime_client=rt_client_cm,
                )
            finally:
                if rt_client_cm is not None:
                    await rt_client_cm.__aexit__(None, None, None)

    report = asyncio.run(_run())
    if args.format == "json":
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(report.as_text())
    return 0 if report.ok else 1


__all__ = [
    "CheckResult",
    "CheckStatus",
    "DoctorReport",
    "add_doctor_subparser",
    "doctor_command",
    "run_checks",
]
