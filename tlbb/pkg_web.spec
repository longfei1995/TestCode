# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = [
    ('web/dist', 'web'),
    ('res/icon.ico', '.'),
    ('res/version_history.txt', '.'),
    ('res/img_src/auto_return', 'img_src/auto_return'),
]
datas += collect_data_files('rapidocr_onnxruntime')
analysis = Analysis(
    ['src/start_web.py'], pathex=['src'],
    datas=datas, binaries=collect_dynamic_libs('onnxruntime'),
    hiddenimports=['webview.platforms.winforms', 'webview.platforms.edgechromium',
                   'windows_capture', 'win32timezone', 'clr', 'pythonnet'],
    excludes=['PyQt5', 'PyQt6', 'PySide6', 'tkinter', 'matplotlib', 'IPython'],
    noarchive=False,
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name='DouziAssistant',
          console=False, icon='res/icon.ico', upx=False)
coll = COLLECT(exe, analysis.binaries, analysis.datas, name='DouziAssistant', upx=False)
