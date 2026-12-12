"""Tests for the frozen-bundle size guard."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "packaging" / "check_bundle_size.py"


@pytest.fixture(scope="module")
def checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_bundle_size", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)


def test_dir_size_mb_sums_nested_files(checker: ModuleType, tmp_path: Path) -> None:
    _write(tmp_path / "top.bin", 1_000_000)
    _write(tmp_path / "nested" / "deep.bin", 500_000)

    assert checker.dir_size_mb(tmp_path) == pytest.approx(1.5, abs=0.1)


def test_assert_under_passes_within_limit(checker: ModuleType, tmp_path: Path) -> None:
    _write(tmp_path / "small.bin", 10_000)

    checker.assert_under(tmp_path, limit_mb=1)


def test_assert_under_reports_largest_children(
    checker: ModuleType, tmp_path: Path
) -> None:
    _write(tmp_path / "small_module" / "a.bin", 1_000)
    _write(tmp_path / "big_module" / "b.bin", 2_000_000)
    _write(tmp_path / "QtWidgets" / "c.bin", 1_000_000)

    with pytest.raises(AssertionError) as excinfo:
        checker.assert_under(tmp_path, limit_mb=1)

    message = str(excinfo.value)
    assert "big_module" in message
    assert "2." in message
