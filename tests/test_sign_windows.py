from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
README = ROOT / "README.md"


def _load_sign_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "sign_windows_under_test", PACKAGING / "sign_windows.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def sign_module() -> ModuleType:
    return _load_sign_module()


def test_missing_credentials_skip_signing(
    sign_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        sign_module.subprocess, "run", lambda *args, **kwargs: calls.append(args)
    )
    assert sign_module.sign(tmp_path / "app.exe") is False
    assert calls == []


def test_configured_credentials_invoke_signtool(
    sign_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, list[str]] = {}

    def fake_run(args: list[str], check: bool) -> None:
        captured["args"] = args

    monkeypatch.setattr(sign_module.subprocess, "run", fake_run)
    exe = tmp_path / "app.exe"
    exe.write_text("", encoding="utf-8")

    assert sign_module.sign(exe, pfx="cert.pfx", password="secret") is True

    args = captured["args"]
    for token in (
        "sign",
        "/fd",
        "SHA256",
        "/tr",
        "http://timestamp.digicert.com",
        "/f",
        "cert.pfx",
        "/p",
        "secret",
        str(exe),
    ):
        assert token in args


def test_missing_signtool_is_not_fatal(
    sign_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(sign_module.subprocess, "run", boom)
    assert sign_module.sign(tmp_path / "app.exe", pfx="cert.pfx", password="secret") is False


def test_env_credentials_are_used(
    sign_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, list[str]] = {}

    def fake_run(args: list[str], check: bool) -> None:
        captured["args"] = args

    monkeypatch.setattr(sign_module.subprocess, "run", fake_run)
    monkeypatch.setenv("TPC_SIGN_PFX", "env-cert.pfx")
    monkeypatch.setenv("TPC_SIGN_PFX_PASSWORD", "env-secret")

    assert sign_module.sign(tmp_path / "app.exe") is True
    assert "env-cert.pfx" in captured["args"]
    assert "env-secret" in captured["args"]


def test_cli_signs_the_given_executable(
    sign_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sign_module.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setenv("TPC_SIGN_PFX", "env-cert.pfx")
    monkeypatch.setenv("TPC_SIGN_PFX_PASSWORD", "env-secret")

    assert sign_module.main(["prog", str(tmp_path / "app.exe")]) == 0


def test_cli_without_credentials_reports_skipped(
    sign_module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TPC_SIGN_PFX", raising=False)
    monkeypatch.delenv("TPC_SIGN_PFX_PASSWORD", raising=False)

    assert sign_module.main(["prog", str(tmp_path / "app.exe")]) == 2


def test_readme_explains_unsigned_install() -> None:
    text = README.read_text(encoding="utf-8")
    assert "未知发布者" in text
    assert "仍要运行" in text
