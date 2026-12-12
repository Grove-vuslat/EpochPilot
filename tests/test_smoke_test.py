"""The bundle smoke test must never destroy the developer's real database."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "packaging" / "smoke_test.py"


@pytest.fixture(scope="module")
def smoke() -> ModuleType:
    spec = importlib.util.spec_from_file_location("smoke_test_under_test", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_existing_database_is_restored_after_smoke(
    smoke: ModuleType, tmp_path: Path
) -> None:
    db = tmp_path / "controller.db"
    db.write_bytes(b"precious-history")
    (tmp_path / "controller.db-wal").write_bytes(b"wal")
    (tmp_path / "controller.db-shm").write_bytes(b"shm")

    backup = smoke._set_aside_database(db)
    assert backup is not None
    assert not db.exists()
    assert not (tmp_path / "controller.db-wal").exists()
    assert not (tmp_path / "controller.db-shm").exists()

    db.write_bytes(b"smoke-run-data")
    smoke._restore_database(db, backup)

    assert db.read_bytes() == b"precious-history"
    assert not backup.exists()


def test_generated_database_is_removed_when_none_existed(
    smoke: ModuleType, tmp_path: Path
) -> None:
    db = tmp_path / "controller.db"

    backup = smoke._set_aside_database(db)
    assert backup is None
    db.write_bytes(b"smoke-run-data")

    smoke._restore_database(db, backup)
    assert not db.exists()
