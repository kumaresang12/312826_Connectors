"""Tests for the ``cf`` argparse app."""

from __future__ import annotations

import io
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
from cf_cli.app import EXIT_ERROR, EXIT_OK, EXIT_USAGE, main


class TestNew:
    def test_list_templates(self, capsys: pytest.CaptureFixture[str]) -> None:
        rc = main(["new", "--list-templates"])
        out = capsys.readouterr().out
        assert rc == EXIT_OK
        for name in ("rest-pull", "rest-webhook", "db-cdc", "sftp-batch", "kafka-stream"):
            assert name in out

    def test_requires_target_without_list_flag(self) -> None:
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = main(["new", "--template", "rest-pull"])
        assert rc == EXIT_USAGE
        assert "TARGET is required" in buf.getvalue()

    def test_requires_template_or_openapi(self, tmp_path: Path) -> None:
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = main(["new", str(tmp_path / "out")])
        assert rc == EXIT_USAGE
        assert "--template" in buf.getvalue()

    def test_unknown_template(self, tmp_path: Path) -> None:
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = main([
                "new", str(tmp_path / "out"),
                "--template", "nope",
            ])
        assert rc == EXIT_ERROR
        assert "unknown template" in buf.getvalue()

    def test_happy_path_renders(self, tmp_path: Path) -> None:
        target = tmp_path / "acme-crm"
        rc = main([
            "new", str(target),
            "--template", "rest-pull",
            "--var", "connector_slug=acme-crm",
            "--var", "package_module=cf_connector_acme_crm",
            "--var", "package_class=AcmeCrmConnector",
        ])
        assert rc == EXIT_OK
        assert (target / "pyproject.toml").is_file()
        assert (target / "src" / "cf_connector_acme_crm" / "connector.py").is_file()

    def test_from_openapi_seeds_variables(self, tmp_path: Path) -> None:
        spec = tmp_path / "spec.json"
        spec.write_text(
            '{"openapi":"3.0.0","info":{"title":"Acme CRM","version":"2.3.4"},'
            '"servers":[{"url":"https://api.acme.example"}],"paths":{}}'
        )
        target = tmp_path / "out"
        rc = main(["new", str(target), "--from-openapi", str(spec)])
        assert rc == EXIT_OK
        # The rest-pull template is implied.
        connector = target / "src" / "cf_connector_acme-crm" / "connector.py"
        # NB: package_module is slug-with-dashes-replaced; assert on the
        # actual materialised path.
        module_dir = next((target / "src").iterdir())
        rendered = (module_dir / "connector.py").read_text()
        assert "Acme CRM" in rendered
        assert "https://api.acme.example" in rendered
        # Version bumped through from the spec.
        assert "2.3.4" in rendered


class TestValidate:
    def test_validate_finds_installed_plugin(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # postgres-cdc is installed editable in this workspace.
        rc = main(["validate", "--entry-point", "postgres-cdc"])
        out = capsys.readouterr().out
        assert rc == EXIT_OK, out
        assert "postgres-cdc: OK" in out

    def test_validate_unknown_entry_point(self) -> None:
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = main(["validate", "--entry-point", "definitely-not-installed"])
        assert rc == EXIT_ERROR
        assert "no plugin named" in buf.getvalue()

    def test_validate_requires_pick_when_multiple(self) -> None:
        # Multiple plugins are installed (salesforce-orders + postgres-cdc)
        # so calling validate without --entry-point must be a usage error.
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = main(["validate"])
        assert rc == EXIT_USAGE
        assert "multiple plugins" in buf.getvalue()


class TestTest:
    def test_test_reports_missing_tests_dir(self, tmp_path: Path) -> None:
        # tmp_path has no ``tests/`` subdirectory.
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = main(["test", "--package-dir", str(tmp_path)])
        assert rc == EXIT_ERROR
        assert "no tests/" in buf.getvalue()

    def test_test_runs_pytest_on_a_scaffolded_connector(
        self, tmp_path: Path
    ) -> None:
        # Scaffold a rest-pull connector and let ``cf test`` run its smoke tests.
        target = tmp_path / "sample"
        rc_new = main([
            "new", str(target),
            "--template", "rest-pull",
        ])
        assert rc_new == EXIT_OK

        # The scaffolded connector isn't installed, so its test file's
        # ``from cf_connector_...`` import wouldn't resolve. But ``cf test``
        # just shells out to pytest — we don't need those tests to pass to
        # verify the CLI *invokes* pytest correctly. Instead, plant a trivial
        # test file and confirm ``cf test`` picks it up with exit code 0.
        (target / "tests").mkdir(exist_ok=True)
        (target / "tests" / "test_ok.py").write_text(
            "def test_ok():\n    assert True\n"
        )
        # Delete the smoke test that would fail on the missing import.
        for p in (target / "tests").glob("test_smoke*.py"):
            p.unlink()

        rc = main(["test", "--package-dir", str(target)])
        assert rc == 0


class TestBuildParser:
    def test_help_does_not_crash(self) -> None:
        # argparse exits 0 for --help via SystemExit; catch it.
        with pytest.raises(SystemExit) as excinfo:
            main(["--help"])
        assert excinfo.value.code == 0

    def test_unknown_command_exits_usage(self) -> None:
        with pytest.raises(SystemExit):
            main(["not-a-command"])
