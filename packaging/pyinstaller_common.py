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

# Qt pieces the controller never loads: QML/Quick runtime, the virtual-keyboard
# input plugin, PDF image support, QtTest, Qt translations, QtNetwork/TLS (the
# update check uses urllib) and the software OpenGL fallback. pyqtgraph imports
# the optional Qt modules behind try/except, so removing them cannot break
# start-up — except the OpenGL bindings, which pyqtgraph imports eagerly, so
# those stay in the bundle.
UNUSED_BUNDLE_SUBSTRINGS = [
    "Qt6Qml",
    "Qt6Quick",
    "Qt6VirtualKeyboard",
    "Qt6Pdf",
    "Qt6Test",
    "QtTest",
    "Qt6Svg",
    "QtSvg",
    "Qt6Network",
    "QtNetwork",
    "translations",
    "platforminputcontexts",
    "plugins/tls",
    "networkinformation",
    "opengl32sw",
    "libcrypto-3-x64",
    "libssl-3-x64",
    "qpdf",
    "Designer",
    "Wayland",
    "lupdate",
    "qmlls",
    "qmlformat",
]


def prune_toc(binaries, datas):
    def keep(entry):
        name = entry[0].replace("\\", "/")
        return not any(part in name for part in UNUSED_BUNDLE_SUBSTRINGS)

    return (
        [entry for entry in binaries if keep(entry)],
        [entry for entry in datas if keep(entry)],
    )

