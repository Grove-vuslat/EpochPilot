"""Build the Windows installer with Inno Setup."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ISS_PATH = Path(__file__).resolve().parent / "installer" / "epochpilot.iss"
LICENSE_PATH = Path(__file__).resolve().parent.parent / "LICENSE"
STANDARD_ISCC_LOCATIONS = (
    Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
    Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
)


def _resolve_iscc(iscc: str, candidates: tuple[Path, ...] | list[Path] = STANDARD_ISCC_LOCATIONS) -> str:
    found = shutil.which(iscc)
    if found:
        return found
    explicit = Path(iscc)
    if explicit.is_file():
        return str(explicit)
    if explicit.name != iscc:
        raise FileNotFoundError(
            f"ISCC not found: {iscc!r}. Install Inno Setup 6 or pass an explicit path."
        )
    for path in candidates:
        if path.is_file():
            return str(path)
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
    return out_dir / f"EpochPilot-{version}-Setup.exe"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)[1:]
    if len(args) < 3:
        print(
            "usage: build_installer.py <dist_dir> <version> <out_dir> [iscc]",
            file=sys.stderr,
        )
        return 2
    dist_dir, version, out_dir = args[:3]
    iscc = args[3] if len(args) > 3 else "ISCC.exe"
    try:
        installer = build(Path(dist_dir), version, Path(out_dir), iscc=iscc)
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"installer build failed: {exc}", file=sys.stderr)
        return 1
    print(installer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
