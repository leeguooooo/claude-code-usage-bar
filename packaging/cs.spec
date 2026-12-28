# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the standalone `cs` binary.

Build from the repo root:

    pip install pyinstaller
    pyinstaller packaging/cs.spec --noconfirm

Produces an onedir bundle at dist/cs/ with the executable at dist/cs/cs. The
bundle still has zero runtime dependencies, but it deliberately does *not* use
PyInstaller onefile: ``cs render`` is invoked every second, and onefile extracts
its Python runtime into a fresh ``_MEI*`` directory on every invocation. If the
status-line host kills a slow startup, PyInstaller never reaches its cleanup
handler and those directories accumulate indefinitely.

The desktop HUD (`cs hud`) is bundled in the macOS onedir release, including its
PyObjC frameworks. Linux excludes those platform-specific modules.
"""
import os, sys
from PyInstaller.utils.hooks import (collect_data_files, collect_submodules,
                                     copy_metadata)

SPEC_DIR = os.path.dirname(os.path.abspath(SPECPATH))
SRC = os.path.join(SPEC_DIR, "src")
PKG = os.path.join(SRC, "claude_statusbar")

# Bundle the non-Python package data the code reads via Path(__file__).parent,
# plus the dist metadata so `importlib.metadata.version("claude-statusbar")`
# (updater.get_current_version) resolves the real version, not the 0.0.0 fallback.
datas = [
    (os.path.join(PKG, "promotions.json"), "claude_statusbar"),
    (os.path.join(PKG, "commands"), "claude_statusbar/commands"),
    (os.path.join(PKG, "skills"), "claude_statusbar/skills"),
]
datas += copy_metadata("claude-statusbar")
# certifi's cacert.pem — PyInstaller ships libssl but no CA store, and the
# bundled OpenSSL's compile-time cert path doesn't exist on user machines.
# packaging/pyi_entry.py points SSL_CERT_FILE at this on startup.
datas += collect_data_files("certifi")

# Modules that are only referenced as strings in `[sys.executable, "-m", ...]`
# self-spawns, so PyInstaller's import graph might miss them.
hiddenimports = [
    "certifi",
    "claude_statusbar.cli",
    "claude_statusbar.core",
    "claude_statusbar.daemon",
    "claude_statusbar.render_worker",
    "claude_statusbar.updater",
    "claude_statusbar._git_refresh",
    "claude_statusbar._balance_refresh",
    "claude_statusbar._ip_risk_refresh",
    "claude_statusbar.ocs",
    "claude_statusbar.shikigami",
    "claude_statusbar.cleanup",
]

# The HUD (`cs hud`) is macOS-only (PyObjC). On darwin we bundle it INTO the
# binary so `curl … install.sh | bash` gives the user the floating desktop panel
# from the same zero-dependency executable — no pip, no venv, and it rides the
# binary's own auto-update. On Linux there is no PyObjC, so the HUD modules stay
# excluded there. `claude_monitor` (optional fast path) always runs in a separate
# interpreter, so it's excluded on every platform.
if sys.platform == "darwin":
    # pyobjc loads many framework submodules dynamically; collect_submodules
    # pulls the ones PyInstaller's static graph would otherwise miss.
    hiddenimports += [
        "claude_statusbar.hud",
        "claude_statusbar.hud_data",
        "objc",
        "AppKit",
        "Quartz",
        "Foundation",
        "Cocoa",
        "PyObjCTools",
    ]
    hiddenimports += collect_submodules("PyObjCTools")
    excludes = ["claude_monitor"]
else:
    excludes = [
        "claude_statusbar.hud",
        "claude_statusbar.hud_data",
        "objc",
        "Quartz",
        "AppKit",
        "Cocoa",
        "Foundation",
        "PyObjCTools",
        "claude_monitor",
    ]

a = Analysis(
    [os.path.join(SPEC_DIR, "packaging", "pyi_entry.py")],
    pathex=[SRC],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="cs",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=True,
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
    name="cs",
)
