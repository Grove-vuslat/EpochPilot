"""Validate a release and print the publishing commands a human must run.

This script never pushes, tags, uploads or creates releases itself.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "src" / "training_controller" / "version.py"
REPO_SLUG = "Grove-vuslat/TCP_GroveApp"


def _read_version() -> str:
    spec = importlib.util.spec_from_file_location("_tpc_release_version", VERSION_FILE)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot read {VERSION_FILE}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.__version__


def validate(version: str, tag: str, changelog: Path) -> list[str]:
    issues: list[str] = []
    expected_tag = f"v{version}"
    if tag != expected_tag:
        issues.append(f"tag {tag!r} does not match version {version!r} (expected {expected_tag!r})")
    if not changelog.is_file():
        issues.append(f"changelog not found: {changelog}")
    else:
        text = changelog.read_text(encoding="utf-8")
        if not re.search(rf"^## {re.escape(version)}(\s|$)", text, re.MULTILINE):
            issues.append(f"changelog has no '## {version}' section")
    return issues


def _commands(version: str, tag: str) -> list[str]:
    return [
        "python -m pip wheel . --no-deps -w dist/release",
        "python -m pip wheel sdk/python --no-deps -w dist/release",
        "python -m twine upload dist/release/training_controller-*.whl "
        "dist/release/training_debugger-*.whl   # 需要你自己的 PyPI API Token",
        f"git tag {tag}",
        f"git push origin {tag}   # 触发 GitHub Actions 构建三平台安装包",
        f"gh release create {tag} --title {version} "
        f"--notes-file docs/release/RELEASE_NOTES-{version}.md   # 上传安装包资产",
        f"打开 https://github.com/{REPO_SLUG}/releases 核对产物并发布说明",
    ]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    version = args[0] if args else _read_version()
    tag = args[1] if len(args) > 1 else f"v{version}"
    changelog = Path(args[2]) if len(args) > 2 else ROOT / "CHANGELOG.md"

    issues = validate(version, tag, changelog)
    if issues:
        print(f"release check failed for {version}:", file=sys.stderr)
        for issue in issues:
            print(f"  - {issue}", file=sys.stderr)
        return 1

    print(f"release check passed for {version} ({tag}).")
    print("The script will not publish anything. Run these steps yourself:")
    for command in _commands(version, tag):
        print(f"  {command}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
