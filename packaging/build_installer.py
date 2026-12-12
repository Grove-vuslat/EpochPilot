"""Build the Windows installer with Inno Setup."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ISS_PATH = Path(__file__).resolve().parent / "installer" / "training_controller.iss"
LICENSE_PATH = Path(__file__).resolve().parent.parent / "LICENSE"


def _resolve_iscc(iscc: str) -> str:
    found = shutil.which(iscc)
    if found:
        return found
    candidate = Path(iscc)
    if candidate.is_file():
        return str(candidate)
    raise FileNotFoundError(
        f"ISCC not found: {iscc!r}. Install Inno Setup 6 or pass an explicit path."
    )


def build(
    dist_dir: Path, version: str, out_dir: Path, iscc: str = "ISCC.exe"
) -> Path:
    iscc_path = _resolve_iscc(iscc)
    dist_dir = Path(dist_dir)
    dist_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(LICENSE_PATH, dist_dir / "LICENSE")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            iscc_path,
            f"/DMyAppVersion={version}",
            f"/DSourceDir={Path(dist_dir).resolve()}",
            f"/O{out_dir}",
            str(ISS_PATH),
        ],
        check=True,
    )
    return out_dir / f"TrainingController-{version}-Setup.exe"
