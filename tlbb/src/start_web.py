"""豆子助手独立桌面版。"""
import ctypes
import sys
import time
import traceback
from pathlib import Path

from game_param import getWebConfigDir, getWebIndex


def checkRuntime():
    import winreg
    key = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as handle:
                if winreg.QueryValueEx(handle, "pv")[0] not in ("", "0.0.0.0"):
                    return
        except OSError:
            continue
    raise RuntimeError("未检测到 Microsoft Edge WebView2 运行时，请安装后重新启动。")


def main():
    from window_capture import enableDpi
    enableDpi()
    from desktop_api import DesktopApi
    import webview
    index = Path(getWebIndex())
    if not index.is_file():
        raise RuntimeError("缺少前端资源，请先在 tlbb/web 执行 pnpm build。")
    checkRuntime()
    checking = "--self-check" in sys.argv
    if checking:
        import cv2
        import numpy as np
        from return_vision import kOcr
        from windows_capture import WindowsCapture
        sample = np.zeros((80, 200, 3), np.uint8)
        cv2.putText(sample, "107", (10, 62), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 3)
        digits = kOcr(sample, single=True)
        if not digits or digits[0][0].strip() != "107" or not kOcr(sample):
            raise RuntimeError("OCR 模型检查失败")
    api = DesktopApi(enableHotkeys=not checking)
    window = webview.create_window("豆子助手", url=str(index), js_api=api,
                                   width=1080, height=780, min_size=(800, 620),
                                   background_color="#F5F7F6", hidden=checking)
    api._window = window
    window.events.closing += api._close
    ready = False

    def checkPage():
        nonlocal ready
        try:
            for _ in range(30):
                if window.evaluate_js("!!document.querySelector('.person') && !!document.querySelector('nav button:enabled')"):
                    # 仅切换隐藏页面，不注册热键、不启动任何输入任务。
                    for tab, selector in (("click", ".hotkey"), ("keys", ".sequence textarea"), ("return", ".fields")):
                        window.evaluate_js(f"document.querySelector('[data-task={tab}]').click()")
                        if not window.evaluate_js(f"!!document.querySelector('{selector}')"):
                            return
                    ready = window.evaluate_js(
                        "document.querySelector('input[name=frameTimeout]')?.valueAsNumber >= 1 && "
                        "document.querySelector('input[name=frameTimeout]').checkValidity()")
                    break
                time.sleep(0.4)
        finally:
            window.destroy()

    try:
        webview.start(checkPage if checking else None, gui="edgechromium")
        if checking and not ready:
            raise RuntimeError("桌面界面未能加载角色列表或切换功能页")
    finally:
        api._close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if sys.stderr:
            print(exc, file=sys.stderr)
        if "--self-check" in sys.argv:
            path = Path(getWebConfigDir())
            path.mkdir(exist_ok=True, parents=True)
            (path / "self-check-error.log").write_text(traceback.format_exc(), encoding="utf-8")
            sys.exit(1)
        ctypes.windll.user32.MessageBoxW(0, str(exc), "豆子助手启动失败", 0x10)
        sys.exit(1)
