"""Check GitHub for a newer release. Only prompts; never downloads or installs."""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

CACHE_TTL = timedelta(hours=24)
API_TEMPLATE = "https://api.github.com/repos/{repo}/releases/latest"


@dataclass(frozen=True)
class UpdateInfo:
    current: str
    latest: str
    url: str


def _parse_version(text: str) -> tuple[int, int, int] | None:
    raw = text.strip()
    if raw[:1] in ("v", "V"):
        raw = raw[1:]
    parts = raw.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


class UpdateService:
    def __init__(
        self,
        current_version: str,
        repo: str,
        cache_path: Path,
        *,
        timeout_s: float = 5.0,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.current_version = current_version
        self.repo = repo
        self.cache_path = Path(cache_path)
        self.timeout_s = timeout_s
        self._now = now or (lambda: datetime.now(timezone.utc))

    def check(self) -> UpdateInfo | None:
        try:
            cached = self._read_cache()
            if cached is not None and self._is_fresh(cached):
                return self._build_info(cached.get("latest", ""), cached.get("url", ""))
            payload = self._fetch()
            if payload is None:
                return None
            tag = payload.get("tag_name", "")
            url = payload.get("html_url", "")
            self._write_cache(tag, url)
            return self._build_info(tag, url)
        except Exception:
            return None

    def _now_utc(self) -> datetime:
        value = self._now()
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    def _build_info(self, tag: Any, url: Any) -> UpdateInfo | None:
        if not isinstance(tag, str) or not isinstance(url, str) or not url:
            return None
        latest = _parse_version(tag)
        current = _parse_version(self.current_version)
        if latest is None or current is None or latest <= current:
            return None
        return UpdateInfo(
            current=self.current_version,
            latest=f"{latest[0]}.{latest[1]}.{latest[2]}",
            url=url,
        )

    def _is_fresh(self, cached: dict) -> bool:
        checked_at = cached.get("checked_at")
        if not isinstance(checked_at, str):
            return False
        try:
            moment = datetime.fromisoformat(checked_at)
        except ValueError:
            return False
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return self._now_utc() - moment < CACHE_TTL

    def _read_cache(self) -> dict | None:
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _write_cache(self, tag: str, url: str) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {"checked_at": self._now_utc().isoformat(), "latest": tag, "url": url}
                ),
                encoding="utf-8",
            )
            tmp.replace(self.cache_path)
        except OSError:
            pass

    def _fetch(self) -> dict | None:
        request = urllib.request.Request(
            API_TEMPLATE.format(repo=self.repo),
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"training-controller/{self.current_version}",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload if isinstance(payload, dict) else None
