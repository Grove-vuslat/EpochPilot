"""Launch a built bundle headlessly and wait until it writes its database."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QStandardPaths

APP_NAME = "Training Process Controller"
ORG_NAME = "TrainingController"

EXE_BY_PLATFORM = {
    "windows": Path("dist/TrainingController/TrainingController.exe"),
    "macos": Path("dist/TrainingController.app/Contents/MacOS/TrainingController"),
    "linux": Path("dist/TrainingController/TrainingController"),
}


def database_path() -> Path:
    app = QCoreApplication.instance() or QCoreApplication([])
    QCoreApplication.setApplicationName(APP_NAME)
    QCoreApplication.setOrganizationName(ORG_NAME)
    location = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppDataLocation
    )
    base = Path(location) if location else Path.home() / ".training-controller"
    del app
    return base / "controller.db"


def _set_aside_database(db: Path) -> Path | None:
    """Move any existing database (and stale sidecars) out of the way.

    Returns the backup path when a database already existed, so a developer's
    real history is restored after the smoke run.
    """
    for suffix in ("-wal", "-shm"):
        sidecar = db.with_name(db.name + suffix)
        if sidecar.exists():
            sidecar.unlink()
    if db.exists():
        backup = db.with_name(db.name + ".smoke-backup")
        db.replace(backup)
        return backup
    return None


def _restore_database(db: Path, backup: Path | None) -> None:
    for suffix in ("", "-wal", "-shm"):
        candidate = db.with_name(db.name + suffix)
        if candidate.exists():
            candidate.unlink()
    if backup is not None and backup.exists():
        backup.replace(db)


def wait_for_database(exe: Path, timeout_s: float = 20.0) -> bool:
    db = database_path()
    backup = _set_aside_database(db)
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    proc = subprocess.Popen([str(exe)], env=env)
    try:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if db.exists():
                return True
            if proc.poll() is not None:
                return False
            time.sleep(0.2)
        return False
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        _restore_database(db, backup)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in EXE_BY_PLATFORM:
        print(f"usage: {argv[0]} windows|macos|linux", file=sys.stderr)
        return 2
    exe = EXE_BY_PLATFORM[argv[1]]
    if not exe.is_file():
        print(f"bundle not found: {exe}", file=sys.stderr)
        return 1
    if not wait_for_database(exe):
        print(f"bundle did not write controller.db: {exe}", file=sys.stderr)
        return 1
    print("smoke ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
