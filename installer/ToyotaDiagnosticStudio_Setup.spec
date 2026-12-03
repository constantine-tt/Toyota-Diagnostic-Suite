# -*- mode: python ; coding: utf-8 -*-
import os

ROOT = os.path.dirname(SPECPATH)
ASSETS = os.path.join(ROOT, 'desktop', 'assets')

a = Analysis(
    [os.path.join(SPECPATH, 'installer.py')],
    pathex=[SPECPATH],
    binaries=[],
    datas=[
        (os.path.join(ASSETS, 'toyota_logo.ico'), '.'),
        (os.path.join(ASSETS, 'toyota_logo.png'), '.'),
        (os.path.join(SPECPATH, 'app_payload.zip'), '.'),
    ],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='TDS_Setup',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=True,
    icon=[os.path.join(ASSETS, 'toyota_logo.ico')],
)
