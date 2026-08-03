"""Unit tests for `control_plane_api.wheel` (filename + manifest checks).

Tests serialise `connector.yaml` payloads as JSON (a strict subset of
YAML) so PyYAML isn't required in the test venv; the wheel parser
accepts both formats.
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

import pytest
from control_plane_api.wheel import (
    InvalidWheelError,
    ManifestMismatchError,
    assert_manifest_consistent,
    extract_connector_manifest,
    parse_wheel_filename,
)


class TestParseWheelFilename:
    def test_simple(self) -> None:
        r = parse_wheel_filename("acme_crm-1.2.3-py3-none-any.whl")
        assert r.distribution == "acme-crm"  # PEP 503 normalised
        assert r.version == "1.2.3"

    def test_dashed_name_normalises(self) -> None:
        r = parse_wheel_filename("Acme.CRM-1.0.0-py3-none-any.whl")
        assert r.distribution == "acme-crm"

    def test_with_build_tag(self) -> None:
        r = parse_wheel_filename("acme_crm-1.2.3-42-py3-none-any.whl")
        assert r.version == "1.2.3"

    @pytest.mark.parametrize(
        "bad",
        [
            "not-a-wheel.zip",
            "acme_crm-1.0.0.whl",  # missing tags
            "acme_crm.whl",
            "acme_crm-not.a.version-py3-none-any.whl",
        ],
    )
    def test_bad_shapes(self, bad: str) -> None:
        with pytest.raises(InvalidWheelError):
            parse_wheel_filename(bad)


class TestExtractConnectorManifest:
    def _wheel(self, files: dict[str, bytes]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data in files.items():
                zf.writestr(name, data)
        return buf.getvalue()

    def test_reads_root_connector_yaml(self, sample_manifest_factory: Any) -> None:
        m = sample_manifest_factory()
        wheel = self._wheel(
            {"connector.yaml": json.dumps(m.model_dump(mode="json")).encode()}
        )
        out = extract_connector_manifest(wheel)
        assert out.name == m.name
        assert out.version == m.version

    def test_prefers_shallowest_match(self, sample_manifest_factory: Any) -> None:
        shallow = sample_manifest_factory(version="1.0.0")
        deep = sample_manifest_factory(version="9.9.9")
        wheel = self._wheel(
            {
                "connector.yaml": json.dumps(shallow.model_dump(mode="json")).encode(),
                "nested/connector.yaml": json.dumps(deep.model_dump(mode="json")).encode(),
            }
        )
        out = extract_connector_manifest(wheel)
        assert out.version == "1.0.0"

    def test_missing_manifest_raises(self) -> None:
        wheel = self._wheel({"README.md": b"hello"})
        with pytest.raises(InvalidWheelError, match="connector.yaml"):
            extract_connector_manifest(wheel)

    def test_bad_zip_raises(self) -> None:
        with pytest.raises(InvalidWheelError, match="valid zip archive"):
            extract_connector_manifest(b"not-a-zip")

    def test_bad_content_raises(self) -> None:
        wheel = self._wheel({"connector.yaml": b"::: not: json: ["})
        with pytest.raises(InvalidWheelError):
            extract_connector_manifest(wheel)

    def test_invalid_manifest_raises(self) -> None:
        wheel = self._wheel(
            {"connector.yaml": json.dumps({"name": "x"}).encode()}
        )
        with pytest.raises(InvalidWheelError, match="did not validate"):
            extract_connector_manifest(wheel)


class TestAssertManifestConsistent:
    def test_all_agree(self, sample_manifest_factory: Any) -> None:
        m = sample_manifest_factory()
        fn = parse_wheel_filename(
            f"{m.name.replace('-', '_')}-{m.version}-py3-none-any.whl"
        )
        assert_manifest_consistent(filename=fn, declared=m, bundled=m)

    def test_filename_disagrees(self, sample_manifest_factory: Any) -> None:
        m = sample_manifest_factory(name="acme-crm")
        fn = parse_wheel_filename("other_pkg-1.0.0-py3-none-any.whl")
        with pytest.raises(ManifestMismatchError, match="filename declares"):
            assert_manifest_consistent(filename=fn, declared=m, bundled=m)

    def test_bundled_disagrees(self, sample_manifest_factory: Any) -> None:
        declared = sample_manifest_factory(version="1.0.0")
        bundled = sample_manifest_factory(version="1.0.1")
        fn = parse_wheel_filename("acme_crm-1.0.0-py3-none-any.whl")
        with pytest.raises(ManifestMismatchError, match="connector.yaml inside"):
            assert_manifest_consistent(filename=fn, declared=declared, bundled=bundled)



# ---------------------------------------------------------------------------
# Phase 9: wave-coherence check
# ---------------------------------------------------------------------------


class TestAssertWaveCoherent:
    """Cross-check ConnectorPackage.wave_target against every Capability's."""

    @staticmethod
    def _pkg(*, pkg_wave: str | None, cap_waves: list[str | None]) -> Any:
        from cf_core import Capability, ConnectorPackage

        # ConnectorPackage requires at least one capability, so `cap_waves`
        # must be non-empty; the unknown-package-wave test uses a
        # single-capability minimum.
        cap_waves = cap_waves or [None]
        caps = [
            Capability(
                name=f"cap{i}",
                display_name=f"Cap {i}",
                description=f"cap {i}",
                mode="request_response",
                wave_target=w,
            )
            for i, w in enumerate(cap_waves)
        ]
        return ConnectorPackage(
            name="acme-crm",
            version="1.0.0",
            display_name="Acme CRM",
            description="test",
            vendor="acme",
            min_sdk_version="0.2.0",
            wave_target=pkg_wave,
            capabilities=tuple(caps),
        )

    def test_absent_targets_default_to_foundation_and_pass(self) -> None:
        from control_plane_api.wheel import assert_wave_coherent

        assert_wave_coherent(self._pkg(pkg_wave=None, cap_waves=[None, None]))

    def test_equal_waves_pass(self) -> None:
        from control_plane_api.wheel import assert_wave_coherent

        assert_wave_coherent(self._pkg(pkg_wave="w2", cap_waves=["w2", "w1"]))

    def test_capability_below_package_wave_passes(self) -> None:
        from control_plane_api.wheel import assert_wave_coherent

        assert_wave_coherent(
            self._pkg(pkg_wave="w3", cap_waves=["foundation", "w1", "w3"])
        )

    def test_capability_above_package_wave_rejected(self) -> None:
        from control_plane_api.wheel import assert_wave_coherent

        with pytest.raises(ManifestMismatchError, match="targets wave 'w3'"):
            assert_wave_coherent(self._pkg(pkg_wave="w1", cap_waves=["w3"]))

    def test_unknown_package_wave_rejected(self) -> None:
        # `ConnectorPackage.wave_target` is a `Wave | None` enum so the
        # invalid value is caught by pydantic before reaching our checker.
        from cf_core import ConnectorPackage
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            ConnectorPackage(
                name="acme-crm",
                version="1.0.0",
                description="test",
                wave_target="whenever",
                capabilities=[],
            )