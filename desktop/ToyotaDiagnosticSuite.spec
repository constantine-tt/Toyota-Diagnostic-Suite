# -*- mode: python ; coding: utf-8 -*-
import os

ROOT = os.path.dirname(SPECPATH)
SRC = os.path.join(SPECPATH, 'src')
ASSETS = os.path.join(SPECPATH, 'assets')

a = Analysis(
    [os.path.join(SRC, 'toyota_studio.py')],
    pathex=[SRC],
    binaries=[],
    datas=[
        (os.path.join(ASSETS, 'toyota_logo.ico'), '.'),
        (os.path.join(ASSETS, 'toyota_logo.png'), '.'),
        (os.path.join(ROOT, 'data', 'templates', 'logging_presets.json'), 'templates'),
        (os.path.join(ROOT, 'data', 'templates', 'pid_definitions.json'), 'templates'),
        (os.path.join(ROOT, 'installer', 'drivers', 'xhorse_driver'), 'xhorse_driver'),
    ],
    hiddenimports=[
        'toyota_i18n',
        'toyota_logger',
        'toyota_dtc',
        'toyota_active_tests',
        'toyota_analyzer',
        'toyota_enhanced',
        'toyota_gps_api',
        'toyota_catalog',
        'toyota_vehicles',
        'toyota_adapter',
        'toyota_can',
        'toyota_customize',
        'toyota_gui_extensions',
        'toyota_updater',
        'toyota_probe',
        'toyota_app_log',
    ],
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
    name='Toyota Diagnostic Studio',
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
    icon=[os.path.join(ASSETS, 'toyota_logo.ico')],
)
