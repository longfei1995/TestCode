"""限定到单个已绑定窗口的输入与可取消等待。"""
import ctypes
import time
from contextlib import contextmanager
from ctypes import wintypes
from functools import partial

import win32api
import win32con
import win32gui

from keyboard_simulator import KeyboardSimulator
from return_vision import Observe, ReturnVision, Uncertain, kOcr
from role_config import kDefaultFrameTimeout
from task_control import Stopped, checkStopped
from window_capture import WindowCapture, WindowChanged


class MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extraInfo", ctypes.c_size_t)]


class InputPacket(ctypes.Structure):
    # INPUT 的联合体中，MOUSEINPUT 是最大成员；保留原生指针对齐。
    _fields_ = [("type", wintypes.DWORD), ("mouse", MouseInput)]


def sendMouseButton(flags, stop=None):
    """返回 Windows 是否接受鼠标事件；接受不等于游戏处理。"""
    send = ctypes.WinDLL("user32", use_last_error=True).SendInput
    send.argtypes = [wintypes.UINT, ctypes.POINTER(InputPacket), ctypes.c_int]
    send.restype = wintypes.UINT
    packet = InputPacket(0, MouseInput(0, 0, 0, flags, 0, 0))
    ctypes.set_last_error(0)
    if flags == win32con.MOUSEEVENTF_LEFTDOWN:
        checkStopped(stop)
    if send(1, ctypes.byref(packet), ctypes.sizeof(packet)) != 1:
        error = ctypes.get_last_error()
        action = "按下" if flags == win32con.MOUSEEVENTF_LEFTDOWN else "释放"
        detail = f"（Windows 错误 {error}）" if error else ""
        raise Uncertain(f"Windows 未接受前台鼠标{action}{detail}，请检查焦点与游戏、助手的运行权限")


class FrameExpired(Observe):
    """输入前的时效检查未通过，必须重新采集并重新判断。"""


class FocusLost(Observe):
    """即使角色死亡或换图，也要先等待前台窗口归属恢复。"""


