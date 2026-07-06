# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：千伴智能员工

入口：launcher/launcher_pyside.py
- 主进程启动 PySide6 主窗口
- 通过 exe 自身重入方式拉起后端 uvicorn 子进程

依赖收集（--collect-all）：
  PySide6, cv2, langchain_core, langchain_openai, tiktoken, uiautomator2, adbutils

数据目录：gui, dy, mode1-5, backend, launcher, settings.json, icon.ico
排除死代码：streamlit, pywebview, frontend, Dtestsmo12
"""
import os
from PyInstaller.utils.hooks import collect_all

PROJECT_ROOT = os.path.abspath('.')

# 需要完整收集的第三方包（含数据文件 / 子模块）
_collect_pkgs = [
    'PySide6',
    'cv2',
    'langchain_core',
    'langchain_openai',
    'tiktoken',
    'uiautomator2',
    'adbutils',
]

datas = [
    ('settings.json', '.'),
    ('icon.ico', '.'),
    # 资源目录：themes / images / svg 等 PySide6 运行时按相对路径加载
    ('gui', 'gui'),
    ('dy', 'dy'),
    ('backend', 'backend'),
    ('launcher', 'launcher'),
    ('mode1', 'mode1'),
    ('mode2', 'mode2'),
    ('mode3', 'mode3'),
    ('mode4', 'mode4'),
    ('mode5', 'mode5'),
]
binaries = []
hidden_imports = ['PySide6.QtSvgWidgets', 'PySide6.QtSvg']

for pkg in _collect_pkgs:
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hidden_imports += h

a = Analysis(
    ['launcher/launcher_pyside.py'],
    pathex=[PROJECT_ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['streamlit', 'pywebview', 'pytest',
              # 仅保留 PySide6 作为 Qt 绑定，排除环境里同时安装的其它 Qt 绑定
              'PyQt5', 'PyQt6', 'PyQt2', 'qtpy'],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='千伴智能员工',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,           # GUI 应用，不弹控制台
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='icon.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='千伴智能员工',
)
