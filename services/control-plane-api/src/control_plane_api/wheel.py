"""Wheel filename + manifest inspection.

The upload endpoint accepts a raw wheel and must answer three questions
before it accepts the artifact into the catalog:

1. Is this actually a PEP 427 wheel filename? What name/version does
   the filename claim?
2. Does the `connector.yaml` at the wheel root parse into a valid
   `ConnectorPackage`?
3. Do the filename, request-supplied manifest, and bundled manifest all
   agree on `(name, version)`?

Any mismatch is a hard 400 — publishing must be all-or-nothing.

Everything here is offline and pure: no PyPI, no network, no side
effects. Tests build wheels in-memory with `zipfile`.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass
from typing import Any

try:
    import yaml as _yaml  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - PyYAML is an optional runtime dep
    _yaml = None  # type: ignore[assignment]

from cf_core import ConnectorPackage
from pydantic import ValidationError


def _parse_connector_manifest(raw: bytes) -> Any:
    """Parse the `connector.yaml` payload.

    Real connectors ship YAML (ADR-0005). We accept JSON too because
    it is a strict subset of YAML and the wheel test harness prefers
    JSON so PyYAML stays optional. When PyYAML is not installed we
    only support JSON (which still covers the round-trip case where a
    connector author's build pipeline emits `json.dumps(model.model_dump(...))`).
    """

    text = raw.decode("utf-8", errors="strict")
    if _yaml is not None:
        return _yaml.safe_load(text)
    return json.loads(text)


class InvalidWheelError(ValueError):
    """Raised for any structural problem with the uploaded wheel."""


class ManifestMismatchError(ValueError):
    """Raised when filename / bundled manifest / declared manifest disagree."""


# PEP 427: {distribution}-{version}(-{build tag})?-{python tag}-{abi tag}-{platform tag}.whl
# The three trailing tags are opaque strings without `-`, so we split
# from the right: the last three `-` separators are always python/abi/
# platform, an optional fourth (build tag) begins with a digit, and
# whatever comes before that is `distribution-version`.
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+.][A-Za-z0-9.\-]+)?$")


@dataclass(frozen=True, slots=True)
class WheelFilename:
    distribution: str
    version: str


def parse_wheel_filename(filename: str) -> WheelFilename:
    """Parse a PEP 427 wheel filename.

    Raises `InvalidWheelError` if the shape is off; callers surface
    that as HTTP 400.
    """

    if not filename.endswith(".whl"):
        raise InvalidWheelError(
            f"not a valid PEP 427 wheel filename: {filename!r}"
        )
    stem = filename[: -len(".whl")]
    parts = stem.split("-")
    # Minimum shape: distribution-version-py-abi-platform → 5 parts.
    # With a build tag: 6 parts.
    if len(parts) not in (5, 6):
        raise InvalidWheelError(
            f"not a valid PEP 427 wheel filename: {filename!r}"
        )
    distribution, version = parts[0], parts[1]
    if len(parts) == 6:
        # Build tag must start with a digit per PEP 427.
        build = parts[2]
        if not build or not build[0].isdigit():
            raise InvalidWheelError(
                f"not a valid PEP 427 wheel filename: {filename!r}"
            )
    if not _VERSION_RE.match(version):
        raise InvalidWheelError(
            f"not a valid PEP 427 wheel filename: {filename!r}"
        )
    if not distribution or not distribution[0].isalnum():
        raise InvalidWheelError(
            f"not a valid PEP 427 wheel filename: {filename!r}"
        )
    # PEP 503 normalization for the distribution name: lowercase, `_` -> `-`.
    dist = re.sub(r"[-_.]+", "-", distribution).lower()
    return WheelFilename(distribution=dist, version=version)


def extract_connector_manifest(wheel_bytes: bytes) -> ConnectorPackage:
    """Open the wheel and return its bundled `connector.yaml`.

    The file must live at the wheel root (per ADR-0005). If several
    files could match, we take the shallowest match to keep behaviour
    predictable across build backends.
    """

    try:
        zf = zipfile.ZipFile(io.BytesIO(wheel_bytes))
    except zipfile.BadZipFile as e:
        raise InvalidWheelError("uploaded wheel is not a valid zip archive") from e

    candidates = [n for n in zf.namelist() if n.rsplit("/", 1)[-1] == "connector.yaml"]
    if not candidates:
        raise InvalidWheelError("wheel does not contain a connector.yaml at its root")

    # Prefer the shallowest path (fewest '/' separators).
    candidates.sort(key=lambda p: (p.count("/"), p))
    raw = zf.read(candidates[0])

    try:
        parsed = _parse_connector_manifest(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise InvalidWheelError(f"connector.yaml is not valid JSON/YAML: {e}") from e
    except Exception as e:
        # PyYAML may raise its own YAMLError subclass; we can't import it
        # unconditionally so we catch broadly and re-tag.
        if _yaml is not None and isinstance(e, getattr(_yaml, "YAMLError", ())):
            raise InvalidWheelError(f"connector.yaml is not valid YAML: {e}") from e
        raise

    try:
        return ConnectorPackage.model_validate(parsed)
    except ValidationError as e:
        raise InvalidWheelError(
            f"connector.yaml did not validate against ConnectorPackage: {e}"
        ) from e


def assert_manifest_consistent(
    *,
    filename: WheelFilename,
    declared: ConnectorPackage,
    bundled: ConnectorPackage,
) -> None:
    """Cross-check filename, request-declared manifest, and bundled manifest.

    All three must agree on `(name, version)`. The declared manifest is
    the source of truth for the *rest* of the fields (a connector can
    legitimately be re-uploaded with an updated description without
    rebuilding the wheel), but name+version must be identical.
    """

    # PEP 503 normalize both sides so `Acme_CRM` in the wheel filename
    # matches `acme-crm` in the manifest.
    declared_dist = re.sub(r"[-_.]+", "-", declared.name).lower()
    bundled_dist = re.sub(r"[-_.]+", "-", bundled.name).lower()

    if filename.distribution != declared_dist:
        raise ManifestMismatchError(
            f"wheel filename declares {filename.distribution!r} but "
            f"manifest declares {declared.name!r}"
        )
    if filename.version != declared.version:
        raise ManifestMismatchError(
            f"wheel filename declares version {filename.version!r} but "
            f"manifest declares {declared.version!r}"
        )
    if bundled_dist != declared_dist or bundled.version != declared.version:
        raise ManifestMismatchError(
            "connector.yaml inside the wheel does not match the declared "
            f"manifest: bundled={bundled.name}@{bundled.version} vs "
            f"declared={declared.name}@{declared.version}"
        )


# Wave lattice — a capability may target its own wave or an earlier one.
# FOUNDATION < W1 < W2 < W3. The package's `wave_target` is the ceiling
# for every capability it declares. Keys are normalised to lowercase
# (matching the `cf_core.Wave` StrEnum) so callers can pass either a
# `Wave` value or a raw string.
_WAVE_ORDER: dict[str, int] = {"foundation": 0, "w1": 1, "w2": 2, "w3": 3}


def _wave_key(value: object) -> str:
    """Normalise a `Wave` enum or a raw string to a comparable lowercase key."""
    if value is None:
        return "foundation"
    # `Wave` is a `StrEnum`, so its instances *are* strings; `.value`
    # works either way.
    raw = getattr(value, "value", value)
    if not isinstance(raw, str):
        raise ManifestMismatchError(f"non-string wave_target {value!r}")
    return raw.lower()


def assert_wave_coherent(manifest: ConnectorPackage) -> None:
    """Reject a manifest whose capabilities target a wave beyond the package's.

    The Phase 9 exit criterion requires the control plane to refuse a
    wheel whose `Capability.wave_target` exceeds `ConnectorPackage.
    wave_target`. `None` on either side is treated as `FOUNDATION` so
    pre-Phase-9 connectors (which never declared a target) stay green.
    """
    pkg_wave = _wave_key(manifest.wave_target)
    if pkg_wave not in _WAVE_ORDER:
        raise ManifestMismatchError(
            f"unknown package wave_target {pkg_wave!r} (expected one of "
            f"{list(_WAVE_ORDER)})"
        )
    pkg_rank = _WAVE_ORDER[pkg_wave]
    for cap in manifest.capabilities:
        cap_wave = _wave_key(cap.wave_target)
        if cap_wave not in _WAVE_ORDER:
            raise ManifestMismatchError(
                f"capability {cap.name!r} declares unknown wave_target "
                f"{cap_wave!r} (expected one of {list(_WAVE_ORDER)})"
            )
        if _WAVE_ORDER[cap_wave] > pkg_rank:
            raise ManifestMismatchError(
                f"capability {cap.name!r} targets wave {cap_wave!r} but the "
                f"package's wave_target is {pkg_wave!r}"
            )