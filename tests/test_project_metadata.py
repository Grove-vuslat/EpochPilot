from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/Grove-vuslat/TCP_GroveApp"


def _pyproject() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)


def test_project_declares_apache_license() -> None:
    data = _pyproject()
    assert data["project"]["license"] == {"text": "Apache-2.0"}
    assert data["tool"]["setuptools"]["license-files"] == ["LICENSE"]


def test_project_declares_readme_classifiers_and_urls() -> None:
    project = _pyproject()["project"]
    assert project["readme"] == "README.md"
    assert (ROOT / project["readme"]).is_file()
    classifiers = set(project["classifiers"])
    assert "License :: OSI Approved :: Apache Software License" in classifiers
    assert "Operating System :: Microsoft :: Windows" in classifiers
    assert "Programming Language :: Python :: 3.11" in classifiers
    for key in ("Homepage", "Source"):
        assert project["urls"][key] == REPO_URL
    assert project["urls"]["Bug Tracker"] == f"{REPO_URL}/issues"


def test_license_file_contains_apache_text() -> None:
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in text
    assert "Version 2.0, January 2004" in text
