"""Filesystem loader for policy bundles.

Convention:

    <root>/
        sod.rego            # global bundle, id `_global/sod`, package parsed from file
        residency.rego
        ...
        <tenant>/
            sod.rego        # tenant-scoped, id `<tenant>/sod`

`load_bundles_from_dir` returns a list of `PolicyBundle` values ready
to hand to `BundleStore.put`. The loader is deliberately dumb — it
does not compile the source (that happens on first evaluate, or
eagerly via `PolicyEngine.compile_bundle`), so a syntactically bad
file is reported at compile-time with a filename in the message.

Used by:

- `services/policy-plane` at startup to seed its `BundleStore` from
  `deploy/policy/opa/`.
- `cf policy sync` to preview / push bundles before applying them.
"""

from __future__ import annotations

import re
from pathlib import Path

from cf_policy.errors import PolicyCompileError
from cf_policy.models import PolicyBundle

_PACKAGE_RE = re.compile(r"^\s*package\s+([a-z][a-z0-9_.]*)\s*(?:#.*)?$", re.MULTILINE)


def load_bundles_from_dir(root: str | Path) -> list[PolicyBundle]:
    """Walk `root` and return one `PolicyBundle` per `*.rego` file.

    Files directly under `root` are global (`tenant_id=None`, id
    `_global/<name>`); files one level deep are tenant-scoped
    (`tenant_id=<subdir>`, id `<subdir>/<name>`). Deeper nesting is
    rejected so operators can't accidentally hide bundles.
    """
    root_path = Path(root)
    if not root_path.is_dir():
        raise FileNotFoundError(f"policy bundle root {root_path} is not a directory")

    bundles: list[PolicyBundle] = []
    for rego_path in sorted(root_path.rglob("*.rego")):
        rel = rego_path.relative_to(root_path)
        parts = rel.parts
        if len(parts) == 1:
            tenant_id: str | None = None
            bundle_name = parts[0][: -len(".rego")]
        elif len(parts) == 2:  # <root>/<tenant>/<name>.rego  # noqa: PLR2004
            tenant_id = parts[0]
            bundle_name = parts[1][: -len(".rego")]
        else:
            raise PolicyCompileError(
                f"policy bundle {rel!s} nested too deep — layout is <root>/[<tenant>/]<name>.rego"
            )

        source = rego_path.read_text(encoding="utf-8")
        package = _extract_package(source, path=rego_path)
        scope = tenant_id if tenant_id else "_global"
        bundles.append(
            PolicyBundle(
                id=f"{scope}/{bundle_name}",
                tenant_id=tenant_id,
                description=f"loaded from {rel!s}",
                package=package,
                source=source,
            )
        )
    return bundles


def _extract_package(source: str, *, path: Path) -> str:
    """Read the `package` line from a Rego file, or raise.

    We don't fully parse the file here — `PolicyEngine.compile_bundle`
    does that. But we do need the package name to construct the
    `PolicyBundle` record, and failing loudly at load-time gives
    operators a clean file:line pointer.
    """
    match = _PACKAGE_RE.search(source)
    if not match:
        raise PolicyCompileError(
            f"{path}: missing `package <name>` header"
        )
    return match.group(1)


__all__ = ["load_bundles_from_dir"]