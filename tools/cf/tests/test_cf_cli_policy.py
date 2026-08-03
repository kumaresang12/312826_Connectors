"""Tests for `cf policy sync`."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest
from cf_cli.policy import add_policy_subparser, policy_command

_REPO_ROOT = Path(__file__).resolve().parents[3]
_OPA_DIR = _REPO_ROOT / "deploy" / "policy" / "opa"
_FGA_MODEL = _REPO_ROOT / "deploy" / "policy" / "openfga" / "model.fga"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="command")
    add_policy_subparser(sub)
    return p


def _args(**extra: object) -> argparse.Namespace:
    parser = _parser()
    ns = parser.parse_args(
        [
            "policy",
            "sync",
            "--opa-dir",
            str(extra.get("opa_dir", _OPA_DIR)),
            "--fga-model",
            str(extra.get("fga_model", _FGA_MODEL)),
        ]
    )
    return ns


def test_sync_lists_bundles_and_model(capsys: pytest.CaptureFixture[str]) -> None:
    rc = policy_command(_args())
    assert rc == 0
    out = capsys.readouterr().out
    assert "5 OPA bundle(s) loaded" in out
    assert "_global/sod" in out
    assert "OpenFGA model" in out
    # All four reference-model types are listed.
    for name in ("caller", "tenant", "connector", "tool"):
        assert f"- {name}" in out


def test_sync_missing_opa_dir_is_noop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty_dir = tmp_path / "nowhere"
    rc = policy_command(_args(opa_dir=empty_dir))
    assert rc == 0
    out = capsys.readouterr().out
    assert "not found; skipping OPA bundles" in out


def test_sync_bad_fga_file_returns_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.fga"
    bad.write_text("this is not a valid fga model", encoding="utf-8")
    rc = policy_command(_args(fga_model=bad))
    assert rc == 1
    err = capsys.readouterr().err
    assert "failed to parse" in err


def test_sync_requires_store_id_when_api_url_supplied(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = _parser()
    ns = parser.parse_args(
        [
            "policy",
            "sync",
            "--opa-dir",
            str(_OPA_DIR),
            "--fga-model",
            str(_FGA_MODEL),
            "--openfga-api-url",
            "http://openfga.example",
            "--apply",
        ]
    )
    rc = policy_command(ns)
    assert rc == 1
    err = capsys.readouterr().err
    assert "--openfga-store-id" in err
