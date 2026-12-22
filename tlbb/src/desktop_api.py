"""只暴露受限的角色与任务接口。不给网页提供任意按键或文件读写能力。"""
import base64
from threading import Lock

import cv2

from return_vision import ReturnVision
from role_config import RoleStore, kKeys, newRole
from task_manager import TaskManager
from window_capture import WindowCapture, listWindows


def describe(image):
    view = ReturnVision(image)
    scene, pos = view.position()
    panel = view.panel()
    rendered = image.copy()
    if panel:
        a, b = panel.point(0, 0), panel.point(1, 1)
        cv2.rectangle(rendered, a, b, (64, 214, 173), 2)
    info = f"{scene or '地图未确认'} · {str(pos) if pos else '坐标未确认'} · "
    info += "找到寻路面板" if panel else "未见寻路面板"
    return rendered, info


class DesktopApi:
    def __init__(self):
        self._store = RoleStore()
        self._tasks = TaskManager()
        self._lock = Lock()

    def _binding(self, hwnd, pid):
        if not any(w["hwnd"] == hwnd and w["pid"] == pid for w in listWindows()):
            raise ValueError("窗口已变化，请刷新窗口列表并重新选择")

    def load(self):
        with self._lock:
            return {"roles": list(self._store.roles.values()), "keys": kKeys, "windows": listWindows()}

    def windows(self):
        return listWindows()

    def create(self):
        with self._lock:
            return self._store.save(newRole(f"角色 {len(self._store.roles)+1}"))

    def remove(self, roleId):
        with self._lock, self._tasks.lock:
            if roleId in self._tasks.workers:
                raise ValueError("请先停止该角色")
            self._store.remove(roleId)
            self._tasks.states.pop(roleId, None)

    def save(self, data):
        with self._lock, self._tasks.lock:
            if data["id"] not in self._store.roles or data["id"] in self._tasks.workers:
                raise ValueError("请先停止该角色再保存配置")
            return self._store.save(data)

    def start(self, data, hwnd, pid):
        self._binding(hwnd, pid)
        role = self.save(data)
        with self._lock:
            if role["id"] not in self._store.roles:
                raise ValueError("角色已被删除")
            self._tasks.start(role, hwnd, pid)
        return self.status()

    def stop(self, roleId):
        self._tasks.stop(roleId)
        return self.status()

    def status(self):
        return self._tasks.snapshot()

    def preview(self, hwnd, pid):
        self._binding(hwnd, pid)
        camera = WindowCapture(hwnd, pid)
        try:
            shot = camera.take()
            if shot is None:
                raise ValueError(f"{camera.reason or '暂无有效画面'}，请手动将游戏窗口置于前台后重试")
        finally:
            camera.close()
        image, info = describe(shot.image)
        h, w = image.shape[:2]
        if w > 1100:
            image = cv2.resize(image, (1100, round(1100*h/w)), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", image)
        if not ok:
            raise ValueError("无法生成预览")
        return dict(src="data:image/jpeg;base64," + base64.b64encode(jpg).decode(),
                    text=f"{shot.source} · {w}×{h} · {info}")

    def _close(self):
        self._tasks.shutdown()
