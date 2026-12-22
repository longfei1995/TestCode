from dataclasses import dataclass
import os
import sys
import yaml

def getBasePath():
    """获取exe所在的路径，兼容开发环境和打包后的环境"""
    # 判断是否是打包后的环境
    if getattr(sys, 'frozen', False):
        # 打包后的环境
        if hasattr(sys, '_MEIPASS'):
            # onefile模式：从临时资源目录读取
            base_path = getattr(sys, '_MEIPASS')
        else:
            # onedir模式：从可执行文件所在目录读取
            base_path = os.path.dirname(sys.executable)
    else:
        # 开发环境，在脚本同目录查找
        base_path = os.path.dirname(os.path.abspath(__file__))
    
    return base_path

# 全局路径常量
kBaseDir = getBasePath()

# 资源文件目录：打包后与 exe 同级（根目录），开发环境指向 ../res/
if getattr(sys, 'frozen', False):
    kResDir = kBaseDir
else:
    kResDir = os.path.normpath(os.path.join(kBaseDir, "..", "res"))


def getWebConfigDir():
    """新版将可写档案与只读发布资源分开。"""
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DouziAssistant")


def getWebIndex():
    if getattr(sys, "frozen", False):
        return os.path.join(kResDir, "web", "index.html")
    return os.path.normpath(os.path.join(kBaseDir, "..", "web", "dist", "index.html"))


@dataclass(frozen=True)
class Bbox:
    left: int = 0
    top: int = 0
    right: int = 0
    bottom: int = 0


@dataclass
class DefaultKeyConfig:
    pet_attack: str = "F5"
    horse: str = "F10"


kDefaultKey = DefaultKeyConfig()


def loadKeyConfig():
    """从 key_setting.yaml 加载按键配置，若文件不存在则保持默认值"""
    config_path = os.path.join(kResDir, "key_setting.yaml")
    if not os.path.exists(config_path):
        return
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if not isinstance(data, dict):
            return
        for field in ("pet_attack", "horse"):
            if field in data and isinstance(data[field], str):
                setattr(kDefaultKey, field, data[field])

    except (OSError, yaml.YAMLError, UnicodeError):
        pass


loadKeyConfig()
