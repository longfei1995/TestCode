import os
import sys


def getBasePath():
    """返回源码目录或 PyInstaller 资源目录。"""
    if getattr(sys, 'frozen', False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


kBaseDir = getBasePath()
if getattr(sys, 'frozen', False):
    kResDir = kBaseDir
else:
    kResDir = os.path.normpath(os.path.join(kBaseDir, "..", "res"))


def getWebConfigDir():
    """可写档案与只读发布资源分开。"""
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DouziAssistant")


def getWebIndex():
    if getattr(sys, "frozen", False):
        return os.path.join(kResDir, "web", "index.html")
    return os.path.normpath(os.path.join(kBaseDir, "..", "web", "dist", "index.html"))
