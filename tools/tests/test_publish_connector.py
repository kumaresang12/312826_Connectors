"""Tests for `tools/publish_connector.py`.

We drive the helper against an `httpx.MockTransport` so the assertions
run without a network. The transport parses the multipart body and
records the parts we care about — the same shape the real router
consumes.

If we ever have the FastAPI app available on `sys.path` at test time
we could switch to an ASGI transport instead; the interface stays the
same.
"""

from __future__ import annotations

import json
import sys
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import httpx
import pytest

# The `tools` package sits at the workspace root and is not installed;
# make it importable regardless of how pytest is invoked.
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools import publish_connector as pub  # noqa: E402, I001


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_multipart(content_type: str, body: bytes) -> dict[str, dict[str, Any]]:
    """Parse a multipart/form-data body into ``{field_name: {...}}``.

    Uses the stdlib email parser so we don't take a test-time
    dependency on `requests-toolbelt` or similar.
    """

    header = f"Content-Type: {content_type}\r\n\r\n".encode()
    message = BytesParser(policy=policy.default).parsebytes(header + body)
    parts: dict[str, dict[str, Any]] = {}
    for part in message.iter_parts():
        cd = part.get("Content-Disposition", "")
        # Very small parser: pick out `name="..."` and (optional) `filename="..."`.
        name: str | None = None
        filename: str | None = None
        for raw_token in cd.split(";"):
            token = raw_token.strip()
            if token.startswith("name="):
                name = token.split("=", 1)[1].strip('"')
            elif token.startswith("filename="):
                filename = token.split("=", 1)[1].strip('"')
        if name is None:
            continue
        parts[name] = {
            "filename": filename,
            "content_type": part.get_content_type(),
            "body": part.get_payload(decode=True) or b"",
        }
    return parts


def _manifest() -> dict[str, Any]:
    return {
        "name": "acme-crm",
        "vendor": "acme",
        "displayName": "ACME CRM",
        "version": "1.0.0",
        "capabilities": [],
    }


def _wheel_bytes() -> bytes:
    # The helper only reads bytes off disk; it never inspects the wheel
    # structure. A short opaque blob is enough for these tests.
    return b"PK\x03\x04fake-wheel-body"


@pytest.fixture()
def wheel_path(tmp_path: Path) -> Path:
    p = tmp_path / "acme_crm-1.0.0-py3-none-any.whl"
    p.write_bytes(_wheel_bytes())
    return p


@pytest.fixture()
def signature_path(tmp_path: Path) -> Path:
    p = tmp_path / "acme_crm-1.0.0-py3-none-any.whl.sigstore"
    p.write_bytes(b'{"bundle":"stub"}')
    return p


# ---------------------------------------------------------------------------
# Manifest loading
# ---------------------------------------------------------------------------


def test_load_manifest_reads_json(tmp_path: Path) -> None:
    path = tmp_path / "connector.json"
    path.write_text(json.dumps(_manifest()))
    assert pub.load_manifest(path) == _manifest()


def test_load_manifest_reads_yaml_when_pyyaml_available(tmp_path: Path) -> None:
    yaml = pytest.importorskip("yaml")
    path = tmp_path / "connector.yaml"
    path.write_text(yaml.safe_dump(_manifest()))
    assert pub.load_manifest(path) == _manifest()


def test_load_manifest_rejects_non_object(tmp_path: Path) -> None:
    path = tmp_path / "connector.json"
    path.write_text("[1, 2, 3]")
    with pytest.raises(ValueError, match="must be a JSON object"):
        pub.load_manifest(path)


def test_load_manifest_rejects_unknown_extension(tmp_path: Path) -> None:
    path = tmp_path / "connector.toml"
    path.write_text("name = 'x'")
    with pytest.raises(ValueError, match="unsupported manifest extension"):
        pub.load_manifest(path)


# ---------------------------------------------------------------------------
# build_files
# ---------------------------------------------------------------------------


def test_build_files_shape(wheel_path: Path, signature_path: Path) -> None:
    files = pub.build_files(
        wheel_path=wheel_path,
        manifest=_manifest(),
        signature_path=signature_path,
    )
    names = [f[0] for f in files]
    assert names == ["manifest", "wheel", "signature"]

    manifest_part = files[0][1]
    assert manifest_part[0] == "manifest.json"
    assert manifest_part[2] == "application/json"
    assert json.loads(manifest_part[1])["manifest"] == _manifest()

    wheel_part = files[1][1]
    assert wheel_part[0] == wheel_path.name
    assert wheel_part[1] == _wheel_bytes()
    assert wheel_part[2] == "application/octet-stream"


def test_build_files_without_signature(wheel_path: Path) -> None:
    files = pub.build_files(wheel_path=wheel_path, manifest=_manifest())
    assert [f[0] for f in files] == ["manifest", "wheel"]


# ---------------------------------------------------------------------------
# publish() over an httpx MockTransport
# ---------------------------------------------------------------------------


def _capture_transport(
    status: int, body: dict[str, Any]
) -> tuple[httpx.MockTransport, dict[str, Any]]:
    """Return a MockTransport that records the intercepted request.

    The captured dict mutates in place so tests can assert on it after
    the call returns.
    """

    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["method"] = request.method
        captured["headers"] = dict(request.headers)
        captured["parts"] = _parse_multipart(request.headers["content-type"], request.content)
        return httpx.Response(status, json=body)

    return httpx.MockTransport(_handler), captured


