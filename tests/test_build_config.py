from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
WORKFLOW = ROOT / ".github" / "workflows" / "build.yml"


def test_platform_specs_share_the_same_entry_point() -> None:
    common = (PACKAGING / "pyinstaller_common.py").read_text(encoding="utf-8")
    assert "training_controller" in common
    assert "app.py" in common
    for name in ("windows.spec", "macos.spec", "linux.spec"):
        text = (PACKAGING / name).read_text(encoding="utf-8")
        assert "pyinstaller_common" in text
        assert "ENTRY_REL" in text


def test_macos_bundles_app_and_linux_collects_onedir() -> None:
    assert "BUNDLE(" in (PACKAGING / "macos.spec").read_text(encoding="utf-8")
    assert "COLLECT(" in (PACKAGING / "linux.spec").read_text(encoding="utf-8")


def test_workflow_covers_all_three_platforms() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    for runner in ("windows-latest", "macos-latest", "ubuntu-latest"):
        assert runner in text
    assert "'v*'" in text
    assert "workflow_dispatch" in text
    assert "pytest -q" in text


def test_workflow_smoke_runs_the_bundle_offscreen() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "QT_QPA_PLATFORM" in text
    assert "offscreen" in text
    assert "packaging/smoke_test.py" in text


def test_workflow_builds_the_windows_installer() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "innosetup" in text.lower()
    assert "packaging/build_installer.py" in text


def test_workflow_macos_archive_preserves_symlinks() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "ditto" in text


def test_workflow_artifacts_carry_the_version() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "steps.version.outputs.version" in text


def test_workflow_ships_the_license() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "LICENSE" in text

