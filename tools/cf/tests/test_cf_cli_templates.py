"""Tests for the ``cf_cli.templates`` module and the shipped templates."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from cf_cli.templates import (
    MissingVariableError,
    UnknownTemplateError,
    UnknownVariableError,
    get_template,
    iter_templates,
    render_template,
)


REQUIRED_TEMPLATES = {"rest-pull", "rest-webhook", "db-cdc", "sftp-batch", "kafka-stream"}


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


class TestDiscovery:
    def test_all_five_templates_are_shipped(self) -> None:
        names = {t.name for t in iter_templates()}
        assert REQUIRED_TEMPLATES <= names

    def test_get_template_by_name(self) -> None:
        t = get_template("rest-pull")
        assert t.name == "rest-pull"

    def test_get_unknown_template_raises(self) -> None:
        with pytest.raises(UnknownTemplateError, match="unknown template"):
            get_template("not-a-real-template")

    def test_every_template_declares_required_variables(self) -> None:
        # The variables we substitute unconditionally in each template
        # (package_module, package_class) MUST be declared.
        for t in iter_templates():
            declared = {v.name for v in t.variables}
            for required in ("package_module", "package_class"):
                assert required in declared, (
                    f"template {t.name!r} does not declare variable {required!r}"
                )


# ---------------------------------------------------------------------------
# Variable resolution
# ---------------------------------------------------------------------------


class TestResolveVariables:
    def test_defaults_applied(self) -> None:
        t = get_template("rest-pull")
        resolved = t.resolve_variables({})
        # rest-pull declares defaults for every variable.
        assert resolved["connector_slug"] == "my-rest-pull"

    def test_overrides_win(self) -> None:
        t = get_template("rest-pull")
        resolved = t.resolve_variables({"connector_slug": "acme-crm"})
        assert resolved["connector_slug"] == "acme-crm"

    def test_unknown_variable_is_rejected(self) -> None:
        t = get_template("rest-pull")
        with pytest.raises(UnknownVariableError, match="does not declare"):
            t.resolve_variables({"not_a_var": "x"})


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class TestRendering:
    def test_render_rest_pull_produces_valid_python(self, tmp_path: Path) -> None:
        t = get_template("rest-pull")
        target = tmp_path / "acme-crm"
        variables = {
            "connector_slug": "acme-crm",
            "connector_display_name": "Acme CRM",
            "connector_version": "0.2.0",
            "package_module": "cf_connector_acme_crm",
            "package_class": "AcmeCrmConnector",
            "vendor": "acme",
            "base_url": "https://api.acme.example",
        }
        written = render_template(t, variables, target_dir=target)

        # The rewritten directory name replaces {{package_module}}.
        module_dir = target / "src" / "cf_connector_acme_crm"
        assert module_dir.is_dir()
        assert (module_dir / "__init__.py").is_file()
        assert (module_dir / "connector.py").is_file()

        # No .tmpl suffix leaks into the output.
        for p in written:
            assert not p.name.endswith(".tmpl"), p

        # No placeholders leak into any rendered .py file.
        for p in written:
            if p.suffix == ".py":
                text = p.read_text()
                assert "{{" not in text and "}}" not in text, p

        # And the rendered connector.py is valid Python.
        subprocess.check_call([sys.executable, "-m", "py_compile", str(module_dir / "connector.py")])

    def test_render_refuses_non_empty_target_without_force(self, tmp_path: Path) -> None:
        t = get_template("rest-pull")
        target = tmp_path / "occupied"
        target.mkdir()
        (target / "sentinel").write_text("hi")
        with pytest.raises(FileExistsError, match="non-empty"):
            render_template(t, {}, target_dir=target)

    def test_render_force_overwrites(self, tmp_path: Path) -> None:
        t = get_template("rest-pull")
        target = tmp_path / "occupied"
        target.mkdir()
        (target / "sentinel").write_text("hi")
        written = render_template(t, {}, target_dir=target, overwrite=True)
        assert written
        assert not (target / "sentinel").exists()

    def test_missing_required_variable_raises(self, tmp_path: Path) -> None:
        # db-cdc has defaults for every variable, so we synthesise a required
        # variable by exercising a bare Template via resolve_variables.
        from cf_cli.templates import Template, TemplateVariable

        t = Template(
            name="synth",
            description="",
            variables=(TemplateVariable(name="required", help=""),),
            rewrite_paths=(),
            root=get_template("rest-pull").root,  # unused
        )
        with pytest.raises(MissingVariableError):
            t.resolve_variables({})

    @pytest.mark.parametrize("template_name", sorted(REQUIRED_TEMPLATES))
    def test_every_template_renders_and_compiles(
        self, template_name: str, tmp_path: Path
    ) -> None:
        t = get_template(template_name)
        target = tmp_path / template_name
        written = render_template(t, {}, target_dir=target)
        # Every rendered .py file must compile.
        for p in written:
            if p.suffix == ".py":
                subprocess.check_call(
                    [sys.executable, "-m", "py_compile", str(p)]
                )