def test_publish_sends_multipart_with_headers(wheel_path: Path, signature_path: Path) -> None:
    transport, captured = _capture_transport(
        201,
        {"version": {"version": "1.0.0"}, "breaking": False, "breaking_reasons": []},
    )
    with httpx.Client(transport=transport) as client:
        result = pub.publish(
            api_url="https://cp.example.com",
            wheel_path=wheel_path,
            manifest=_manifest(),
            signature_path=signature_path,
            principal="spiffe://ci/test",
            token="secret-token",
            client=client,
        )

    assert result.ok
    assert result.status_code == 201
    assert captured["method"] == "POST"
    assert captured["url"] == "https://cp.example.com/v1/packages"
    assert captured["headers"]["x-cf-principal"] == "spiffe://ci/test"
    assert captured["headers"]["authorization"] == "Bearer secret-token"

    parts = captured["parts"]
    assert set(parts) == {"manifest", "wheel", "signature"}
    assert parts["manifest"]["content_type"] == "application/json"
    assert json.loads(parts["manifest"]["body"])["manifest"]["name"] == "acme-crm"
    assert parts["wheel"]["filename"] == wheel_path.name
    assert parts["wheel"]["body"] == _wheel_bytes()
    assert parts["signature"]["filename"] == signature_path.name


def test_publish_without_optional_headers(wheel_path: Path) -> None:
    transport, captured = _capture_transport(201, {"breaking": False})
    with httpx.Client(transport=transport) as client:
        pub.publish(
            api_url="https://cp.example.com/",  # trailing slash normalised
            wheel_path=wheel_path,
            manifest=_manifest(),
            client=client,
        )
    assert captured["url"] == "https://cp.example.com/v1/packages"
    assert "x-cf-principal" not in captured["headers"]
    assert "authorization" not in captured["headers"]
    assert set(captured["parts"]) == {"manifest", "wheel"}


def test_publish_returns_non_ok(wheel_path: Path) -> None:
    transport, _ = _capture_transport(409, {"detail": "duplicate"})
    with httpx.Client(transport=transport) as client:
        result = pub.publish(
            api_url="https://cp.example.com",
            wheel_path=wheel_path,
            manifest=_manifest(),
            client=client,
        )
    assert not result.ok
    assert result.status_code == 409
    assert result.body["detail"] == "duplicate"


def test_publish_handles_non_json_error(wheel_path: Path) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500, content=b"internal server error", headers={"content-type": "text/plain"}
        )

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        result = pub.publish(
            api_url="https://cp.example.com",
            wheel_path=wheel_path,
            manifest=_manifest(),
            client=client,
        )
    assert not result.ok
    assert result.body["raw"] == "internal server error"


# ---------------------------------------------------------------------------
# CLI (main) — exit-code contract
# ---------------------------------------------------------------------------


def _write_manifest(tmp_path: Path) -> Path:
    path = tmp_path / "connector.json"
    path.write_text(json.dumps(_manifest()))
    return path


def test_main_returns_zero_on_success(
    tmp_path: Path,
    wheel_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_path = _write_manifest(tmp_path)

    def _fake_publish(**kwargs: Any) -> pub.PublishResult:
        return pub.PublishResult(status_code=201, body={"breaking": False, "version": {}})

    monkeypatch.setattr(pub, "publish", _fake_publish)
    rc = pub.main(
        [
            "--api-url",
            "https://cp.example.com",
            "--wheel",
            str(wheel_path),
            "--manifest",
            str(manifest_path),
        ]
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert json.loads(stdout)["breaking"] is False


def test_main_fails_when_breaking_and_not_allowed(
    tmp_path: Path,
    wheel_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest_path = _write_manifest(tmp_path)
    monkeypatch.setattr(
        pub,
        "publish",
        lambda **_: pub.PublishResult(status_code=201, body={"breaking": True}),
    )
    rc = pub.main(
        [
            "--api-url",
            "https://cp.example.com",
            "--wheel",
            str(wheel_path),
            "--manifest",
            str(manifest_path),
        ]
    )
    assert rc == 1


def test_main_accepts_breaking_when_flagged(
    tmp_path: Path,
    wheel_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest_path = _write_manifest(tmp_path)
    monkeypatch.setattr(
        pub,
        "publish",
        lambda **_: pub.PublishResult(status_code=201, body={"breaking": True}),
    )
    rc = pub.main(
        [
            "--api-url",
            "https://cp.example.com",
            "--wheel",
            str(wheel_path),
            "--manifest",
            str(manifest_path),
            "--allow-breaking",
        ]
    )
    assert rc == 0


def test_main_rejects_missing_files(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = pub.main(
        [
            "--api-url",
            "https://cp.example.com",
            "--wheel",
            str(tmp_path / "does-not-exist.whl"),
            "--manifest",
            str(tmp_path / "also-not-there.yaml"),
        ]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "wheel not found" in err


def test_main_requires_api_url(
    tmp_path: Path,
    wheel_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_path = _write_manifest(tmp_path)
    monkeypatch.delenv("CF_CONTROL_API_URL", raising=False)
    rc = pub.main(
        [
            "--wheel",
            str(wheel_path),
            "--manifest",
            str(manifest_path),
        ]
    )
    assert rc == 2
    assert "api-url" in capsys.readouterr().err
