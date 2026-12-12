from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
ISS_PATH = PACKAGING / "installer" / "training_controller.iss"


def _load_build_installer() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "build_installer_under_test", PACKAGING / "build_installer.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def build_installer() -> ModuleType:
    return _load_build_installer()


@pytest.fixture()
def iss_text() -> str:
    return ISS_PATH.read_text(encoding="utf-8")


def test_installer_is_per_user_and_64_bit(iss_text: str) -> None:
    assert "PrivilegesRequired=lowest" in iss_text
    assert "{userpf}\\TrainingController" in iss_text
    assert "ArchitecturesAllowed=x64compatible" in iss_text


def test_installer_never_touches_user_data(iss_text: str) -> None:
    assert "%APPDATA%" not in iss_text
    assert "[InstallDelete]" not in iss_text


def test_installer_has_no_hardcoded_drive_paths(iss_text: str) -> None:
    assert re.search(r"[A-Za-z]:\\", iss_text) is None


def test_installer_uses_only_bundled_languages(iss_text: str) -> None:
    # ChineseSimplified.isl ships separately from Inno Setup, so ISCC would fail.
    assert "ChineseSimplified" not in iss_text


def test_installer_shows_the_license(iss_text: str) -> None:
    assert "LicenseFile=" in iss_text


def test_build_copies_license_into_dist(
    build_installer: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_iscc = tmp_path / "ISCC.exe"
    fake_iscc.write_text("", encoding="utf-8")
    monkeypatch.setattr(build_installer.subprocess, "run", lambda *a, **k: None)
    dist = tmp_path / "dist"

    build_installer.build(dist, "1.1.0", tmp_path / "out", iscc=str(fake_iscc))

    license_text = (dist / "LICENSE").read_text(encoding="utf-8")
    assert license_text.lstrip().startswith("Apache License")



def test_build_passes_version_and_spec_to_iscc(
    build_installer: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_iscc = tmp_path / "ISCC.exe"
    fake_iscc.write_text("", encoding="utf-8")
    calls: dict[str, list[str]] = {}

    def fake_run(args: list[str], check: bool) -> None:
        calls["args"] = args

    monkeypatch.setattr(build_installer.subprocess, "run", fake_run)
    result = build_installer.build(
        tmp_path / "dist", "1.1.0", tmp_path / "out", iscc=str(fake_iscc)
    )

    args = calls["args"]
    assert "/DMyAppVersion=1.1.0" in args
    assert any(arg.endswith("training_controller.iss") for arg in args)
    assert result == tmp_path / "out" / "TrainingController-1.1.0-Setup.exe"


def test_build_requires_inno_setup(
    build_installer: ModuleType, tmp_path: Path
) -> None:
    with pytest.raises(FileNotFoundError):
        build_installer.build(
            tmp_path / "dist", "1.1.0", tmp_path / "out", iscc=str(tmp_path / "missing.exe")
        )
