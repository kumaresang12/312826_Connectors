"""Package-level sanity checks: ADR-0001 and ADR-0006 leave a visible mark."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ADR_DIR = REPO_ROOT / "docs" / "adr"


def test_all_phase0_adrs_present() -> None:
    expected = {
        "0001-python-only-stack.md",
        "0002-four-plane-architecture.md",
        "0003-at-least-once-default.md",
        "0004-canonical-runtime-contract.md",
        "0005-package-format-wheel.md",
        "0006-sigstore-signing.md",
    }
    actual = {p.name for p in ADR_DIR.glob("*.md")} - {"README.md"}
    assert expected <= actual, f"Missing ADRs: {expected - actual}"


def test_delivery_semantics_matrix_present() -> None:
    assert (REPO_ROOT / "docs" / "delivery-semantics.md").is_file()


def test_security_model_present() -> None:
    assert (REPO_ROOT / "docs" / "security-model.md").is_file()


def test_runtime_proto_present() -> None:
    proto = (
        REPO_ROOT
        / "libs"
        / "cf-proto"
        / "proto"
        / "connectors"
        / "runtime"
        / "v1"
        / "runtime.proto"
    )
    assert proto.is_file()
    body = proto.read_text()
    # Cheap contract-shape guard: the three RPCs the runtime plane will
    # implement in Phase 2 must already be declared in v1.
    for rpc in ("rpc Execute(", "rpc Health(", "rpc Describe("):
        assert rpc in body, f"runtime.proto missing {rpc!r}"
