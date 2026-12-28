"""桌面端只暴露配置与任务接口。按键限定到绑定窗口，连点只能通过全局热键启动。"""
from datetime import datetime
from pathlib import Path
from threading import Lock

from mouse_clicker import ClickHotkeys
from mount_icon import decodeIcon
from vision_preview import previewShot
from role_config import RoleStore, kKeys, newRole, validateRole
from task_manager import TaskManager
from window_capture import WindowCapture, listWindows


class DesktopApi:
    def __init__(self, enableHotkeys=True):
        self._store = RoleStore()
        self._tasks = TaskManager()
        self._hotkeys = ClickHotkeys(self._tasks)
        self._enableHotkeys = enableHotkeys
        self._lock = Lock()
        self._window = None

    def _binding(self, hwnd, pid):
        if not any(w["hwnd"] == hwnd and w["pid"] == pid for w in listWindows()):
            raise ValueError("窗口已变化，请刷新窗口列表并重新选择")

    def load(self):
        with self._lock, self._tasks.lock:
            if self._enableHotkeys:
                self._hotkeys.start()
            return {"roles": list(self._store.roles.values()), "keys": kKeys, "windows": listWindows(),
                    "clickConfig": self._hotkeys.config, "hotkeyError": self._hotkeys.error}

    def windows(self):
        return listWindows()

    def create(self):
        with self._lock, self._tasks.lock:
            return self._store.save(newRole(f"角色 {len(self._store.roles)+1}"))

    def remove(self, roleId):
        with self._lock, self._tasks.lock:
            if roleId in self._tasks.workers:
                raise ValueError("请先停止该角色")
            self._store.remove(roleId)
            self._tasks.states.pop(roleId, None)
            self._tasks.failures.pop(roleId, None)

    def _roleData(self, data):
        # 图标只允许学习线程写入。旧页面的保存请求不能覆盖或伪造学习结果。
        role = validateRole(data)
        stored = self._store.roles.get(role["id"])
        if stored is None:
            raise ValueError("角色已被删除")
        role["mountIcon"] = stored["mountIcon"]
        return role

    def _saveIcon(self, roleId, icon):
        # TaskManager 已持有任务锁。关闭窗口时主线程可能正等待本线程，不再获取界面锁。
        self._store.save(dict(self._store.roles[roleId], mountIcon=icon))

    def save(self, data):
        with self._lock, self._tasks.lock:
            role = self._roleData(data)
            if role["id"] in self._tasks.workers:
                raise ValueError("请先停止该角色再保存配置")
            return self._store.save(role)

    def start(self, data, hwnd, pid):
        return self._startRole(data, hwnd, pid, "return")

    def learnMount(self, data, hwnd, pid):
        return self._startRole(data, hwnd, pid, "learn")

    def startAutoKey(self, data, hwnd, pid):
        return self._startRole(data, hwnd, pid, "keys")

    def _startRole(self, data, hwnd, pid, kind):
        # 互斥检查、保存和启动之间不能插入其他角色操作或连点热键。
        with self._lock, self._tasks.lock:
            role = self._roleData(data)
            if kind == "keys" and not role["autoKey"]["sequence"]:
                raise ValueError("请输入按键序列")
            self._binding(hwnd, pid)
            self._tasks.checkStart(kind, role["id"], hwnd)
            if kind == "return" and not role["mountIcon"]:
                raise ValueError("请先学习该角色的坐骑图标，再开始回点")
            self._store.save(role)
            if kind == "learn":
                self._tasks.learnMount(role, hwnd, pid, self._saveIcon)
            elif kind == "keys":
                self._tasks.startAutoKey(role, hwnd, pid)
            else:
                self._tasks.start(role, hwnd, pid)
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

    def exportLogs(self, taskId):
        """仅导出选中任务的内存日志，不读取配置或附加游戏截图。"""
        from webview import FileDialog

        state = self._tasks.snapshot().get(taskId)
        if not state or not state["logs"]:
            raise ValueError("该任务还没有可导出的日志")
        if self._window is None:
            raise RuntimeError("桌面窗口尚未就绪")
        now = datetime.now()
        result = self._window.create_file_dialog(
            FileDialog.SAVE, save_filename=f"douzi-{state['kind']}-{now:%Y%m%d-%H%M%S}.txt",
            file_types=("文本文件 (*.txt)",))
        if not result:
            return ""
        path = Path(result if isinstance(result, str) else result[0])
        lines = [f"豆子助手运行日志 · {now:%Y-%m-%d %H:%M:%S}",
                 f"任务：{state['kind']} · 状态：{state['status']}", ""]
        lines.extend(f"{line['time']}  {line['text']}" for line in state["logs"])
        path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        return path.name

    def preview(self, roleId, hwnd, pid):
        with self._tasks.lock:
            if roleId not in self._store.roles:
                raise ValueError("角色已被删除")
            icon = self._store.roles[roleId]["mountIcon"]
        self._binding(hwnd, pid)
        camera = WindowCapture(hwnd, pid)
        try:
            shot = camera.take()
            if shot is None:
                raise ValueError(f"{camera.reason or '暂无有效画面'}，请手动将游戏窗口置于前台后重试")
        finally:
            camera.close()
        return previewShot(shot, decodeIcon(icon) if icon else None)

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
