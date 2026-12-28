"""Windows 窗口身份、客户区几何与单窗口采集。采集本身不切换前台。"""
import ctypes
import os
import threading
import time
from concurrent.futures import Future
from ctypes import wintypes
from dataclasses import dataclass

import cv2
import numpy as np
import win32gui
import win32process
from PIL import ImageGrab

from return_vision import Observe, Uncertain
from task_control import checkStopped

kCaptureRetrySeconds = 5


def enableDpi():
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


def listWindows():
    items = []

    def collect(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if pid == os.getpid():
                return True
            _, _, width, height = win32gui.GetClientRect(hwnd)
            title = win32gui.GetWindowText(hwnd)
            if title and width >= 480 and height >= 320:
                items.append(dict(hwnd=hwnd, pid=pid, title=title[:100], width=width, height=height))
        except win32gui.error:
            pass  # 枚举过程中窗口可能被关闭。
        return True

    win32gui.EnumWindows(collect, None)
    return sorted(items, key=lambda w: "天龙" not in w["title"])


@dataclass(frozen=True)
class Geometry:
    x: int
    y: int
    width: int
    height: int
    dpi: int


def geometry(hwnd, pid):
    if not win32gui.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        raise Uncertain("绑定窗口已关闭，请重新绑定")
    if win32gui.IsIconic(hwnd) or not win32gui.IsWindowVisible(hwnd):
        raise Observe("窗口已最小化或隐藏，请先还原")
    _, _, w, h = win32gui.GetClientRect(hwnd)
    if w < 480 or h < 320:
        raise Observe("游戏窗口过小，请放大窗口")
    return Geometry(*win32gui.ClientToScreen(hwnd, (0, 0)), w, h,
                    ctypes.windll.user32.GetDpiForWindow(wintypes.HWND(hwnd)))


def clientCrop(hwnd, bounds, pixels):
    h, w = pixels.shape[:2]
    if (bounds.width, bounds.height) == (w, h):
        return pixels
    frame = wintypes.RECT()
    # WGC 画面可能含标题栏，不能将外框原点当作客户区原点。
    rects = [win32gui.GetWindowRect(hwnd)]
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(frame),
                                                 ctypes.sizeof(frame)) == 0:
        rects.append((frame.left, frame.top, frame.right, frame.bottom))
    for left, top, right, bottom in rects:
        if (right-left, bottom-top) != (w, h):
            continue
        x, y = bounds.x-left, bounds.y-top
        if x >= 0 and y >= 0 and x+bounds.width <= w and y+bounds.height <= h:
            return pixels[y:y+bounds.height, x:x+bounds.width]
    return None


@dataclass
class Shot:
    image: np.ndarray
    bounds: Geometry
    source: str
    stamp: float


class WindowChanged(Observe):
    """采集期间窗口发生变化，需丢弃旧画面。"""


class WindowCapture:
    def __init__(self, hwnd, pid, stop=None):
        self.hwnd = hwnd
        self.pid = pid
        self.stop = stop
        self.control = None
        self.frameLock = threading.Lock()
        self.request = None
        self.closed = False
        self.retryAt = 0
        self.lastTime = None
        self.reason = ""

    def bounds(self):
        return geometry(self.hwnd, self.pid)

    def _start(self):
        from windows_capture import WindowsCapture
        capture = WindowsCapture(cursor_capture=False, window_hwnd=self.hwnd)

        @capture.event
        def on_frame_arrived(frame, capture_control):
            stamp = time.monotonic()
            with self.frameLock:
                request = self.request
                if request is None or frame.timespan == self.lastTime:
                    return
                self.request = None
                self.lastTime = frame.timespan
            # 复制耗时可能超过本次超时。结果只能送回原请求，不能覆盖下一帧。
            try:
                pixels = frame.frame_buffer[:, :, :3].copy()
            except Exception as exc:
                request.set_exception(Observe(f"复制窗口画面失败：{exc}"))
            else:
                request.set_result((pixels, stamp))

        @capture.event
        def on_closed():
            self._markClosed()

        self.control = capture.start_free_threaded()

    def _markClosed(self):
        with self.frameLock:
            self.closed = True
            request, self.request = self.request, None
        if request is not None:
            request.set_result(None)

    def _waitFrame(self, deadline):
        with self.frameLock:
            if self.closed:
                return None
            self.request = request = Future()
        try:
            while True:
                checkStopped(self.stop)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                try:
                    return request.result(timeout=min(remaining, 0.1))
                except TimeoutError:
                    continue
        finally:
            with self.frameLock:
                if self.request is request:
                    self.request = None

    def take(self):
        checkStopped(self.stop)
        bounds = self.bounds()
        if self.control is None and not self.closed and time.monotonic() >= self.retryAt:
            try:
                self._start()
            except Exception as exc:
                # windows-capture 的原生启动错误也可能以普通 Exception 抛出。
                self.reason = f"窗口捕获启动失败：{exc}"
                self.retryAt = time.monotonic() + kCaptureRetrySeconds
        if self.control is not None:
            # 新建或缩放窗口时首帧可能只有标题栏，短暂等待下一帧。
            deadline = time.monotonic() + 1.2
            while time.monotonic() < deadline:
                try:
                    result = self._waitFrame(deadline)
                except TimeoutError:
                    self.reason = "等待新画面超时"
                    break
                except Observe as exc:
                    self.reason = str(exc)
                    break
                checkStopped(self.stop)
                if result is None or self.closed:
                    self.reason = "窗口捕获已关闭"
                    break
                frame, stamp = result
                crop = clientCrop(self.hwnd, bounds, frame)
                if bounds != self.bounds():
                    raise WindowChanged("捕获期间窗口尺寸或位置变化，请重新定位")
                if crop is not None and crop[4:-4:4, 4:-4:4].std() > 2:
                    self.reason = ""
                    return Shot(crop, bounds, "窗口捕获", stamp)
                self.reason = f"画面尺寸或内容无效：{frame.shape[:2]} / {bounds.width}×{bounds.height}"
        # 桌面截图仅限已在前台的完整可见客户区。
        checkStopped(self.stop)
        if win32gui.GetForegroundWindow() != self.hwnd:
            return None
        x, y, w, h = bounds.x, bounds.y, bounds.width, bounds.height
        for point in ((x+1, y+1), (x+w-2, y+1), (x+1, y+h-2), (x+w-2, y+h-2), (x+w//2, y+h//2)):
            if win32gui.GetAncestor(win32gui.WindowFromPoint(point), 2) != self.hwnd:
                return None
        checkStopped(self.stop)
        stamp = time.monotonic()
        rgb = np.asarray(ImageGrab.grab(bbox=(x, y, x+w, y+h), all_screens=True))
        if self.bounds() != bounds:
            raise WindowChanged("前台截图期间窗口发生变化，请重新定位")
        if win32gui.GetForegroundWindow() != self.hwnd or rgb.std() < 2:
            return None
        return Shot(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), bounds, "前台截图", stamp)

    def close(self):
        self._markClosed()
        control, self.control = self.control, None
        if control is not None:
            control.stop()
