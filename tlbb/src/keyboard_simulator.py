import win32api
import win32con
import time

from task_control import checkStopped


def validateInterval(value):
    if type(value) is not int or not 10 <= value <= 60000:
        raise ValueError("间隔必须是 10 到 60000 之间的整数（毫秒）")
    return value


def repeatInput(stop, intervalMs, send):
    """按相邻两次按下的时间计时，错过的操作不补发。"""
    period = validateInterval(intervalMs) / 1000
    hold = min(period / 2, 0.03)
    while not stop.is_set():
        deadline = time.monotonic() + period
        send(hold)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            remaining = period - (-remaining % period)
        if stop.wait(remaining):
            break


class KeyboardSimulator:
    """键盘模拟器"""
    # 虚拟键码映射表
    kVirtualKeyCode = {
        # 字母键
        'A': 0x41, 'B': 0x42, 'C': 0x43, 'D': 0x44, 'E': 0x45, 'F': 0x46,
        'G': 0x47, 'H': 0x48, 'I': 0x49, 'J': 0x4A, 'K': 0x4B, 'L': 0x4C,
        'M': 0x4D, 'N': 0x4E, 'O': 0x4F, 'P': 0x50, 'Q': 0x51, 'R': 0x52,
        'S': 0x53, 'T': 0x54, 'U': 0x55, 'V': 0x56, 'W': 0x57, 'X': 0x58,
        'Y': 0x59, 'Z': 0x5A,

        # 数字键
        '0': 0x30, '1': 0x31, '2': 0x32, '3': 0x33, '4': 0x34,
        '5': 0x35, '6': 0x36, '7': 0x37, '8': 0x38, '9': 0x39,

        # 功能键
        'F1': 0x70, 'F2': 0x71, 'F3': 0x72, 'F4': 0x73, 'F5': 0x74, 'F6': 0x75,
        'F7': 0x76, 'F8': 0x77, 'F9': 0x78, 'F10': 0x79, 'F11': 0x7A, 'F12': 0x7B,

        # 特殊键
        'SPACE': 0x20, 'ENTER': 0x0D, 'TAB': 0x09, 'ESC': 0x1B, 'BACKSPACE': 0x08,
        'DELETE': 0x2E, 'INSERT': 0x2D, 'HOME': 0x24, 'END': 0x23,
        'PAGEUP': 0x21, 'PAGEDOWN': 0x22,

        # 方向键
        'LEFT': 0x25, 'UP': 0x26, 'RIGHT': 0x27, 'DOWN': 0x28,

        # 小键盘
        'NUMPAD0': 0x60, 'NUMPAD1': 0x61, 'NUMPAD2': 0x62, 'NUMPAD3': 0x63,
        'NUMPAD4': 0x64, 'NUMPAD5': 0x65, 'NUMPAD6': 0x66, 'NUMPAD7': 0x67,
        'NUMPAD8': 0x68, 'NUMPAD9': 0x69, 'MULTIPLY': 0x6A, 'ADD': 0x6B,
        'SUBTRACT': 0x6D, 'DECIMAL': 0x6E, 'DIVIDE': 0x6F,

        '`': 0xC0,
    }

    def getVirtualKeyCode(self, key: str) -> int:
        """获取按键的虚拟键码"""
        key = key.upper()
        return self.kVirtualKeyCode.get(key, 0)

    def tapKey(self, key, hwnd, stop, hold):
        """后台短按。停止等待时仍须向原窗口发送抬起消息。"""
        vk = self.getVirtualKeyCode(key)
        if not vk:
            raise ValueError(f"未知按键：{key}")
        scan = win32api.MapVirtualKey(vk, 0)
        flags = 1 | (scan << 16)
        if key in ("LEFT", "RIGHT", "UP", "DOWN", "INSERT", "DELETE", "HOME", "END",
                   "PAGEUP", "PAGEDOWN", "DIVIDE"):
            flags |= 1 << 24
        checkStopped(stop)
        win32api.PostMessage(hwnd, win32con.WM_KEYDOWN, vk, flags)
        try:
            stop.wait(hold)
        finally:
            win32api.PostMessage(hwnd, win32con.WM_KEYUP, vk, flags | 0xC0000000)

    def clickCurrent(self, button, stop, hold):
        """使用系统当前光标位置，绝不调用 SetCursorPos。"""
        down, up = self._getMouseEventFlags(button)
        checkStopped(stop)
        win32api.mouse_event(down, 0, 0, 0, 0)
        try:
            stop.wait(hold)
        finally:
            win32api.mouse_event(up, 0, 0, 0, 0)

    def _getMouseEventFlags(self, button: str):
        """根据按钮类型获取 mouse_event 标志"""
        button = button.lower()
        if button == 'left':
            return win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP
        if button == 'right':
            return win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP
        raise ValueError("仅支持鼠标左键或右键")
