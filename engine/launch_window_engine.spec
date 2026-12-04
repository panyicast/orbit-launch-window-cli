# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 5.13.2 spec for standalone SMART Launch Window CLI engine."""

from pathlib import Path

ENGINE_ROOT = Path(SPECPATH).resolve()
SRC_DIR = ENGINE_ROOT / "src"
ENTRY_SCRIPT = ENGINE_ROOT / "engine_cli.py"

if not ENTRY_SCRIPT.is_file():
    raise SystemExit(f"launch_window_engine.spec: missing entry script {ENTRY_SCRIPT}")

excludes = [
    "scipy",
    "spiceypy",
    "PySide2",
    "PySide6",
    "PyQt5",
    "PyQt6",
    "shiboken2",
    "shiboken6",
    "matplotlib",
    "tkinter",
    "pandas",
    "astropy",
    "PyOpenGL",
    "pyqtgraph",
    "reportlab",
    "pytest",
    "PIL",
    "Pillow",
    "IPython",
    "jupyter",
]

hiddenimports = [
    "smart.compat",
    "smart.runtime_paths",
    "smart.services.time_utils",
    "smart.services.launch_window_config",
    "smart.services.launch_window_geometry",
    "smart.services.launch_window_scanner",
    "smart.services.launch_window",
]

a = Analysis(
    [str(ENTRY_SCRIPT)],
    pathex=[str(SRC_DIR)],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="smart-launch-window-engine",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="smart-launch-window-engine",
)
