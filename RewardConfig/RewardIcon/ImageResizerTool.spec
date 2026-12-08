# -*- mode: python ; coding: utf-8 -*-
"""
图片分辨率自动调整工具 PyInstaller 相对路径打包配置。
所有路径均相对于当前 .spec 所在目录（RewardIcon），移动 TikTokConfig 目录后仍可直接打包。
"""

a = Analysis(
    ['image_resizer_tool.py'],
    pathex=['.'],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['numpy', 'psutil', 'setuptools', 'pkg_resources', 'unittest', 'pydoc'],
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
    name='ImageResizerTool',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
