"""单个角色的后台按键循环，不激活窗口或使用截图。"""
import re

from keyboard_simulator import KeyboardSimulator, repeatInput, validateInterval
from window_capture import geometry


kSequenceKeys = set(KeyboardSimulator.kVirtualKeyCode) - {
    "SHIFT", "CTRL", "ALT", "WIN", "LSHIFT", "RSHIFT", "LCTRL", "RCTRL",
    "LALT", "RALT", "CAPSLOCK", "NUMLOCK", "SCROLLLOCK", "PAUSE", "PRINTSCREEN", "~",
}


def parseSequence(text):
    if not isinstance(text, str):
        raise ValueError("按键序列必须是文本")
    keys = [key for key in re.split(r"[\s,，]+", text.strip().upper()) if key]
    for i, key in enumerate(keys, 1):
        if key not in kSequenceKeys:
            raise ValueError(f"第 {i} 个按键「{key}」无效，请用空格分隔单键")
    return keys


def validateAutoKey(data):
    if not isinstance(data, dict):
        raise ValueError("自动按键配置无效")
    return dict(sequence=" ".join(parseSequence(data.get("sequence"))),
                intervalMs=validateInterval(data.get("intervalMs")))


def runAutoKey(config, hwnd, pid, stop, progress):
    keys = parseSequence(config["sequence"])
    if not keys:
        raise ValueError("请输入按键序列")
    keyboard = KeyboardSimulator()
    count = 0

    def send(hold):
        nonlocal count
        geometry(hwnd, pid)
        if stop.is_set():
            return
        key = keys[count % len(keys)]
        keyboard.tapKey(key, hwnd, stop, hold)
        count += 1
        progress(currentKey=key, cycles=count // len(keys))

    repeatInput(stop, config["intervalMs"], send)
