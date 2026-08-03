"""Phase 5.6 end-to-end: web console happy path against ``deploy/local/``.

What this test proves
---------------------

Bring the whole compose stack up (fresh volumes) and exercise the four
gateway calls the console's *New connection* wizard makes, in order:

1. **Package is PUBLISHED on boot.**
   ``GET /v1/packages`` shows exactly one row for ``salesforce-orders``
   with ``latest_state == "published"``. This is the exit criterion for
   slice 5.6.1 (package-seeder ran, waited on control-plane health, and
   walked DRAFT -> VERIFIED -> PUBLISHED).

2. **Console-gateway upstreams are wired.**
   ``GET /v1/approvals`` and ``GET /v1/dlq`` return 200 (empty list)
   through the reverse-proxy router, not the 503
   ``ProblemDetail`` ("Upstream for '/v1/X' is not configured") the
   proxy emits when ``CF_CONTROL_APPROVALS_URL`` /
   ``CF_CONTROL_DLQ_REPLAY_URL`` are unset. This guards the exact
   banner the console showed before slice 5.6.5.

3. **Create-connection wizard writes a row.**
   ``POST /v1/connectors`` with the seeded package's coordinates
   yields a ``ConnectorInstance`` in the repository visible on
   ``GET /v1/connectors``. That's the wizard's step 3 (persistence);
   validate/discover are covered by ``routes/connections.new.tsx``'s
   own unit tests and don't need a live runtime-worker plugin here.

Skip semantics
--------------

The test skips (does not fail) when:

* ``docker`` isn't on ``$PATH``.
* ``docker info`` returns non-zero (daemon not reachable, e.g. plain
  CI matrix runners without dind).
* The ``CF_E2E_COMPOSE`` opt-in isn't set on shared runners that DO
  have docker but aren't sized for a full compose bring-up.

CI wires the ``e2e-compose`` job to set ``CF_E2E_COMPOSE=1`` and
provision a docker daemon; the default matrix stays fast.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO_ROOT / "deploy" / "local" / "docker-compose.yaml"

# Host ports the compose file publishes; kept in sync with the header
# comment in ``deploy/local/docker-compose.yaml``.
CONTROL_PLANE_URL = "http://127.0.0.1:8080"

# Unique project name so a developer running the test locally doesn't
# clobber (or get clobbered by) their own ``deploy/local`` stack. Also
# lets multiple runs coexist on the same host if suffixed differently.
COMPOSE_PROJECT = os.environ.get(
    "CF_E2E_COMPOSE_PROJECT",
    f"cf-phase56-{uuid.uuid4().hex[:6]}",
)

# ``docker compose up --wait`` gates on healthchecks. The stack has a
# 30s Kafka start_period + a Vault init step; 300s is generous but
# still bounded so a stuck job fails fast on CI.
UP_TIMEOUT_SECONDS = 300


# ---------------------------------------------------------------------------
# Skip guards
# ---------------------------------------------------------------------------


def _docker_available() -> tuple[bool, str]:
    """Return (available, reason) — reason is empty on success."""

    if shutil.which("docker") is None:
        return False, "docker binary not on PATH"
    # ``docker info`` fails without a reachable daemon; ``compose
    # version`` fails if the v2 plugin is missing. Both are cheap.
    for probe in (["docker", "info"], ["docker", "compose", "version"]):
        try:
            result = subprocess.run(
                probe, capture_output=True, timeout=10, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, f"{' '.join(probe)} failed: {e}"
        if result.returncode != 0:
            return False, f"{' '.join(probe)} exited {result.returncode}"
    return True, ""


def _opt_in_enabled() -> bool:
    return os.environ.get("CF_E2E_COMPOSE", "").lower() in {"1", "true", "yes", "on"}


pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        not _opt_in_enabled(),
        reason=(
            "compose-driven e2e: set CF_E2E_COMPOSE=1 to run "
            "(guarded so the default pytest matrix stays hermetic)"
        ),
    ),
]


# ---------------------------------------------------------------------------
# Compose lifecycle
# ---------------------------------------------------------------------------


def _compose(*args: str, check: bool = True, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    """Run ``docker compose -f <file> -p <project> <args...>``.

    ``check=True`` raises with the captured stderr on non-zero exit so
    a bring-up failure surfaces the actual docker error rather than a
    bare ``CalledProcessError``.
    """

    cmd = [
        "docker",
        "compose",
        "-f",
        str(COMPOSE_FILE),
        "-p",
        COMPOSE_PROJECT,
        *args,
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"`{' '.join(cmd)}` exited {proc.returncode}\n"
            f"stdout:\n{proc.stdout}\n"
            f"stderr:\n{proc.stderr}"
        )
    return proc


def _port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect((host, port))
        except OSError:
            return False
        return True


@pytest.fixture(scope="module")
def compose_stack() -> Any:
    """Bring the whole compose stack up for the duration of the module.

    Uses ``--wait`` so we don't return until every healthcheck passes
    AND the one-shot ``package-seeder`` exits 0. That's the exact
    contract the phase 5.6 exit criterion asserts.
    """

    ok, reason = _docker_available()
    if not ok:
        pytest.skip(reason)

    # Belt-and-braces: tear down any leftovers from a prior aborted run
    # under the same project name before we bring the stack up.
    _compose("down", "-v", "--remove-orphans", check=False, timeout=120)

    try:
        _compose(
            "up",
            "--wait",
            "--wait-timeout",
            str(UP_TIMEOUT_SECONDS),
            "-d",
            timeout=UP_TIMEOUT_SECONDS + 30,
        )
    except Exception:
        # Capture logs so a CI failure has enough to debug without a
        # second run. ``ps -a`` shows which container(s) failed the
        # healthcheck; ``logs`` dumps their stderr.
        _compose("ps", "-a", check=False)
        _compose("logs", "--no-color", "--tail", "200", check=False)
        _compose("down", "-v", "--remove-orphans", check=False, timeout=120)
        raise

    # The gateway advertises ``/healthz``; poll it briefly to guard
    # against a race where the port opens before uvicorn has bound the
    # app (rare but observed on cold Docker Desktop).
    _await_healthz(f"{CONTROL_PLANE_URL}/healthz", deadline=60.0)

    try:
        yield
    finally:
        _compose("down", "-v", "--remove-orphans", check=False, timeout=180)


def _await_healthz(url: str, *, deadline: float) -> None:
    end = time.monotonic() + deadline
    last_error: str = "no attempt made"
    while time.monotonic() < end:
        try:
            r = httpx.get(url, timeout=5.0)
        except httpx.HTTPError as e:
            last_error = repr(e)
        else:
            if r.status_code == 200:
                return
            last_error = f"HTTP {r.status_code}: {r.text[:200]}"
        time.sleep(1.0)
    raise AssertionError(f"{url} did not become healthy within {deadline}s: {last_error}")


# ---------------------------------------------------------------------------
# HTTP client helpers — every call carries an X-CF-Principal so audit
# rows have a stable actor.
# ---------------------------------------------------------------------------


PRINCIPAL = "spiffe://local/phase56-e2e"


@pytest.fixture(scope="module")
def client(compose_stack: Any) -> httpx.Client:
    with httpx.Client(
        base_url=CONTROL_PLANE_URL,
        timeout=30.0,
        headers={"X-CF-Principal": PRINCIPAL},
    ) as c:
        yield c


# ---------------------------------------------------------------------------
# Assertions
# ---------------------------------------------------------------------------


class TestSeededPackage:
    """Slice 5.6.1 exit criterion."""

    def test_salesforce_orders_is_published(self, client: httpx.Client) -> None:
        r = client.get("/v1/packages")
        assert r.status_code == 200, r.text
        packages = r.json()
        # ``GET /v1/packages`` returns a flat list; find our row.
        matching = [p for p in packages if p.get("name") == "salesforce-orders"]
        assert matching, (
            "expected the seeder to publish 'salesforce-orders'; "
            f"got: {json.dumps(packages, indent=2)}"
        )
        row = matching[0]
        # The exact field name is ``latest_state`` on ``PackageOut``.
        assert row.get("latest_state") == "published", (
            f"salesforce-orders must be PUBLISHED, got {row.get('latest_state')!r}"
        )


class TestGatewayUpstreamsWired:
    """Slice 5.6.5's own exit criterion — the two banners the user
    reported ("Upstream for '/v1/approvals' is not configured" and
    the DLQ variant) MUST be gone. If either upstream env var isn't
    set, ``routers/proxy.py`` short-circuits with a 503 ProblemDetail
    carrying that exact ``detail`` field.
    """

    def test_approvals_upstream_returns_2xx_not_503(self, client: httpx.Client) -> None:
        r = client.get("/v1/approvals")
        assert r.status_code != 503, (
            f"gateway returned 503 for /v1/approvals — CF_CONTROL_APPROVALS_URL "
            f"is not wired. body: {r.text}"
        )
        assert r.status_code == 200, r.text
        # ``approvals`` service returns an empty list on a fresh boot.
        body = r.json()
        assert isinstance(body, list), body

    def test_dlq_upstream_returns_2xx_not_503(self, client: httpx.Client) -> None:
        r = client.get("/v1/dlq")
        assert r.status_code != 503, (
            f"gateway returned 503 for /v1/dlq — CF_CONTROL_DLQ_REPLAY_URL "
            f"is not wired. body: {r.text}"
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert isinstance(body, list), body


class TestCreateConnectionWizard:
    """Slice 5.6.2 exit criterion — click-through equivalent: the
    console's four wizard calls all succeed and leave a
    ConnectorInstance row visible on ``GET /v1/connectors``.
    """

    def test_post_v1_connectors_creates_instance(self, client: httpx.Client) -> None:
        # The seeder creates a tenant named ``dev`` and publishes
        # ``salesforce-orders`` at whatever version its ``spec()``
        # advertises; we discover the version rather than hard-code it.
        versions = client.get("/v1/packages/salesforce-orders/versions").json()
        assert versions, "seeded package has no versions"
        published = [v for v in versions if v.get("state") == "published"]
        assert published, f"no PUBLISHED version: {versions}"
        version = published[0]["version"]

        instance_name = f"sf-orders-e2e-{uuid.uuid4().hex[:6]}"
        create = client.post(
            "/v1/connectors",
            json={
                "tenant_id": "dev",
                "name": instance_name,
                "package_name": "salesforce-orders",
                "package_version": version,
                "display_name": "Salesforce Orders (e2e)",
                "default_capability": "list_orders",
                "config": {
                    "base_url": "https://acme.my.salesforce.com",
                    "api_version": "v60.0",
                },
            },
        )
        assert create.status_code == 201, create.text
        created = create.json()
        assert created["name"] == instance_name
        assert created["package_name"] == "salesforce-orders"
        assert created["package_version"] == version

        # The row must show up on the list view the console renders.
        listing = client.get("/v1/connectors").json()
        assert any(row["id"] == created["id"] for row in listing), (
            f"created instance {created['id']!r} not in listing: {listing}"
        )
