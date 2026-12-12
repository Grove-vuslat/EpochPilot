from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
ISS_PATH = PACKAGING / "installer" / "epochpilot.iss"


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
    assert "{userpf}\\EpochPilot" in iss_text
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
    assert any(arg.endswith("epochpilot.iss") for arg in args)
    assert result == tmp_path / "out" / "EpochPilot-1.1.0-Setup.exe"


def test_build_requires_inno_setup(
    build_installer: ModuleType, tmp_path: Path
) -> None:
    with pytest.raises(FileNotFoundError):
        build_installer.build(
            tmp_path / "dist", "1.1.0", tmp_path / "out", iscc=str(tmp_path / "missing.exe")
        )


def test_cli_builds_the_installer(
    build_installer: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_iscc = tmp_path / "ISCC.exe"
    fake_iscc.write_text("", encoding="utf-8")
    calls: dict[str, list[str]] = {}

    def fake_run(args: list[str], check: bool) -> None:
        calls["args"] = args

    monkeypatch.setattr(build_installer.subprocess, "run", fake_run)

    exit_code = build_installer.main(
        ["prog", str(tmp_path / "dist"), "1.1.0", str(tmp_path / "out"), str(fake_iscc)]
    )

    assert exit_code == 0
    assert "/DMyAppVersion=1.1.0" in calls["args"]


def test_cli_fails_when_inno_setup_is_missing(build_installer: ModuleType, tmp_path: Path) -> None:
    exit_code = build_installer.main(
        ["prog", str(tmp_path / "dist"), "1.1.0", str(tmp_path / "out"), str(tmp_path / "missing.exe")]
    )

    assert exit_code == 1


def test_script_entry_point_fails_loudly_without_inno_setup(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(PACKAGING / "build_installer.py"),
            str(tmp_path / "dist"),
            "1.1.0",
            str(tmp_path / "out"),
            str(tmp_path / "missing.exe"),
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1, result.stderr


def test_iscc_falls_back_to_the_standard_install_locations(
    build_installer: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = tmp_path / "Inno Setup 6" / "ISCC.exe"
    candidate.parent.mkdir(parents=True)
    candidate.write_text("", encoding="utf-8")
    monkeypatch.setattr(build_installer.shutil, "which", lambda _name: None)

    assert build_installer._resolve_iscc("ISCC.exe", candidates=[candidate]) == str(candidate)


def test_explicit_iscc_path_is_not_replaced_by_standard_locations(
    build_installer: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = tmp_path / "Inno Setup 6" / "ISCC.exe"
    candidate.parent.mkdir(parents=True)
    candidate.write_text("", encoding="utf-8")
    monkeypatch.setattr(build_installer.shutil, "which", lambda _name: None)

    with pytest.raises(FileNotFoundError):
        build_installer._resolve_iscc(str(tmp_path / "missing.exe"), candidates=[candidate])
