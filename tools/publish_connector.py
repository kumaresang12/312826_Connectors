"""CI publish helper — upload a signed connector wheel to the control plane.

Used by the reusable GitHub Actions workflow
(`.github/workflows/publish-connector.yml`) but also runnable locally:

    python tools/publish_connector.py \\
        --api-url https://control-plane.example.com \\
        --wheel dist/acme_crm-1.0.0-py3-none-any.whl \\
        --manifest connectors/acme-crm/connector.yaml \\
        --signature dist/acme_crm-1.0.0-py3-none-any.whl.sigstore \\
        --principal spiffe://ci/gh/acme/acme-crm

Design notes
------------

- Depends only on the standard library plus `httpx` (already in the
  workspace dev extra). No pull of the whole control-plane package —
  the CI runner should be able to install this tool alone.
- Talks to `POST /v1/packages` in *multipart* mode, exactly matching
  the contract asserted by
  `services/control-plane-api/tests/test_package_upload.py`:
  a ``manifest`` JSON part, a ``wheel`` file part, and an optional
  ``signature`` file part.
- The manifest can be given as YAML or JSON on disk; both are
  normalised to a JSON body (``{"manifest": {...}}``) before being
  attached to the request. YAML support is optional — if PyYAML is
  not installed and the file's extension is ``.yaml``/``.yml``,
  we fall back to parsing it as JSON (the schema is JSON-compatible).
- All heavy work is factored into pure functions (`load_manifest`,
  `build_files`, `publish`) so tests can drive it without a network.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger("cf.publish")


# ---------------------------------------------------------------------------
# Data / IO
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PublishResult:
    """What `publish()` returns to callers (and to the CLI's stdout)."""

    status_code: int
    body: dict[str, Any]

    @property
    def ok(self) -> bool:
        # 2xx is the accept band; the router uses 201 on success and 4xx
        # on validation / duplicate / compat rejections.
        return 200 <= self.status_code < 300  # noqa: PLR2004


def load_manifest(path: Path) -> dict[str, Any]:
    """Read a connector manifest from disk and return its dict form.

    Accepts JSON directly. YAML is parsed with PyYAML when available;
    otherwise the file is tried as JSON (the manifest schema is
    JSON-compatible, so YAML that happens to also be valid JSON works).
    """

    raw = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in {".json", ""}:
        return _json_object(raw, source=str(path))
    if suffix in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore[import-untyped]
        except ModuleNotFoundError:
            logger.warning("PyYAML not installed; attempting to parse %s as JSON", path)
            return _json_object(raw, source=str(path))
        parsed = yaml.safe_load(raw)
        if not isinstance(parsed, dict):
            raise ValueError(f"{path}: manifest must be a mapping, got {type(parsed).__name__}")
        return parsed
    raise ValueError(f"{path}: unsupported manifest extension {suffix!r}")


def _json_object(raw: str, *, source: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"{source}: not valid JSON ({e.msg})") from e
    if not isinstance(parsed, dict):
        raise ValueError(f"{source}: manifest must be a JSON object")
    return parsed


def build_files(
    *,
    wheel_path: Path,
    manifest: dict[str, Any],
    signature_path: Path | None = None,
) -> list[tuple[str, tuple[str, bytes, str]]]:
    """Build the ``files=`` list for httpx exactly as the router expects.

    Returned in the ``list[(field_name, (filename, bytes, content_type))]``
    shape so that the manifest part shows up on the server as an
    ``UploadFile`` — mirroring what the tests exercise.
    """

    manifest_payload = json.dumps({"manifest": manifest}, separators=(",", ":")).encode("utf-8")
    files: list[tuple[str, tuple[str, bytes, str]]] = [
        ("manifest", ("manifest.json", manifest_payload, "application/json")),
        (
            "wheel",
            (
                wheel_path.name,
                wheel_path.read_bytes(),
                "application/octet-stream",
            ),
        ),
    ]
    if signature_path is not None:
        files.append(
            (
                "signature",
                (
                    signature_path.name,
                    signature_path.read_bytes(),
                    "application/json",
                ),
            )
        )
    return files


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def publish(
    *,
    api_url: str,
    wheel_path: Path,
    manifest: dict[str, Any],
    signature_path: Path | None = None,
    principal: str | None = None,
    token: str | None = None,
    timeout: float = 60.0,
    client: httpx.Client | None = None,
) -> PublishResult:
    """POST the wheel + manifest (+ signature) to ``{api_url}/v1/packages``.

    Passing ``client`` lets tests inject a `httpx.Client(transport=...)`
    with an in-process ASGI transport so the whole helper is unit-testable
    without a real server.
    """

    files = build_files(
        wheel_path=wheel_path,
        manifest=manifest,
        signature_path=signature_path,
    )
    headers: dict[str, str] = {}
    if principal is not None:
        headers["X-CF-Principal"] = principal
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"

    url = api_url.rstrip("/") + "/v1/packages"
    owns_client = client is None
    if owns_client:
        client = httpx.Client(timeout=timeout)
    assert client is not None
    try:
        response = client.post(url, files=files, headers=headers)
    finally:
        if owns_client:
            client.close()

    try:
        body = response.json()
    except ValueError:
        body = {"raw": response.text}
    if not isinstance(body, dict):
        body = {"response": body}
    return PublishResult(status_code=response.status_code, body=body)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="publish-connector",
        description="Upload a signed connector wheel to the control plane.",
    )
    p.add_argument(
        "--api-url",
        default=os.environ.get("CF_CONTROL_API_URL"),
        help="Base URL of the control plane API (env: CF_CONTROL_API_URL).",
    )
    p.add_argument(
        "--wheel",
        type=Path,
        required=True,
        help="Path to the built wheel (`.whl`).",
    )
    p.add_argument(
        "--manifest",
        type=Path,
        required=True,
        help="Path to the connector manifest (YAML or JSON).",
    )
    p.add_argument(
        "--signature",
        type=Path,
        default=None,
        help="Optional Sigstore bundle for the wheel.",
    )
    p.add_argument(
        "--principal",
        default=os.environ.get("CF_PRINCIPAL"),
        help="Value for the X-CF-Principal header (env: CF_PRINCIPAL).",
    )
    p.add_argument(
        "--token",
        default=os.environ.get("CF_CONTROL_API_TOKEN"),
        help="Bearer token for the control plane (env: CF_CONTROL_API_TOKEN).",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="HTTP timeout in seconds (default: 60).",
    )
    p.add_argument(
        "--allow-breaking",
        action="store_true",
        help="Do NOT exit non-zero when the server reports `breaking=true`.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = _build_parser().parse_args(argv)

    if not args.api_url:
        print("--api-url (or CF_CONTROL_API_URL) is required", file=sys.stderr)
        return 2
    if not args.wheel.exists():
        print(f"wheel not found: {args.wheel}", file=sys.stderr)
        return 2
    if not args.manifest.exists():
        print(f"manifest not found: {args.manifest}", file=sys.stderr)
        return 2
    if args.signature is not None and not args.signature.exists():
        print(f"signature not found: {args.signature}", file=sys.stderr)
        return 2

    manifest = load_manifest(args.manifest)
    logger.info(
        "publishing %s@%s to %s",
        manifest.get("name", "?"),
        manifest.get("version", "?"),
        args.api_url,
    )
    result = publish(
        api_url=args.api_url,
        wheel_path=args.wheel,
        manifest=manifest,
        signature_path=args.signature,
        principal=args.principal,
        token=args.token,
        timeout=args.timeout,
    )
    json.dump(result.body, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")

    if not result.ok:
        logger.error("control plane rejected upload (HTTP %s)", result.status_code)
        return 1
    if result.body.get("breaking") and not args.allow_breaking:
        logger.error("server reports breaking change; re-run with --allow-breaking to accept")
        return 1
    logger.info("publish OK (HTTP %s)", result.status_code)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
