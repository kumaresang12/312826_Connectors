"""Template discovery and rendering for ``cf new``.

A template is any directory under ``tools/cf/src/cf_cli/_templates/``
that contains a ``template.json`` manifest at its root. The manifest
declares:

- ``name``: the template's short id, used with ``cf new --template <name>``.
- ``description``: one-line summary printed by ``cf new --list-templates``.
- ``variables``: an ordered dict of ``{name: {"default": ..., "help": ...}}``
  entries. Every non-defaulted variable is required on the CLI via
  ``--var name=value`` (or the interactive prompter — deferred).
- ``rewrite_paths``: optional list of source-path fragments that should
  have variable substitution applied to their FILENAMES too, not just
  contents. Used for cookie-cutter-style ``{{connector_slug}}`` in
  directory names.

Rendering is deliberately naive: a ``{{var}}`` placeholder in any UTF-8
file (or a rewritten path fragment) is replaced by the variable's value.
No conditionals, no loops, no filters. Anything more complex belongs in
a real cookiecutter and is out of scope for round 1.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

_PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")

# Files we NEVER read/rewrite as text (binary or intentionally opaque).
_BINARY_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf"})


@dataclass(frozen=True, slots=True)
class TemplateVariable:
    name: str
    help: str
    default: str | None = None

    @property
    def required(self) -> bool:
        return self.default is None


@dataclass(frozen=True, slots=True)
class Template:
    """One installable template."""

    name: str
    description: str
    variables: tuple[TemplateVariable, ...]
    rewrite_paths: tuple[str, ...]
    # ``root`` is a ``Traversable`` because we may load from an installed
    # wheel (importlib.resources) or a source checkout (Path).
    root: Traversable

    def resolve_variables(
        self, overrides: Mapping[str, str]
    ) -> dict[str, str]:
        """Merge defaults + overrides, raising if any required var is missing."""
        resolved: dict[str, str] = {}
        for var in self.variables:
            if var.name in overrides:
                resolved[var.name] = overrides[var.name]
            elif var.default is not None:
                resolved[var.name] = var.default
            else:
                raise MissingVariableError(
                    f"template {self.name!r} requires variable {var.name!r} "
                    f"(pass --var {var.name}=<value>)"
                )
        # Reject unknown overrides so typos are loud, not silent.
        unknown = set(overrides) - {v.name for v in self.variables}
        if unknown:
            raise UnknownVariableError(
                f"template {self.name!r} does not declare variable(s): "
                f"{sorted(unknown)}"
            )
        return resolved


class TemplateError(Exception):
    """Base for template errors."""


class MissingVariableError(TemplateError):
    pass


class UnknownVariableError(TemplateError):
    pass


class UnknownTemplateError(TemplateError):
    pass


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def iter_templates(root: Traversable | None = None) -> list[Template]:
    """Return every template rooted at ``root`` (or the packaged default).

    A template is any directory whose immediate children include
    ``template.json``. Nested templates are NOT supported.
    """
    base = root if root is not None else _default_root()
    templates: list[Template] = []
    for entry in sorted(base.iterdir(), key=lambda t: t.name):
        if not entry.is_dir():
            continue
        manifest = entry / "template.json"
        if not manifest.is_file():
            continue
        templates.append(_load_template(entry, manifest))
    return templates


def get_template(name: str, *, root: Traversable | None = None) -> Template:
    for t in iter_templates(root):
        if t.name == name:
            return t
    raise UnknownTemplateError(
        f"unknown template {name!r}; try one of: "
        f"{sorted(t.name for t in iter_templates(root))}"
    )


def _default_root() -> Traversable:
    return resources.files("cf_cli") / "_templates"


def _load_template(entry: Traversable, manifest_file: Traversable) -> Template:
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    name = str(data["name"])
    description = str(data.get("description", ""))
    variables: list[TemplateVariable] = []
    for var_name, spec in data.get("variables", {}).items():
        if not isinstance(spec, dict):
            raise TemplateError(
                f"template {name!r}: variable {var_name!r} spec must be an object"
            )
        default = spec.get("default")
        variables.append(
            TemplateVariable(
                name=var_name,
                help=str(spec.get("help", "")),
                default=str(default) if default is not None else None,
            )
        )
    rewrite_paths = tuple(str(p) for p in data.get("rewrite_paths", []))
    return Template(
        name=name,
        description=description,
        variables=tuple(variables),
        rewrite_paths=rewrite_paths,
        root=entry,
    )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def render_template(
    template: Template,
    variables: Mapping[str, str],
    *,
    target_dir: Path,
    overwrite: bool = False,
) -> list[Path]:
    """Materialise ``template`` into ``target_dir`` with ``variables`` applied.

    Returns the list of files written. Raises ``FileExistsError`` if
    ``target_dir`` is non-empty and ``overwrite`` is false — refusing to
    stomp on user files is a hard default.
    """
    target_dir = target_dir.resolve()
    if target_dir.exists() and any(target_dir.iterdir()):
        if not overwrite:
            raise FileExistsError(
                f"target directory {target_dir} is non-empty; pass --force to overwrite"
            )
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    resolved = template.resolve_variables(variables)
    written: list[Path] = []
    for source, rel_path in _walk_template(template):
        # Skip the manifest itself; it is metadata, not generated output.
        if rel_path == "template.json":
            continue
        rewritten_rel = _rewrite_path(rel_path, resolved, template.rewrite_paths)
        # Strip the ``.tmpl`` marker suffix used to keep placeholders out of
        # source files that would otherwise be parsed as Python (etc.) by
        # local tooling. ``foo.py.tmpl`` in the template becomes ``foo.py``
        # in the generated output.
        if rewritten_rel.endswith(".tmpl"):
            rewritten_rel = rewritten_rel[: -len(".tmpl")]
        target = target_dir / rewritten_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if _is_binary(rel_path):
            target.write_bytes(source.read_bytes())
        else:
            rendered = _substitute(source.read_text(encoding="utf-8"), resolved)
            target.write_text(rendered, encoding="utf-8")
        written.append(target)
    return sorted(written)


def _walk_template(template: Template) -> Iterable[tuple[Traversable, str]]:
    """Yield (source_file, relative_path) for every file in the template."""
    stack: list[tuple[Traversable, str]] = [(template.root, "")]
    while stack:
        node, rel = stack.pop()
        for child in node.iterdir():
            child_rel = f"{rel}/{child.name}" if rel else child.name
            if child.is_dir():
                stack.append((child, child_rel))
            else:
                yield child, child_rel


def _substitute(text: str, variables: Mapping[str, str]) -> str:
    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            # Leaving unknown placeholders in place makes debugging
            # visible instead of silently truncating. The validator
            # test in tests/test_templates.py rejects them at CI time.
            return match.group(0)
        return variables[name]

    return _PLACEHOLDER.sub(repl, text)


def _rewrite_path(
    rel_path: str,
    variables: Mapping[str, str],
    _rewrite_fragments: tuple[str, ...],  # kept for future scoping
) -> str:
    # Round 1 keeps this simple: we substitute placeholders in EVERY
    # path component. ``rewrite_paths`` is retained in the manifest for
    # future use (e.g. scoping which paths get rewritten) but is not
    # yet consulted.
    return _substitute(rel_path, variables)


def _is_binary(rel_path: str) -> bool:
    suffix = Path(rel_path).suffix.lower()
    return suffix in _BINARY_SUFFIXES


__all__ = [
    "MissingVariableError",
    "Template",
    "TemplateError",
    "TemplateVariable",
    "UnknownTemplateError",
    "UnknownVariableError",
    "get_template",
    "iter_templates",
    "render_template",
]

# The type-hints module keeps mypy happy even if callers pass Any-typed dicts.
_ = Any
