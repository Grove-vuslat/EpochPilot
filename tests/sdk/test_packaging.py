from __future__ import annotations

import ast
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SDK_ROOT = ROOT / "sdk" / "python"
SDK_PKG = SDK_ROOT / "training_debugger"


def _pyproject() -> dict:
    with (SDK_ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)


def test_sdk_package_metadata() -> None:
    project = _pyproject()["project"]
    assert project["name"] == "training-debugger"
    assert project["version"] == "1.0.0"
    assert project["requires-python"] == ">=3.11"
    assert project["dependencies"] == []
    assert project["license"] == {"text": "Apache-2.0"}


def test_sdk_package_discovery_covers_training_debugger() -> None:
    find = _pyproject()["tool"]["setuptools"]["packages"]["find"]
    assert find["where"] == ["."]
    assert find["include"] == ["training_debugger*"]


def test_sdk_ships_the_apache_license() -> None:
    license_path = SDK_ROOT / "LICENSE"
    assert license_path.is_file()
    assert license_path.read_text(encoding="utf-8").lstrip().startswith("Apache License")
    assert _pyproject()["tool"]["setuptools"]["license-files"] == ["LICENSE"]


def test_sdk_imports_without_repo_paths(tmp_path: Path) -> None:
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONPATH"] = str(SDK_ROOT)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from training_debugger import RunConfig, TrainingDebugger, TrainingStopped; print('ok')",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_sdk_depends_only_on_stdlib() -> None:
    allowed = set(sys.stdlib_module_names) | {"__future__"}
    offenders: list[tuple[str, str]] = []
    for path in sorted(SDK_PKG.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] not in allowed:
                        offenders.append((path.name, alias.name))
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module.split(".")[0] not in allowed:
                    offenders.append((path.name, node.module))
    assert offenders == []
