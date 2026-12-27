"""限定到单个已绑定窗口的输入与可取消等待。"""
import time
from contextlib import contextmanager

import win32api
import win32con
import win32gui

from keyboard_simulator import KeyboardSimulator
from return_vision import ReturnVision, Uncertain
from role_config import kDefaultFrameTimeout
from window_capture import WindowCapture, WindowChanged


class Stopped(Exception):
    pass


class FrameExpired(Uncertain):
    """输入前的时效检查未通过，必须重新采集并重新判断。"""


class GameIO:
    def __init__(self, hwnd, pid, stop, report, mutex):
        self.hwnd = hwnd
        self.stop = stop
        self.report = report
        self.mutex = mutex
        self.camera = WindowCapture(hwnd, pid)
        self.keyboard = KeyboardSimulator()
        self.shot = None
        self.view = None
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
            self.report("后台无法确认，尝试切至前台")
            try:
                win32gui.SetForegroundWindow(self.hwnd)
            except win32gui.error:
                pass
            self.wait(0.32)
        if win32gui.GetForegroundWindow() != self.hwnd:
            raise Uncertain("无法切换前台，请手动激活游戏再试")

    def capture(self):
        try:
            return self.camera.take()
        except WindowChanged:
            self.report("窗口发生变化，等待稳定后重新定位")
            self.wait(0.25)
            return self.camera.take()

    def see(self, front=False):
        self.wait()
        # 采集失败时不能把上一帧当作本次失败画面。
        self.view = self.shot = None
        if front:
            self.activate()
            self.foreground = True
        self.shot = self.capture()
        if self.shot is None:
            with self.exclusive():
                self.activate()
                self.foreground = True
                self.shot = self.capture()
            if self.shot is None:
                raise Uncertain(f"{self.camera.reason or '窗口画面不可用'}，请还原窗口并检查遮挡")
        self.wait()
        self.view = ReturnVision(self.shot.image)
        return self.view

    def check(self):
        self.wait()
        if self.shot is None or self.camera.bounds() != self.shot.bounds:
            self.view = None
            raise Uncertain("窗口位置、尺寸或缩放发生变化，请重新定位")
        if self.foreground and win32gui.GetForegroundWindow() != self.hwnd:
            raise Uncertain("操作中前台窗口发生变化")
        age = time.monotonic() - self.shot.stamp
        if age > self.frameTimeout:
            self.view = None
            raise FrameExpired(f"识别画面已过期（已用 {age:.1f} 秒，时限 {self.frameTimeout} 秒），已取消本次输入")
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

    def click(self, point, double=False):
        self.check()
        x, y = point
        bounds = self.shot.bounds
        if not (0 <= x < bounds.width and 0 <= y < bounds.height):
            raise Uncertain("目标不在游戏客户区内")
        if not self.foreground:
            pos = win32api.MAKELONG(x, y)
            events = [win32con.WM_LBUTTONDOWN]
            if double:
                events.append(win32con.WM_LBUTTONDBLCLK)
            for event in events:
                self.check()
                win32api.PostMessage(self.hwnd, event, win32con.MK_LBUTTON, pos)
                try:
                    self.wait(0.06)
                finally:
                    win32api.PostMessage(self.hwnd, win32con.WM_LBUTTONUP, 0, pos)
                self.wait(0.08)
            return
        # 只点击已核实归属的目标，禁止先盲点标题栏。
        screen = (bounds.x+x, bounds.y+y)
        for _ in range(2 if double else 1):
            self.check()
            if win32gui.GetAncestor(win32gui.WindowFromPoint(screen), 2) != self.hwnd:
                raise Uncertain("目标被其他窗口遮挡")
            win32api.SetCursorPos(screen)
            self.check()
            if win32api.GetCursorPos() != screen:
                raise Uncertain("鼠标已移动")
            if win32gui.GetAncestor(win32gui.WindowFromPoint(screen), 2) != self.hwnd:
                raise Uncertain("目标被其他窗口遮挡")
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            try:
                self.wait(0.055)
            finally:
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            self.wait(0.09)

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
