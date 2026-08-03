"""Tests for the ``cf run --local`` subcommand and its wiring extractor."""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
from cf_cli.app import main
from cf_cli.local import HarnessError, load_wiring


REPO_ROOT = Path(__file__).resolve().parents[3]
COMPOSE_PATH = REPO_ROOT / "deploy" / "local" / "docker-compose.yaml"


# ---------------------------------------------------------------------------
# load_wiring
# ---------------------------------------------------------------------------


class TestLoadWiring:
    def test_reads_shipped_compose(self) -> None:
        wiring = load_wiring(COMPOSE_PATH)
        assert wiring.postgres_dsn.startswith("postgresql://cf:cf@localhost:5432/cf")
        assert wiring.kafka_bootstrap == "localhost:9092"
        assert wiring.vault_addr == "http://localhost:8200"
        assert wiring.vault_token == "cf-dev-token"
        assert wiring.otlp_endpoint == "http://localhost:4318"
        assert wiring.jaeger_ui == "http://localhost:16686"

    def test_missing_file_raises(self, tmp_path: Path) -> None:
        with pytest.raises(HarnessError, match="not found"):
            load_wiring(tmp_path / "nope.yaml")

    def test_malformed_file_raises(self, tmp_path: Path) -> None:
        bad = tmp_path / "compose.yaml"
        bad.write_text("just: a string\n")  # no `services:` key
        with pytest.raises(HarnessError, match="not a valid compose file"):
            load_wiring(bad)

    def test_missing_service_raises(self, tmp_path: Path) -> None:
        bad = tmp_path / "compose.yaml"
        bad.write_text(
            "version: '3.9'\n"
            "services:\n"
            "  postgres: {image: postgres}\n"
            "  kafka: {image: kafka}\n"
            "  vault: {image: vault}\n"
            # no jaeger
        )
        with pytest.raises(HarnessError, match="jaeger"):
            load_wiring(bad)

    def test_as_env_shape(self) -> None:
        env = load_wiring(COMPOSE_PATH).as_env()
        assert set(env) == {
            "CF_RUNTIME_POSTGRES_DSN",
            "CF_RUNTIME_KAFKA_BOOTSTRAP",
            "CF_RUNTIME_VAULT_ADDR",
            "CF_RUNTIME_VAULT_TOKEN",
            "CF_RUNTIME_OTLP_ENDPOINT",
        }


# ---------------------------------------------------------------------------
# cf run integration through main()
# ---------------------------------------------------------------------------


class TestRunCommand:
    def test_dry_run_prints_wiring_and_exits_ok(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rc = main([
            "run", "--local", "--dry-run",
            "--compose-file", str(COMPOSE_PATH),
            "--connector", "postgres-cdc",
            "--capability", "stream_changes",
        ])
        out = capsys.readouterr().out
        assert rc == 0
        assert "postgres-cdc" in out
        assert "CF_RUNTIME_KAFKA_BOOTSTRAP=localhost:9092" in out
        assert "Jaeger UI: http://localhost:16686" in out
        assert "not starting containers" in out

    def test_run_without_local_flag_is_usage_error(self) -> None:
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = main(["run"])
        assert rc == 2
        assert "--local" in buf.getvalue()

    def test_run_missing_compose_returns_error(self, tmp_path: Path) -> None:
        buf = io.StringIO()
        with redirect_stderr(buf):
            rc = main([
                "run", "--local", "--dry-run",
                "--compose-file", str(tmp_path / "nope.yaml"),
            ])
        assert rc == 1
        assert "not found" in buf.getvalue()

    def test_run_non_dry_without_docker_is_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Force ``docker`` off PATH so the non-dry path fails fast.
        monkeypatch.setattr("shutil.which", lambda _name: None)
        buf_out = io.StringIO()
        buf_err = io.StringIO()
        with redirect_stdout(buf_out), redirect_stderr(buf_err):
            rc = main([
                "run", "--local",
                "--compose-file", str(COMPOSE_PATH),
            ])
        assert rc == 1
        assert "docker" in buf_err.getvalue()
