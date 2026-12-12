"""Release validation must be strict and must never publish automatically."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "packaging" / "release.py"


@pytest.fixture(scope="module")
def release() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_script", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _changelog(tmp_path: Path, *sections: str) -> Path:
    path = tmp_path / "CHANGELOG.md"
    body = "# Changelog\n\n" + "\n\n".join(sections) + "\n"
    path.write_text(body, encoding="utf-8")
    return path


def test_version_tag_mismatch_is_reported(release: ModuleType, tmp_path: Path) -> None:
    changelog = _changelog(
        tmp_path,
        "## 1.1.0\n\n- release\n",
        "## 1.0.0\n\n- first\n",
    )

    issues = release.validate("1.1.0", "v1.0.0", changelog)

    assert issues
    assert any("tag" in issue for issue in issues)


def test_missing_changelog_section_is_reported(
    release: ModuleType, tmp_path: Path
) -> None:
    changelog = _changelog(tmp_path, "## 1.0.0\n\n- first\n")

    issues = release.validate("1.1.0", "v1.1.0", changelog)

    assert issues
    assert any("1.1.0" in issue for issue in issues)


def test_missing_changelog_file_is_reported(
    release: ModuleType, tmp_path: Path
) -> None:
    issues = release.validate("1.1.0", "v1.1.0", tmp_path / "missing.md")

    assert issues


def test_consistent_inputs_pass(release: ModuleType, tmp_path: Path) -> None:
    changelog = _changelog(
        tmp_path,
        "## 1.1.0\n\n- release\n",
        "## 1.0.0\n\n- first\n",
    )

    assert release.validate("1.1.0", "v1.1.0", changelog) == []


def test_main_prints_commands_and_never_publishes(
    release: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: calls.append((args, kwargs))
    )
    changelog = _changelog(tmp_path, "## 1.1.0\n\n- release\n")

    code = release.main(["1.1.0", "v1.1.0", str(changelog)])

    assert code == 0
    assert calls == []
    out = capsys.readouterr().out
    assert "python -m twine upload" in out
    assert "git push" in out


def test_tag_and_ci_precede_the_irreversible_pypi_upload(
    release: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: None)
    changelog = _changelog(tmp_path, "## 1.1.0\n\n- release\n")

    assert release.main(["1.1.0", "v1.1.0", str(changelog)]) == 0

    out = capsys.readouterr().out
    assert out.index("git tag") < out.index("git push") < out.index("twine upload")
    assert "--notes-file" not in out
    assert "--generate-notes" in out

