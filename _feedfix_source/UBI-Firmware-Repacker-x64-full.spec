# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = ['kernel_workspace', 'overlay_workspace', 'ubi_writer', 'cancel', 'package_manager', 'opkg_feed', 'netutil']
hiddenimports += collect_submodules('ubireader')
hiddenimports += collect_submodules('PySquashfsImage')


a = Analysis(
    ['app.py'],
    pathex=['.', 'vendor', 'shims'],
    binaries=[],
    datas=[('repacker-source.zip', '.'), ('sqfs-tools', 'sqfs-tools'), ('dts-tools', 'dts-tools'), ('shims', '.')],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['cryptography', 'lzallright', 'lzo', 'zstandard', 'lz4'],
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
    name='UBI-Firmware-Repacker-x64-full',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir='.',
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

