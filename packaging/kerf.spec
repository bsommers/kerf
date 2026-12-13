# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec: one folder holding both commands, `kerf` (CLI) and `kerf-gui` (windowed).
#
#   uv sync --locked --group build
#   uv run --group build pyinstaller --noconfirm --distpath dist --workpath build/pyinstaller packaging/kerf.spec
#
# Output: dist/kerf/{kerf,kerf-gui}[.exe] plus the shared libraries. Run it from the repo root.
# The bundles are unsigned (no secrets are used); see docs/user/installation.md.
from pathlib import Path

root = Path(SPECPATH).resolve().parent
datas = [(str(root / "kerf" / "data"), "kerf/data")]
# Test and lint tooling never ships (the CLI preview renders through Qt, so PySide6 stays in both).
excludes = ["tkinter", "pytest", "hypothesis", "mypy", "ruff"]

cli = Analysis(
    [str(root / "packaging" / "entry" / "kerf_cli.py")],
    pathex=[str(root)],
    datas=datas,
    excludes=excludes,
    noarchive=False,
)
gui = Analysis(
    [str(root / "packaging" / "entry" / "kerf_gui.py")],
    pathex=[str(root)],
    datas=datas,
    excludes=excludes,
    noarchive=False,
)

# kerf imports only QtCore/QtGui/QtWidgets. PyInstaller still collects every Qt library the
# plugins link against; drop the ones nothing here can load (QML/Quick, PDF, translations, the
# GTK theme plugin and the system libraries only it pulls in). Qt falls back to its own style.
_DROP = (
    "libQt6Qml", "libQt6Quick", "libQt6Pdf", "libQt6OpenGL", "libQt6VirtualKeyboard", "libqtvirtualkeyboardplugin",
    "libQt6Svg", "libqpdf", "libqsvg", "libqgtk3", "libgtk-3", "libgdk-3", "libglycin",
    "PySide6/Qt/translations", "PySide6/QtNetwork", "libQt6Network",
    "libtinysparql", "libxml2", "libicudata.so.78", "libicuuc.so.78", "libgdk_pixbuf", "libpango",
    "libcairo", "libjson-glib",
)


def _keep(entry):
    return not any(token in entry[0] for token in _DROP)


for _a in (cli, gui):
    _a.binaries = [b for b in _a.binaries if _keep(b)]
    _a.datas = [d for d in _a.datas if _keep(d)]

MERGE((cli, "kerf", "kerf"), (gui, "kerf-gui", "kerf-gui"))

cli_pyz = PYZ(cli.pure)
gui_pyz = PYZ(gui.pure)

cli_exe = EXE(
    cli_pyz,
    cli.scripts,
    [],
    exclude_binaries=True,
    name="kerf",
    console=True,
    upx=False,
)
gui_exe = EXE(
    gui_pyz,
    gui.scripts,
    [],
    exclude_binaries=True,
    name="kerf-gui",
    console=False,
    upx=False,
)
COLLECT(
    cli_exe,
    cli.binaries,
    cli.datas,
    gui_exe,
    gui.binaries,
    gui.datas,
    upx=False,
    name="kerf",
)
