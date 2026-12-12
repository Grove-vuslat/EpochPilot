from __future__ import annotations

import tomllib
from pathlib import Path

from training_controller.version import __version__

ROOT = Path(__file__).resolve().parents[1]


def test_version_is_semver_and_matches_release() -> None:
    assert __version__ == "1.1.0"


def test_pyproject_reads_version_from_single_source() -> None:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        data = tomllib.load(fh)
    assert "version" not in data["project"]
    assert data["project"]["dynamic"] == ["version"]
    assert data["tool"]["setuptools"]["dynamic"]["version"] == {
        "attr": "training_controller.version.__version__"
    }


def test_app_uses_version_module() -> None:
    source = (ROOT / "src" / "training_controller" / "app.py").read_text(encoding="utf-8")
    assert "setApplicationVersion(__version__)" in source
    assert '"1.0.0"' not in source
