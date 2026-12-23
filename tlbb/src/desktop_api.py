"""桌面端只暴露配置与任务接口。按键限定到绑定窗口，连点只能通过全局热键启动。"""
from threading import Lock

from mouse_clicker import ClickHotkeys
from auto_key import parseSequence
from vision_preview import previewShot
from role_config import RoleStore, kKeys, newRole
from task_manager import TaskManager
from window_capture import WindowCapture, listWindows


class DesktopApi:
    def __init__(self, enableHotkeys=True):
        self._store = RoleStore()
        self._tasks = TaskManager()
        self._hotkeys = ClickHotkeys(self._tasks)
        self._enableHotkeys = enableHotkeys
        self._lock = Lock()

    def _binding(self, hwnd, pid):
        if not any(w["hwnd"] == hwnd and w["pid"] == pid for w in listWindows()):
            raise ValueError("窗口已变化，请刷新窗口列表并重新选择")

    def load(self):
        with self._lock:
            if self._enableHotkeys:
                self._hotkeys.start()
            return {"roles": list(self._store.roles.values()), "keys": kKeys, "windows": listWindows(),
                    "clickConfig": self._hotkeys.config, "hotkeyError": self._hotkeys.error}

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
            self._tasks.failures.pop(roleId, None)

    def save(self, data):
        with self._lock, self._tasks.lock:
            if data["id"] not in self._store.roles or data["id"] in self._tasks.workers:
                raise ValueError("请先停止该角色再保存配置")
            return self._store.save(data)

    def start(self, data, hwnd, pid):
        return self._startRole(data, hwnd, pid, self._tasks.start)

    def startAutoKey(self, data, hwnd, pid):
        if not parseSequence(data["autoKey"]["sequence"]):
            raise ValueError("请输入按键序列")
        return self._startRole(data, hwnd, pid, self._tasks.startAutoKey)

    def _startRole(self, data, hwnd, pid, startTask):
        self._binding(hwnd, pid)
        role = self.save(data)
        with self._lock:
            if role["id"] not in self._store.roles:
                raise ValueError("角色已被删除")
            startTask(role, hwnd, pid)
        return self.status()

    def saveClickConfig(self, data):
        with self._lock:
            return self._hotkeys.save(data)

    def stopClick(self):
        return self.stop("click")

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
        return previewShot(shot)

    def failure(self, roleId):
        with self._tasks.lock:
            result = self._tasks.failures.get(roleId)
            if not result:
                raise ValueError("该角色没有可用的失败画面")
            return result

    def _close(self):
        with self._lock:
            self._enableHotkeys = False
            self._tasks.shutdown()
            self._hotkeys.close()
