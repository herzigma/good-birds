# -*- mode: python ; coding: utf-8 -*-

block_cipher = None
import platform
import os

# Only bundle the local ExifTool executable and files on Windows.
# On macOS/Linux, the app will fall back to the system-installed exiftool.
added_datas = [
    ('good_birds/yolox_tiny.onnx', 'good_birds'),
    ('good_birds/yolox_LICENSE.txt', 'good_birds'),
]
if platform.system() == "Windows":
    if os.path.exists("good_birds/exiftool.exe"):
        added_datas.append(('good_birds/exiftool.exe', '.'))
    if os.path.exists("good_birds/exiftool_files"):
        added_datas.append(('good_birds/exiftool_files', 'exiftool_files'))

a = Analysis(
    ['good_birds/cli.py'],
    pathex=[],
    binaries=[],
    datas=added_datas,
    hiddenimports=[
        'rawpy',
        'cv2',
        'rich',
        'pkg_resources.extern.packaging.version',
        'pkg_resources.extern.packaging.specifiers',
        'pkg_resources.extern.packaging.requirements',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 
        'unittest', 
        'pydoc',
        'matplotlib',
        'PyQt5',
        'PyQt6',
        'PySide2',
        'PySide6'
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='good-birds',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
