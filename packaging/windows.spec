# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for the Windows desktop controller (one-folder build)."""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
ENTRY = SRC / "training_controller" / "app.py"

hiddenimports = [
    "apscheduler.triggers.date",
    "apscheduler.executors.pool",
    "apscheduler.jobstores.memory",
]

a = Analysis(
    [str(ENTRY)],
    pathex=[str(SRC)],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "pytestqt",
        "_pytest",
        "tkinter",
        "torch",
        "torchvision",
        "pandas",
        "scipy",
        "matplotlib",
        "networkx",
        "numba",
        "onnxruntime",
        "pyarrow",
        "triton",
        "llvmlite",
        "sympy",
        "fsspec",
        "PIL",
        "lxml",
        "cryptography",
        "tensorboard",
        "sklearn",
    ],
    noarchive=False,
)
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
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TrainingController",
)
