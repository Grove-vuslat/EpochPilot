"""Shared PyInstaller settings used by every platform spec."""

ENTRY_REL = "src/training_controller/app.py"

HIDDENIMPORTS = [
    "apscheduler.triggers.date",
    "apscheduler.executors.pool",
    "apscheduler.jobstores.memory",
]

EXCLUDES = [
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
]
