"""OpenAPI -> rest-pull scaffolding.

Round-1 scope: parse an OpenAPI 3 document and derive the small set of
variables the ``rest-pull`` template needs. We deliberately do NOT try to
generate one capability per operation yet — that is the job of a Phase 6
round-2 iteration once the ``rest-pull`` template has stabilised. Instead
we seed the template's global fields (title, base URL, package name) so
the caller ends up with a working scaffold that references the spec by
path.

Supported input formats:

- JSON (``.json``) — parsed with the stdlib.
- YAML (``.yaml``/``.yml``) — parsed with ``pyyaml`` when installed;
  otherwise the caller gets a clear error message.

Nothing here touches the network, and nothing here writes to disk — the
CLI drives the file writes through ``render_template``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


class OpenAPIError(Exception):
    """Raised on any parse/shape error."""


def variables_from_openapi(spec_path: Path) -> dict[str, str]:
    """Return the rest-pull template variables seeded from ``spec_path``."""
    spec = _load(spec_path)
    if not isinstance(spec, dict):
        raise OpenAPIError(f"{spec_path}: top-level document must be an object")
    if "openapi" not in spec:
        raise OpenAPIError(f"{spec_path}: missing 'openapi' version field")

    info = spec.get("info")
    if not isinstance(info, dict):
        raise OpenAPIError(f"{spec_path}: 'info' block is required")

    title = str(info.get("title") or "Untitled API")
    version = str(info.get("version") or "0.1.0")

    servers = spec.get("servers")
    base_url = ""
    if isinstance(servers, list) and servers:
        first = servers[0]
        if isinstance(first, dict) and isinstance(first.get("url"), str):
            base_url = first["url"]

    slug = _slugify(title)
    return {
        "connector_slug": slug,
        "connector_display_name": title,
        "connector_version": version,
        "package_module": f"cf_connector_{slug.replace('-', '_')}",
        "package_class": _class_name(title),
        "base_url": base_url,
        "vendor": "connector-framework",
    }


def _load(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        try:
            import yaml  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover - env-dependent
            raise OpenAPIError(
                f"{path}: pyyaml is required to parse YAML specs; install it or "
                "pass a .json spec instead"
            ) from exc
        return yaml.safe_load(text)
    if suffix == ".json":
        return json.loads(text)
    raise OpenAPIError(f"{path}: unsupported extension {suffix!r} (use .json or .yaml)")


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(value: str) -> str:
    s = _SLUG_RE.sub("-", value.lower()).strip("-")
    return s or "connector"


def _class_name(title: str) -> str:
    parts = re.split(r"[^a-zA-Z0-9]+", title)
    cleaned = "".join(p[:1].upper() + p[1:] for p in parts if p)
    if not cleaned:
        cleaned = "Connector"
    if cleaned[0].isdigit():
        cleaned = "C" + cleaned
    if not cleaned.endswith("Connector"):
        cleaned += "Connector"
    return cleaned


__all__ = ["OpenAPIError", "variables_from_openapi"]