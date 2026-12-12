from __future__ import annotations

import json
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from training_controller.services import update_service as us
from training_controller.services.update_service import UpdateInfo, UpdateService

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)


class _Response:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _service(tmp_path: Path, **kwargs) -> UpdateService:
    kwargs.setdefault("now", lambda: NOW)
    return UpdateService("1.1.0", "o/r", tmp_path / "cache.json", **kwargs)


def _patch(monkeypatch, *, payload=None, error=None) -> list:
    calls: list = []

    def fake_urlopen(request, timeout):
        calls.append(request)
        if error is not None:
            raise error
        return _Response(payload)

    monkeypatch.setattr(us.urllib.request, "urlopen", fake_urlopen)
    return calls


def test_newer_release_returns_update_info(tmp_path, monkeypatch):
    calls = _patch(monkeypatch, payload={"tag_name": "v1.2.0", "html_url": "https://example/r"})

    info = _service(tmp_path).check()

    assert info == UpdateInfo(current="1.1.0", latest="1.2.0", url="https://example/r")
    assert len(calls) == 1
    cache = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
    assert cache["latest"] == "v1.2.0"


@pytest.mark.parametrize("tag", ["v1.1.0", "v1.0.9"])
def test_same_or_older_release_returns_none(tmp_path, monkeypatch, tag):
    _patch(monkeypatch, payload={"tag_name": tag, "html_url": "https://example/r"})
    assert _service(tmp_path).check() is None


def test_network_error_returns_none(tmp_path, monkeypatch):
    _patch(monkeypatch, error=urllib.error.URLError("offline"))
    assert _service(tmp_path).check() is None


def test_rate_limit_returns_none(tmp_path, monkeypatch):
    error = urllib.error.HTTPError("https://api", 403, "rate limit", None, None)
    _patch(monkeypatch, error=error)
    assert _service(tmp_path).check() is None


def test_unparseable_tag_returns_none(tmp_path, monkeypatch):
    _patch(monkeypatch, payload={"tag_name": "nightly", "html_url": "https://example/r"})
    assert _service(tmp_path).check() is None


def test_fresh_cache_skips_http(tmp_path, monkeypatch):
    cache = tmp_path / "cache.json"
    cache.write_text(
        json.dumps(
            {
                "checked_at": (NOW - timedelta(hours=1)).isoformat(),
                "latest": "v9.9.9",
                "url": "https://example/old",
            }
        ),
        encoding="utf-8",
    )
    calls = _patch(monkeypatch, error=AssertionError("must not hit the network"))

    info = _service(tmp_path).check()

    assert calls == []
    assert info == UpdateInfo(current="1.1.0", latest="9.9.9", url="https://example/old")


def test_stale_cache_refetches_and_rewrites(tmp_path, monkeypatch):
    cache = tmp_path / "cache.json"
    cache.write_text(
        json.dumps(
            {
                "checked_at": (NOW - timedelta(hours=25)).isoformat(),
                "latest": "v9.9.9",
                "url": "https://example/old",
            }
        ),
        encoding="utf-8",
    )
    _patch(monkeypatch, payload={"tag_name": "v1.2.0", "html_url": "https://example/new"})

    info = _service(tmp_path).check()

    assert info == UpdateInfo(current="1.1.0", latest="1.2.0", url="https://example/new")
    rewritten = json.loads(cache.read_text(encoding="utf-8"))
    assert rewritten["latest"] == "v1.2.0"
    assert rewritten["url"] == "https://example/new"
