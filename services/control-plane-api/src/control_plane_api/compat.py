"""Backward-compatibility checker for connector package manifests.

Rules (see `docs/adr/0001-language-python.md` and Phase 1 in the
plan): SemVer 2.0.0. A new version is considered *breaking* if it does
any of the following relative to the previous version:

- removes a capability;
- changes an existing capability's `mode` or `delivery_semantic`;
- drops a trait from an existing capability;
- removes a required config field;
- adds a **new** required config field with no default;
- narrows the type of an existing config field.

If any breaking change is detected the version bump MUST be a major
bump (`X.y.z` → `(X+1).0.0`); otherwise the control plane rejects the
upload with HTTP 409.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from cf_core import Capability, ConfigField, ConnectorPackage


@dataclass(frozen=True, slots=True)
class CompatibilityReport:
    """Outcome of comparing a new version against its predecessor."""

    breaking: bool
    breaking_reasons: tuple[str, ...] = field(default_factory=tuple)
    required_bump: str = "patch"  # "major" | "minor" | "patch"


def _cap_index(pkg: ConnectorPackage) -> dict[str, Capability]:
    return {c.name: c for c in pkg.capabilities}


def _field_index(pkg: ConnectorPackage) -> dict[str, ConfigField]:
    return {f.name: f for f in pkg.config_schema.fields}


def _capability_diffs(prev: ConnectorPackage, new: ConnectorPackage) -> list[str]:
    prev_caps = _cap_index(prev)
    new_caps = _cap_index(new)

    reasons: list[str] = []
    for name, prev_cap in prev_caps.items():
        new_cap = new_caps.get(name)
        if new_cap is None:
            reasons.append(f"capability {name!r} was removed")
            continue
        if prev_cap.mode != new_cap.mode:
            reasons.append(
                f"capability {name!r} changed mode "
                f"({prev_cap.mode} -> {new_cap.mode})"
            )
        if prev_cap.delivery_semantic != new_cap.delivery_semantic:
            reasons.append(
                f"capability {name!r} changed delivery_semantic "
                f"({prev_cap.delivery_semantic} -> {new_cap.delivery_semantic})"
            )
        dropped = prev_cap.traits - new_cap.traits
        if dropped:
            reasons.append(
                f"capability {name!r} dropped traits {sorted(t.value for t in dropped)}"
            )
    return reasons


def _config_diffs(prev: ConnectorPackage, new: ConnectorPackage) -> list[str]:
    prev_fields = _field_index(prev)
    new_fields = _field_index(new)

    reasons: list[str] = []
    for name, prev_field in prev_fields.items():
        new_field = new_fields.get(name)
        if new_field is None:
            if prev_field.required:
                reasons.append(f"required config field {name!r} was removed")
            continue
        if prev_field.type != new_field.type:
            reasons.append(
                f"config field {name!r} changed type "
                f"({prev_field.type} -> {new_field.type})"
            )
        if not prev_field.required and new_field.required:
            # Making a previously-optional field required breaks existing
            # tenants who never supplied it.
            reasons.append(f"config field {name!r} became required")
    for name, new_field in new_fields.items():
        if name in prev_fields:
            continue
        if new_field.required and new_field.default is None:
            reasons.append(
                f"new required config field {name!r} has no default"
            )
    return reasons


def compare(prev: ConnectorPackage, new: ConnectorPackage) -> CompatibilityReport:
    """Compare two manifests and classify the diff."""

    reasons = [*_capability_diffs(prev, new), *_config_diffs(prev, new)]
    if reasons:
        return CompatibilityReport(
            breaking=True,
            breaking_reasons=tuple(reasons),
            required_bump="major",
        )

    # Additive changes: new optional field, new capability, new trait.
    prev_caps = _cap_index(prev)
    new_caps = _cap_index(new)
    additive = (
        set(new_caps) - set(prev_caps)
        or set(_field_index(new)) - set(_field_index(prev))
        or any(
            new_caps[n].traits - prev_caps[n].traits for n in prev_caps if n in new_caps
        )
    )
    return CompatibilityReport(
        breaking=False,
        breaking_reasons=(),
        required_bump="minor" if additive else "patch",
    )


def bump_kind(prev_version: str, new_version: str) -> str:
    """Return "major" | "minor" | "patch" for the SemVer transition."""

    prev = _parse_semver(prev_version)
    new = _parse_semver(new_version)
    if new <= prev:
        raise ValueError(
            f"new version {new_version!r} must be strictly greater than {prev_version!r}"
        )
    if new[0] != prev[0]:
        return "major"
    if new[1] != prev[1]:
        return "minor"
    return "patch"


def _parse_semver(v: str) -> tuple[int, int, int, str]:
    """Minimal SemVer 2.0.0 parser: returns (major, minor, patch, prerelease).

    Prerelease ("-alpha.1") sorts before the released version; build metadata
    ("+sha") is ignored for ordering, per SemVer.
    """

    core, _, _build = v.partition("+")
    core, _, prerelease = core.partition("-")
    parts = core.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):  # noqa: PLR2004
        raise ValueError(f"not a SemVer 2.0.0 version: {v!r}")
    major, minor, patch = (int(p) for p in parts)
    # Prerelease empty string sorts *after* any non-empty prerelease per SemVer.
    # Represent "released" as high-sentinel so tuple comparison Just Works.
    prerelease_key = prerelease if prerelease else "\uffff"
    return (major, minor, patch, prerelease_key)


class IncompatibleVersionError(ValueError):
    """Raised when the SemVer bump doesn't match the compatibility diff."""


def enforce(prev: ConnectorPackage, new: ConnectorPackage) -> CompatibilityReport:
    """Compare + assert the SemVer bump is at least what the diff requires.

    Raises `IncompatibleVersionError` if the caller is trying to sneak a
    breaking change through as a minor/patch bump.
    """

    report = compare(prev, new)
    kind = bump_kind(prev.version, new.version)
    order = {"patch": 0, "minor": 1, "major": 2}
    if order[kind] < order[report.required_bump]:
        raise IncompatibleVersionError(
            f"version bump is {kind!r} but diff requires {report.required_bump!r}: "
            + "; ".join(report.breaking_reasons or ("additive change requires >= minor",))
        )
    return report
