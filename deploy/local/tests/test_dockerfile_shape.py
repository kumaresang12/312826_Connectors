"""Structural validation for ``deploy/local/services.Dockerfile``.

Runs on every PR so a regression to the shared image recipe is caught
in CI before anyone tries to build it. We can't run ``docker build``
in CI (no docker daemon), but the recipe's *shape* is a plain text
file we can parse.

Guards against:

* Missing SERVICE / MODULE / PORT build-args (the compose file relies
  on them to switch between services).
* Missing HEALTHCHECK that calls ``python -m ${CF_SERVICE_MODULE}
  --check`` — every runnable service in this workspace implements
  ``--check`` and the shared Dockerfile depends on it.
* Non-root final USER (safety invariant).
* Missing ``uv sync`` step (without which no service package is
  installed and every container exits 1 immediately).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

DOCKERFILE = (
    Path(__file__).resolve().parents[1] / "services.Dockerfile"
)


@pytest.fixture(scope="module")
def text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


class TestFilePresent:
    def test_dockerfile_exists(self) -> None:
        assert DOCKERFILE.is_file(), DOCKERFILE


class TestBuildArgs:
    @pytest.mark.parametrize("arg", ["SERVICE", "MODULE", "PORT"])
    def test_arg_declared(self, text: str, arg: str) -> None:
        # Match ``ARG <NAME>`` with or without a default.
        pattern = rf"^ARG\s+{arg}(=|\s|$)"
        assert re.search(pattern, text, re.MULTILINE), (
            f"expected ``ARG {arg}`` in {DOCKERFILE.name}"
        )


class TestHealthcheck:
    def test_healthcheck_declared(self, text: str) -> None:
        assert "HEALTHCHECK" in text, "shared Dockerfile must declare a HEALTHCHECK"

    def test_healthcheck_uses_check_flag(self, text: str) -> None:
        # We tolerate whitespace / line-continuations by collapsing.
        collapsed = re.sub(r"\s+", " ", text)
        assert "--check" in collapsed, (
            "HEALTHCHECK must invoke the service's ``--check`` mode"
        )
        assert "/workspace/.venv/bin/python -m ${CF_SERVICE_MODULE}" in collapsed, (
            "HEALTHCHECK must invoke the venv's python by absolute path "
            "to avoid PATH-shadowing regressions (see comment in the "
            "Dockerfile)"
        )


class TestSafetyInvariants:
    def test_non_root_user(self, text: str) -> None:
        # The final USER directive must not be ``root``.
        matches = re.findall(r"^USER\s+(\S+)", text, re.MULTILINE)
        assert matches, "shared Dockerfile must set a non-root USER"
        assert matches[-1] != "root", (
            f"final USER is {matches[-1]!r}; must be non-root"
        )

    def test_installs_workspace(self, text: str) -> None:
        assert "uv sync" in text, (
            "shared Dockerfile must run ``uv sync`` to install workspace "
            "packages"
        )

    def test_uv_sync_is_frozen(self, text: str) -> None:
        # ``--frozen`` pins resolution to the committed uv.lock so the
        # image is reproducible and can never drift silently.
        collapsed = re.sub(r"\s+", " ", text)
        assert "uv sync --frozen" in collapsed, (
            "uv sync must run with ``--frozen`` against the committed "
            "uv.lock so the image is reproducible"
        )

    def test_uv_sync_installs_dev_extra(self, text: str) -> None:
        # ``dev`` is the extra that pulls uvicorn, fastapi,
        # pydantic-settings, aiokafka, etc. into the venv.
        collapsed = re.sub(r"\s+", " ", text)
        assert "--extra dev" in collapsed, (
            "uv sync must include ``--extra dev`` so shared runtime "
            "deps (uvicorn, fastapi, aiokafka) land in the venv"
        )

    def test_uses_tini_entrypoint(self, text: str) -> None:
        # tini is what gives SIGTERM clean semantics for the Python
        # process. Regression here == painful shutdowns in prod.
        assert "tini" in text, "shared Dockerfile must use tini as PID 1"
        assert 'ENTRYPOINT ["/usr/bin/tini"' in text, (
            "ENTRYPOINT must be tini"
        )


class TestCmdShape:
    def test_default_cmd_runs_service_module(self, text: str) -> None:
        collapsed = re.sub(r"\s+", " ", text)
        # The default CMD honours the CF_SERVICE_MODULE + CF_SERVICE_PORT
        # env pair set from the SERVICE / MODULE / PORT build-args.
        assert '"exec /workspace/.venv/bin/python -m ${CF_SERVICE_MODULE}' in collapsed, (
            "default CMD must launch the configured service module via "
            "the venv's python by absolute path, and use ``exec`` so "
            "tini's SIGTERM reaches it directly"
        )
        assert "${CF_SERVICE_PORT}" in collapsed, (
            "default CMD must forward CF_SERVICE_PORT to the service"
        )
