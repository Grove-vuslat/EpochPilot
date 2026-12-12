# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for the Windows desktop controller (one-folder build)."""

import sys
from pathlib import Path

SPEC_DIR = Path(SPECPATH).resolve()
ROOT = SPEC_DIR.parent
sys.path.insert(0, str(SPEC_DIR))
from pyinstaller_common import ENTRY_REL, EXCLUDES, HIDDENIMPORTS, prune_toc  # noqa: E402

a = Analysis(
    [str(ROOT / ENTRY_REL)],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[],
    hiddenimports=HIDDENIMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
)
binaries, datas = prune_toc(a.binaries, a.datas)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TrainingController",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    binaries,
    datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TrainingController",
)
