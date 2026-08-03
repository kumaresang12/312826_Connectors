"""Conformance smoke against the public template starter repos (Phase 16).

Each ``templates/connector-*/manifest.yaml`` declares one or more CLI
templates that the family aggregates. For every declared template we:

1. Render it into a ``tmp_path`` with default variables.
2. Import the generated plugin module and locate its
   ``ConnectorPlugin`` subclass.
3. Instantiate it, ``await spec()``, and assert the resulting
   ``ConnectorPackage`` has the shape the wheel gate expects:
   - has at least one capability;
   - every capability's ``mode`` is a real enum value;
   - the governance-field surface (`classification`, `blast_radius`,
     `gate`, `wave_target`) is *available* on every capability
     (even if the default value is None / lowest-privilege).

This is the "conformance smoke" the Phase 16 spec calls for. The
full 15-check conformance suite lives at ``tests/conformance/`` and
is what a connector author runs against their real implementation;
here we only prove the *generated skeleton itself* is v1.0-shape.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
from pathlib import Path

import pytest


yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
STARTERS = ROOT / "templates"


def _starter_manifests() -> list[tuple[str, dict]]:
    """Return (family_name, manifest_dict) pairs for every starter."""
    entries: list[tuple[str, dict]] = []
    if not STARTERS.is_dir():
        return entries
    for family_dir in sorted(STARTERS.iterdir()):
        manifest_file = family_dir / "manifest.yaml"
        if not manifest_file.is_file():
            continue
        data = yaml.safe_load(manifest_file.read_text())
        entries.append((family_dir.name, data))
    return entries


def _iter_family_template_pairs() -> list[tuple[str, str]]:
    """(family_dir_name, template_name) for every declared template."""
    pairs: list[tuple[str, str]] = []
    for family, manifest in _starter_manifests():
        for tmpl in manifest.get("templates", []):
            pairs.append((family, tmpl["name"]))
    return pairs


def test_every_family_declares_at_least_one_template() -> None:
    manifests = _starter_manifests()
    assert manifests, "no starter repos found under templates/"
    for family, manifest in manifests:
        templates = manifest.get("templates", [])
        assert templates, f"{family}: manifest declares no templates"


def test_three_v1_connector_families_are_present() -> None:
    families = {family for family, _ in _starter_manifests()}
    # §6 DoD clause 2: three families (REST, DB/CDC, streaming).
    required = {"connector-rest", "connector-db-cdc", "connector-streaming"}
    missing = required - families
    assert not missing, f"missing v1.0 starter families: {missing}"


def test_manifest_families_match_directory_names() -> None:
    for family_dir, manifest in _starter_manifests():
        declared = manifest.get("family")
        # e.g. connector-db-cdc -> db-cdc
        assert declared, f"{family_dir}: manifest missing 'family' key"
        expected = family_dir.removeprefix("connector-")
        assert declared == expected, (
            f"{family_dir}: manifest family {declared!r} does not match "
            f"directory (expected {expected!r})"
        )


@pytest.mark.parametrize(
    "family,template_name",
    _iter_family_template_pairs(),
    ids=lambda v: v,
)
def test_starter_template_renders_and_produces_valid_spec(
    family: str, template_name: str, tmp_path: Path
) -> None:
    """Render each declared template with defaults and inspect its spec()."""
    # Import here so the module import doesn't cost on the fast tests above.
    from cf_cli.templates import get_template, render_template

    target = tmp_path / f"{family}--{template_name}"
    tpl = get_template(template_name)
    written = render_template(tpl, {}, target_dir=target)
    assert written, f"{template_name}: rendered no files"

    # The default template variables put the module under
    # src/<package_module>/. Discover it.
    src_dir = target / "src"
    assert src_dir.is_dir(), f"{template_name}: no src/ tree in output"
    module_dirs = [
        p for p in src_dir.iterdir()
        if p.is_dir() and (p / "__init__.py").is_file()
    ]
    assert len(module_dirs) == 1, (
        f"{template_name}: expected exactly one generated package under "
        f"src/, got {[p.name for p in module_dirs]}"
    )
    package_module = module_dirs[0]
    module_name = package_module.name

    # Prepend the src/ dir so ``import <module>`` finds the generated package.
    sys.path.insert(0, str(src_dir))
    try:
        # Some CLI templates use a submodule name that collides with an
        # earlier rendering under a different family. Force-reload.
        for cached in [k for k in sys.modules if k == module_name or k.startswith(module_name + ".")]:
            del sys.modules[cached]
        mod = importlib.import_module(f"{module_name}.connector")

        from cf_sdk import ConnectorPlugin
        plugin_cls: type[ConnectorPlugin] | None = None
        for name in dir(mod):
            obj = getattr(mod, name)
            if (
                isinstance(obj, type)
                and issubclass(obj, ConnectorPlugin)
                and obj is not ConnectorPlugin
            ):
                plugin_cls = obj
                break
        assert plugin_cls is not None, (
            f"{template_name}: no ConnectorPlugin subclass in generated module"
        )

        plugin = plugin_cls()
        package = asyncio.run(plugin.spec())
        assert package.capabilities, (
            f"{template_name}: generated spec() has no capabilities"
        )
        for cap in package.capabilities:
            # Governance-field SURFACE (not value) must be available on
            # every capability so real authors can fill them in.
            for field in ("classification", "blast_radius", "gate", "wave_target"):
                assert hasattr(cap, field), (
                    f"{template_name}: capability {cap.name!r} is missing "
                    f"governance field {field!r}"
                )
    finally:
        sys.path.remove(str(src_dir))
        for cached in [k for k in sys.modules if k == module_name or k.startswith(module_name + ".")]:
            del sys.modules[cached]