class GameIO:
    def __init__(self, hwnd, pid, stop, report, mutex):
        self.hwnd = hwnd
        self.stop = stop
        self.report = report
        self.mutex = mutex
        self.camera = WindowCapture(hwnd, pid, stop)
        self.ocr = partial(kOcr, stop=stop)
        self.keyboard = KeyboardSimulator()
        self.shot = None
        self.view = None
        self.mountIcon = None
        self.foreground = False
        self.frameTimeout = kDefaultFrameTimeout

    def wait(self, seconds=0):
        if self.stop.wait(seconds):
            raise Stopped()

    @contextmanager
    def exclusive(self):
        self.wait()
        if not self.mutex.acquire(blocking=False):
            self.report("等待其他角色完成输入")
            while not self.mutex.acquire(timeout=0.1):
                self.wait()
        try:
            self.wait()
            yield
        finally:
            self.mutex.release()

    def activate(self):
        self.wait()
        self.camera.bounds()
        if win32gui.GetForegroundWindow() != self.hwnd:
            self.report("尝试激活游戏窗口以便前台操作")
            checkStopped(self.stop)
            try:
                win32gui.SetForegroundWindow(self.hwnd)
            except win32gui.error:
                pass
            self.wait(0.32)
        if win32gui.GetForegroundWindow() != self.hwnd:
            raise FocusLost("无法切换前台，请手动激活游戏", self.hasFocus)

    def hasFocus(self, view):
        return win32gui.GetForegroundWindow() == self.hwnd

    def unobstructed(self, point):
        if not self.hasFocus(self.view):
            return False
        bounds = self.shot.bounds
        x, y = point
        if not (0 <= x < bounds.width and 0 <= y < bounds.height):
            return False
        return win32gui.GetAncestor(win32gui.WindowFromPoint((bounds.x+x, bounds.y+y)), 2) == self.hwnd

    def capture(self):
        try:
            return self.camera.take()
        except WindowChanged:
            self.report("窗口发生变化，等待稳定后重新定位")
            self.wait(0.25)
            return self.camera.take()

    def _frontCapture(self):
        # 学习坐骑等只读复核也可能请求前台，统一在可重入输入锁内切换并采集。
        with self.exclusive():
            self.activate()
            self.foreground = True
            return self.capture()

    def see(self, front=False, passive=False):
        self.wait()
        # 采集失败时不能把上一帧当作本次失败画面。
        self.view = self.shot = None
        if passive:
            # 观察时不激活窗口，不占输入锁，也不走会切换前台的采集回退。
            self.foreground = False
            self.shot = self.camera.take()
        else:
            self.shot = self._frontCapture() if front else self.capture()
            if self.shot is None:
                self.shot = self._frontCapture()
        if self.shot is None:
            raise Observe(f"{self.camera.reason or '窗口画面不可用'}，请还原窗口并检查遮挡")
        self.wait()
        self.view = ReturnVision(self.shot.image, ocr=self.ocr, mountIcon=self.mountIcon)
        return self.view

    def check(self):
        self.wait()
        if self.shot is None or self.camera.bounds() != self.shot.bounds:
            self.view = None
            raise WindowChanged("窗口位置、尺寸或缩放发生变化，等待窗口稳定")
        if self.foreground and win32gui.GetForegroundWindow() != self.hwnd:
            raise FocusLost("操作中前台窗口发生变化，请切回游戏", self.hasFocus)
        age = time.monotonic() - self.shot.stamp
        if age > self.frameTimeout:
            self.view = None
            raise FrameExpired(f"识别画面已过期（已用 {age:.1f} 秒，时限 {self.frameTimeout} 秒），已取消本次输入")
        checkStopped(self.stop)
        return age

    def key(self, key):
        age = self.check()
        try:
            self.keyboard.tapKey(key, self.hwnd, self.stop, 0.1)
            return age
        except win32api.error as exc:
            if exc.winerror == 5:
                raise Uncertain(f"系统拒绝发送按键 {key}，请检查游戏和助手的运行权限是否一致") from exc
            raise Uncertain("无法发送按键 " + key) from exc

    def unchanged(self, box):
        """耗时识别后再采一帧比对静态控件，不能用新截图延长原输入画面的时限。"""
        self.check()
        fresh = self.camera.take()
        self.check()
        if fresh is None or fresh.bounds != self.shot.bounds:
            raise Observe("点击前无法复核同一窗口画面")
        if not (0 <= box.x < box.x+box.w <= fresh.bounds.width
                and 0 <= box.y < box.y+box.h <= fresh.bounds.height):
            raise Uncertain("复核目标不在游戏客户区内")
        region = (slice(box.y, box.y+box.h), slice(box.x, box.x+box.w))
        return (fresh.image[region] == self.shot.image[region]).all()

    def click(self, point, double=False):
        if not self.foreground:
            raise Uncertain("鼠标点击仅支持前台，请先激活游戏并重新采集画面")
        age = self.check()
        x, y = point
        bounds = self.shot.bounds
        if not (0 <= x < bounds.width and 0 <= y < bounds.height):
            raise Uncertain("目标不在游戏客户区内")
        # 只点击已核实归属的目标，禁止先盲点标题栏。
        screen = (bounds.x+x, bounds.y+y)
        for _ in range(2 if double else 1):
            self.check()
            if win32gui.GetAncestor(win32gui.WindowFromPoint(screen), 2) != self.hwnd:
                raise FocusLost("目标被其他窗口遮挡，请移开遮挡", lambda v: self.unobstructed(point))
            checkStopped(self.stop)
            try:
                win32api.SetCursorPos(screen)
            except win32api.error as exc:
                raise Uncertain(f"Windows 无法移动前台鼠标至 {screen}（SetCursorPos：{exc.winerror}），未发送点击") from exc
            self.wait(0.06)
            self.check()
            if win32api.GetCursorPos() != screen:
                raise FocusLost("鼠标已移动，请保持游戏在前台", lambda v: self.unobstructed(point))
            if win32gui.GetAncestor(win32gui.WindowFromPoint(screen), 2) != self.hwnd:
                raise FocusLost("目标被其他窗口遮挡，请移开遮挡", lambda v: self.unobstructed(point))
            checkStopped(self.stop)
            sendMouseButton(win32con.MOUSEEVENTF_LEFTDOWN, self.stop)
            try:
                self.wait(0.055)
            finally:
                sendMouseButton(win32con.MOUSEEVENTF_LEFTUP)
            self.wait(0.09)
        self.report(f"Windows 已接受前台鼠标事件 · 客户区 {point} / 屏幕 {screen} · {self.shot.source} / DPI {bounds.dpi} · 画面 {age:.2f}s")

    def number(self, point, value):
        self.click(point)
        self.wait(0.1)
        self.key("END")
        for _ in range(3):
            self.key("BACKSPACE")
        for digit in str(value):
            self.check()
            try:
                win32api.PostMessage(self.hwnd, win32con.WM_CHAR, ord(digit), 0)
            except win32api.error as exc:
                raise Uncertain("坐标输入失败") from exc
            self.wait(0.065)

    def close(self):
        self.camera.close()
