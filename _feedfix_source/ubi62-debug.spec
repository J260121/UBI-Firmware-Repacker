# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = ['lzallright', 'lzo', 'zstandard', 'cryptography']
hiddenimports += collect_submodules('ubireader')
hiddenimports += collect_submodules('PySquashfsImage')


a = Analysis(
    ['app.py'],
    pathex=['.', 'vendor', 'shims'],
    binaries=[],
    datas=[('repacker-source.zip', '.'), ('sqfs-tools', 'sqfs-tools'), ('dts-tools', 'dts-tools')],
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
    [],
    exclude_binaries=True,
    name='ubi62-debug',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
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
    upx_exclude=[],
    name='ubi62-debug',
)
