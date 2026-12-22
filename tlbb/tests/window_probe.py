"""手动运行的 Windows 采集检查。仅创建自己的屏幕外窗口，不发送输入和激活窗口。"""
import sys
import threading
import time
from pathlib import Path
import os

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import win32api
import win32con
import win32gui

from window_capture import WindowCapture, enableDpi


def probe():
    enableDpi()
    clazz = win32gui.WNDCLASS()
    clazz.hInstance = win32api.GetModuleHandle(None)
    clazz.lpszClassName = "DouziCaptureProbe"

    def paint(hwnd):
        width = win32gui.GetClientRect(hwnd)[2]
        screen = win32gui.GetDC(0)
        dc = win32gui.CreateCompatibleDC(screen)
        bitmap = win32gui.CreateCompatibleBitmap(screen, width, 560)
        original = win32gui.SelectObject(dc, bitmap)
        try:
            win32gui.FillRect(dc, win32gui.GetClientRect(hwnd), win32gui.GetStockObject(win32con.WHITE_BRUSH))
            win32gui.FillRect(dc, (20, 20, 220 + ticks % 150, 190), win32gui.GetStockObject(win32con.BLACK_BRUSH))
            win32gui.UpdateLayeredWindow(hwnd, screen, (-24000, -24000), (width, 560),
                                         dc, (0, 0), 0, (0, 0, 255, 0), win32con.ULW_ALPHA)
        finally:
            win32gui.SelectObject(dc, original)
            win32gui.DeleteObject(bitmap)
            win32gui.DeleteDC(dc)
            win32gui.ReleaseDC(0, screen)

    ticks = 0
    clazz.lpfnWndProc = win32gui.DefWindowProc
    clazz.hbrBackground = win32gui.GetStockObject(win32con.WHITE_BRUSH)
    win32gui.RegisterClass(clazz)
    handles = []
    errors = []

    def check():
        cameras = []
        try:
            for handle in handles:
                cameras.append(WindowCapture(handle, os.getpid()))
            for _ in range(2):
                for camera in cameras:
                    frame = camera.take()
                    if frame is None or frame.source != "窗口捕获":
                        raise RuntimeError("WGC 未能返回独立窗口画面：" + camera.reason)
                    bounds = camera.bounds()
                    if frame.image.shape[:2] != (bounds.height, bounds.width):
                        raise RuntimeError("客户区尺寸不一致")
                    if frame.image[50, 50].mean() > 10 or frame.image[250, 250].mean() < 245:
                        raise RuntimeError("画面测试图案不匹配")
                    print(frame.source, bounds.width, bounds.height, round(frame.image.std(), 1))
        except Exception as exc:
            errors.append(exc)
        finally:
            for camera in cameras:
                camera.close()

    try:
        for width in (780, 990):
            hwnd = win32gui.CreateWindowEx(
                win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_LAYERED, clazz.lpszClassName,
                "Douzi offline probe", win32con.WS_POPUP, -24000, -24000,
                width, 560, 0, 0, clazz.hInstance, None)
            handles.append(hwnd)
            paint(hwnd)
            win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
        worker = threading.Thread(target=check)
        worker.start()
        ticks = 0
        while worker.is_alive():
            win32gui.PumpWaitingMessages()
            ticks += 1
            for handle in handles:
                paint(handle)
            time.sleep(0.04)
        if errors:
            raise errors[0]
    finally:
        for handle in handles:
            win32gui.DestroyWindow(handle)
        win32gui.UnregisterClass(clazz.lpszClassName, clazz.hInstance)


if __name__ == "__main__":
    probe()
