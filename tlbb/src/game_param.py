import os
import sys

kMaps = ("雪原", "苗人洞", "汗血岭")


def getBasePath():
    """返回源码目录或 PyInstaller 资源目录。"""
    if getattr(sys, 'frozen', False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def getWebConfigDir():
    """可写档案与只读发布资源分开。"""
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DouziAssistant")


def getWebIndex():
    baseDir = getBasePath()
    if getattr(sys, "frozen", False):
        return os.path.join(baseDir, "web", "index.html")
    return os.path.normpath(os.path.join(baseDir, "..", "web", "dist", "index.html"))
