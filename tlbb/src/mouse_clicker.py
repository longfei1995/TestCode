"""鼠标连点与 Windows 全局热键。注册、改键和注销只在消息线程执行。"""
import ctypes
import os
import threading
from concurrent.futures import Future
from pathlib import Path

import win32api
import win32con
import win32gui
import yaml

from game_param import getWebConfigDir
from keyboard_simulator import KeyboardSimulator, repeatInput, validateInterval
from task_control import waitForThreads


kDefaultClick = dict(button="left", intervalMs=100, start="Ctrl+F11", stop="Ctrl+F12")
kModifiers = {"Ctrl": win32con.MOD_CONTROL, "Alt": win32con.MOD_ALT, "Shift": win32con.MOD_SHIFT}
kHotkeyKeys = [f"F{i}" for i in range(1, 13)] + list("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
kApplyMessage = win32con.WM_APP + 1


def parseHotkey(text):
    if not isinstance(text, str):
        raise ValueError("请输入快捷键")
    *mods, key = [part.strip().upper() for part in text.split("+")]
    names = [name for name in kModifiers if name.upper() in mods]
    if len(names) != len(mods) or key not in kHotkeyKeys or (not names and len(key) == 1):
        raise ValueError("快捷键支持 F1–F12，或 Ctrl、Alt、Shift 与字母、数字、功能键的组合")
    return "+".join([*names, key]), sum(kModifiers[n] for n in names), KeyboardSimulator.kVirtualKeyCode[key]


def validateClick(data):
    if not isinstance(data, dict) or data.get("button") not in ("left", "right"):
        raise ValueError("请选择鼠标左键或右键")
    start = parseHotkey(data.get("start"))[0]
    stop = parseHotkey(data.get("stop"))[0]
    if start == stop:
        raise ValueError("开始和停止快捷键不能相同")
    return dict(button=data["button"], intervalMs=validateInterval(data.get("intervalMs")),
                start=start, stop=stop)


def runClick(config, stop, progress):
    keyboard = KeyboardSimulator()
    # 避免启动组合键尚未松开时触发 Ctrl+单击等操作。
    while any(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in
              (win32con.VK_CONTROL, win32con.VK_MENU, win32con.VK_SHIFT)):
        if stop.wait(0.01):
            return
    count = 0

    def send(hold):
        nonlocal count
        keyboard.clickCurrent(config["button"], stop, hold)
        count += 1
        progress(count=count)

    repeatInput(stop, config["intervalMs"], send)


class ClickHotkeys:
    def __init__(self, tasks, folder=None):
        self.tasks = tasks
        self.path = Path(folder or getWebConfigDir()) / "mouse_click.yaml"
        self.config = kDefaultClick.copy()
        self.registered = {}
        self.pending = {}
        self.commandLock = threading.Lock()
        self.closed = False
        self.thread = None
        self.ready = threading.Event()
        self.error = ""

    def start(self):
        if self.thread is None:
            thread = threading.Thread(target=self._listen, name="连点热键", daemon=True)
            try:
                thread.start()
            except RuntimeError as exc:
                self.error = f"连点热键线程启动失败：{exc}"
                return
            self.thread = thread
        self.ready.wait()

    def save(self, data):
        config = validateClick(data)
        result = Future()
        with self.commandLock:
            if self.closed or not self.thread or not self.thread.is_alive():
                raise ValueError("快捷键服务未启动")
            token = id(result)
            self.pending[token] = (config, result)
            try:
                win32api.PostThreadMessage(self.thread.native_id, kApplyMessage, token, 0)
            except Exception:
                self.pending.pop(token)
                raise
        return result.result()

    def close(self):
        with self.commandLock:
            if not self.thread or not self.thread.is_alive():
                return
            if not self.closed:
                win32api.PostThreadMessage(self.thread.native_id, win32con.WM_QUIT, 0, 0)
                self.closed = True
        waitForThreads([self.thread])

    def _apply(self, config, persist):
        # 先保留原注册，新组合全部成功且写盘成功后再释放废弃热键。
        added = {}
        keys = (config["start"], config["stop"])
        try:
            for name in keys:
                if name in self.registered:
                    continue
                _, mods, vk = parseHotkey(name)
                used = set(self.registered.values()) | set(added.values())
                code = next(i for i in range(1, 5) if i not in used)
                if not ctypes.windll.user32.RegisterHotKey(None, code, mods | win32con.MOD_NOREPEAT, vk):
                    raise ValueError(f"无法注册 {name}，请检查是否已被占用或更换快捷键")
                added[name] = code
            if persist:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temp = self.path.with_suffix(".tmp")
                temp.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
                os.replace(temp, self.path)
        except Exception:
            for code in added.values():
                ctypes.windll.user32.UnregisterHotKey(None, code)
            raise
        for name in set(self.registered) - set(keys):
            ctypes.windll.user32.UnregisterHotKey(None, self.registered.pop(name))
        self.registered.update(added)
        self.config = config
        self.error = ""

    def _listen(self):
        try:
            # 先创建线程消息队列，确保初次注册失败时仍可接收改键请求。
            win32gui.PeekMessage(0, 0, 0, win32con.PM_NOREMOVE)
            try:
                if self.path.exists():
                    self.config = validateClick(yaml.safe_load(self.path.read_text(encoding="utf-8")))
                self._apply(self.config, False)
            except Exception as exc:
                self.error = f"连点热键未启用：{exc}"
            self.ready.set()
            while True:
                ok, msg = win32gui.GetMessage(0, 0, 0)
                if not ok:
                    break
                if msg[1] == kApplyMessage:
                    with self.commandLock:
                        command = self.pending.pop(msg[2], None)
                    if not command:
                        continue
                    config, result = command
                    try:
                        with self.tasks.lock:
                            if "click" in self.tasks.workers:
                                raise ValueError("请先停止连点再修改配置")
                        self._apply(config, True)
                        result.set_result(config)
                    except Exception as exc:
                        result.set_exception(exc)
                elif msg[1] == win32con.WM_HOTKEY:
                    if msg[2] == self.registered.get(self.config["stop"]):
                        self.tasks.stop("click")
                    elif msg[2] == self.registered.get(self.config["start"]):
                        self.tasks.startClick(self.config)
        except Exception as exc:
            self.error = f"连点热键服务已停止：{exc}"
        finally:
            with self.commandLock:
                self.closed = True
                for _, result in self.pending.values():
                    result.set_exception(ValueError("连点热键服务已停止"))
                self.pending.clear()
            self.ready.set()
            self.tasks.stop("click")
            for code in self.registered.values():
                ctypes.windll.user32.UnregisterHotKey(None, code)
            self.registered.clear()
