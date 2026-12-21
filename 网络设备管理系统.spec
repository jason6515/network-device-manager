# -*- mode: python ; coding: utf-8 -*-
import os

block_cipher = None

base_dir = os.path.abspath('.')

a = Analysis(
    ['app.py'],
    pathex=[base_dir],
    binaries=[],
    datas=[
        (os.path.join(base_dir, 'web', 'templates'), 'web/templates'),
        (os.path.join(base_dir, 'web', 'static'), 'web/static'),
    ],
    hiddenimports=[
        'web',
        'web.app',
        'core',
        'core.database',
        'core.logger',
        'core.notifier',
        'core.scheduler',
        'core.device_connector',
        'core.excel_importer',
        'core.network_probe',
        'core.config_engine',
        'core.topology',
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
    [],
    exclude_binaries=True,
    name='网络设备管理系统',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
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
    upx=True,
    upx_exclude=[],
    name='网络设备管理系统',
)
