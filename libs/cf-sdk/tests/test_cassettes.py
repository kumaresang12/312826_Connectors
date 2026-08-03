"""Tests for the golden-test cassette machinery."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from cf_sdk import (
    CASSETTE_VERSION,
    CassetteError,
    CassetteExhaustedError,
    CassetteMismatchError,
    CassettePlayer,
    CassetteRecorder,
    CassetteResponse,
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class _StubResponse:
    status_code: int
    body: dict[str, Any]
    headers: dict[str, str]


class _StubHTTP:
    """Minimal ``HTTPClient`` used by the recorder tests."""

    def __init__(self, script: list[_StubResponse]) -> None:
        self._script = list(script)
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> _StubResponse:
        self.calls.append((url, params))
        return self._script.pop(0)


def _write_cassette(path: Path, interactions: list[dict[str, Any]]) -> Path:
    path.write_text(
        json.dumps({"version": CASSETTE_VERSION, "interactions": interactions})
    )
    return path


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


class TestLoad:
    def test_from_path_reads_a_valid_cassette(self, tmp_path: Path) -> None:
        p = _write_cassette(
            tmp_path / "c.json",
            [
                {
                    "request": {"method": "GET", "url": "https://x/y", "params": None},
                    "response": {"status_code": 200, "body": {"ok": True}, "headers": {}},
                }
            ],
        )
        player = CassettePlayer.from_path(p)
        assert player.remaining == 1

    def test_rejects_wrong_version(self, tmp_path: Path) -> None:
        p = tmp_path / "c.json"
        p.write_text(json.dumps({"version": 999, "interactions": []}))
        with pytest.raises(CassetteError, match="not a valid cassette"):
            CassettePlayer.from_path(p)

    def test_rejects_missing_interactions(self, tmp_path: Path) -> None:
        p = tmp_path / "c.json"
        p.write_text(json.dumps({"version": CASSETTE_VERSION, "interactions": "nope"}))
        with pytest.raises(CassetteError, match="must be a list"):
            CassettePlayer.from_path(p)

    def test_rejects_malformed_entry(self, tmp_path: Path) -> None:
        p = _write_cassette(tmp_path / "c.json", [{"request": {}}])  # no response
        with pytest.raises(CassetteError, match="missing request/response"):
            CassettePlayer.from_path(p)


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


class TestReplay:
    async def test_get_replays_response(self, tmp_path: Path) -> None:
        p = _write_cassette(
            tmp_path / "c.json",
            [
                {
                    "request": {"method": "GET", "url": "https://x/y", "params": {"q": "1"}},
                    "response": {"status_code": 202, "body": {"a": 1}, "headers": {"h": "v"}},
                }
            ],
        )
        player = CassettePlayer.from_path(p)
        resp = await player.get("https://x/y", params={"q": "1"})
        assert isinstance(resp, CassetteResponse)
        assert resp.status_code == 202
        assert resp.body == {"a": 1}
        player.assert_fully_consumed()

    async def test_replays_in_order(self, tmp_path: Path) -> None:
        p = _write_cassette(
            tmp_path / "c.json",
            [
                {
                    "request": {"method": "GET", "url": "https://x/a", "params": None},
                    "response": {"status_code": 200, "body": {"i": 0}, "headers": {}},
                },
                {
                    "request": {"method": "GET", "url": "https://x/b", "params": None},
                    "response": {"status_code": 200, "body": {"i": 1}, "headers": {}},
                },
            ],
        )
        player = CassettePlayer.from_path(p)
        r0 = await player.get("https://x/a")
        r1 = await player.get("https://x/b")
        assert (r0.body["i"], r1.body["i"]) == (0, 1)
        player.assert_fully_consumed()

    async def test_url_mismatch_raises(self, tmp_path: Path) -> None:
        p = _write_cassette(
            tmp_path / "c.json",
            [
                {
                    "request": {"method": "GET", "url": "https://x/y", "params": None},
                    "response": {"status_code": 200, "body": {}, "headers": {}},
                }
            ],
        )
        player = CassettePlayer.from_path(p)
        with pytest.raises(CassetteMismatchError, match="expected GET"):
            await player.get("https://x/OTHER")

    async def test_params_mismatch_raises_when_strict(self, tmp_path: Path) -> None:
        p = _write_cassette(
            tmp_path / "c.json",
            [
                {
                    "request": {"method": "GET", "url": "https://x/y", "params": {"q": "1"}},
                    "response": {"status_code": 200, "body": {}, "headers": {}},
                }
            ],
        )
        player = CassettePlayer.from_path(p)
        with pytest.raises(CassetteMismatchError, match="params differ"):
            await player.get("https://x/y", params={"q": "2"})

    async def test_params_mismatch_tolerated_when_not_strict(
        self, tmp_path: Path
    ) -> None:
        p = _write_cassette(
            tmp_path / "c.json",
            [
                {
                    "request": {"method": "GET", "url": "https://x/y", "params": {"q": "1"}},
                    "response": {"status_code": 200, "body": {"ok": True}, "headers": {}},
                }
            ],
        )
        player = CassettePlayer.from_path(p, strict_params=False)
        resp = await player.get("https://x/y", params={"q": "different"})
        assert resp.body == {"ok": True}

    async def test_exhaustion_raises(self, tmp_path: Path) -> None:
        p = _write_cassette(tmp_path / "c.json", [])
        player = CassettePlayer.from_path(p)
        with pytest.raises(CassetteExhaustedError):
            await player.get("https://x/y")

    async def test_assert_fully_consumed_flags_leftover(self, tmp_path: Path) -> None:
        p = _write_cassette(
            tmp_path / "c.json",
            [
                {
                    "request": {"method": "GET", "url": "https://x/y", "params": None},
                    "response": {"status_code": 200, "body": {}, "headers": {}},
                }
            ],
        )
        player = CassettePlayer.from_path(p)
        with pytest.raises(CassetteMismatchError, match="not fully consumed"):
            player.assert_fully_consumed()


# ---------------------------------------------------------------------------
# Record
# ---------------------------------------------------------------------------


class TestRecord:
    async def test_records_and_replays_round_trip(self, tmp_path: Path) -> None:
        # Record a session against a stub HTTP.
        stub = _StubHTTP([
            _StubResponse(200, {"page": 1}, {"h": "v"}),
            _StubResponse(200, {"page": 2}, {}),
        ])
        recorder = CassetteRecorder(stub, path=tmp_path / "sess.json")
        r0 = await recorder.get("https://x/a", params={"q": "1"})
        r1 = await recorder.get("https://x/b")
        assert r0.body == {"page": 1}
        assert r1.body == {"page": 2}
        path = recorder.save()
        assert path.exists()

        # Replay against a fresh player -> same responses.
        player = CassettePlayer.from_path(path)
        p0 = await player.get("https://x/a", params={"q": "1"})
        p1 = await player.get("https://x/b")
        player.assert_fully_consumed()
        assert p0.body == {"page": 1}
        assert p1.body == {"page": 2}

    def test_save_writes_stable_json(self, tmp_path: Path) -> None:
        # No requests recorded is a legal (if unusual) session; the file
        # should still be a well-formed cassette that CassettePlayer accepts.
        stub = _StubHTTP([])
        rec = CassetteRecorder(stub, path=tmp_path / "empty.json")
        path = rec.save()
        loaded = json.loads(path.read_text())
        assert loaded == {"version": CASSETTE_VERSION, "interactions": []}
        # Round-trippable.
        CassettePlayer.from_path(path).assert_fully_consumed()
