"""线程只写入任务快照。界面通过本地接口拉取，停止操作不会阻塞界面。"""
import threading
from collections import deque
from copy import deepcopy
from datetime import datetime

from auto_key import runAutoKey
from game_io import GameIO, Stopped
from mouse_clicker import runClick
from mount_learning import MountLearning
from return_task import ReturnTask
from return_vision import Uncertain
from vision_preview import failurePreview


class TaskManager:
    def __init__(self, ioFactory=GameIO, taskFactory=ReturnTask):
        self.ioFactory = ioFactory
        self.taskFactory = taskFactory
        self.inputLock = threading.RLock()
        self.lock = threading.RLock()
        self.workers = {}
        self.states = {}
        self.failures = {}
        self.closing = False

    def start(self, role, hwnd, pid):
        self._start("return", role["id"], role, hwnd, pid, "启动回点 · " + role["scene"])

    def learnMount(self, role, hwnd, pid, saveIcon):
        self._start("learn", role["id"], role, hwnd, pid, "学习本角色的坐骑图标", saveIcon)

    def startAutoKey(self, role, hwnd, pid):
        if not role["autoKey"]["sequence"]:
            raise ValueError("请输入按键序列")
        self._start("keys", role["id"], role["autoKey"], hwnd, pid, "启动自动按键")

    def startClick(self, config):
        with self.lock:
            if self.closing or "click" in self.workers:
                return
            try:
                self._start("click", "click", config, None, None, "开始连点")
            except (ValueError, RuntimeError) as exc:
                log = dict(time=datetime.now().strftime("%H:%M:%S"), text=str(exc))
                self.states["click"] = dict(kind="click", status="paused", step=str(exc),
                                            count=0, logs=[log], hasFailure=False)

    def checkStart(self, kind, roleId, hwnd):
        with self.lock:
            if self.closing:
                raise ValueError("助手正在关闭")
            if kind in ("return", "learn") and "click" in self.workers:
                raise ValueError("请先停止鼠标连点，再启动回点或学习坐骑")
            if kind == "click" and any(self.states[k]["kind"] in ("return", "learn") for k in self.workers):
                raise ValueError("请先停止回点和坐骑学习，再启动连点")
            if roleId in self.workers or any(w[0] == hwnd for w in self.workers.values()):
                raise ValueError("该角色或窗口已有运行中的任务")

    def _start(self, kind, roleId, data, hwnd, pid, description, saveIcon=None):
        with self.lock:
            self.checkStart(kind, roleId, hwnd)
            if kind == "return" and not data.get("mountIcon"):
                raise ValueError("请先学习该角色的坐骑图标，再开始回点")
            config = deepcopy(data)
            stop = threading.Event()
            delay = min(len(self.workers)*0.15, 1.5)
            state = dict(status="running", step="启动中", logs=deque(maxlen=160 if kind == "return" else 80), hwnd=hwnd,
                         hasFailure=False, kind=kind, count=0, currentKey="", cycles=0)
            if kind == "return":
                state.update(phase="returning", interval=config["interval"], lastCheck=None, battleState=None)
            self.failures.pop(roleId, None)
            self.states[roleId] = state

            def report(text):
                with self.lock:
                    state["step"] = text
                    state["logs"].append(dict(time=datetime.now().strftime("%H:%M:%S"), text=text))

            def progress(**values):
                with self.lock:
                    state.update(values)

            def run():
                io = None
                failure = None
                status, reason = "idle", "已停止"
                try:
                    if kind == "click":
                        runClick(config, stop, progress)
                    elif kind == "keys":
                        runAutoKey(config, hwnd, pid, stop, progress)
                    else:
                        io = self.ioFactory(hwnd, pid, stop, report, self.inputLock)
                        io.progress = progress
                        io.wait(delay)
                        if kind == "learn":
                            icon = MountLearning(config, io).run()
                            with self.lock:
                                if stop.is_set():
                                    raise Stopped()
                                saveIcon(roleId, icon)
                                state["mountIcon"] = icon
                                reason = "坐骑图标已学习并保存，可以开始回点"
                        else:
                            self.taskFactory(config, io).run()
                except Stopped:
                    pass
                except Exception as exc:
                    status, reason = "paused", str(exc) or type(exc).__name__
                    if isinstance(exc, Uncertain) and io and not stop.is_set():
                        try:
                            failure = failurePreview(io, state["step"], reason)
                        except Exception:
                            report("未能生成局部失败画面")
                finally:
                    try:
                        if io:
                            io.close()
                    except Exception as exc:
                        report(f"释放截图资源时出错：{exc}")
                    with self.lock:
                        state["status"] = "idle" if stop.is_set() else status
                        if kind == "return":
                            state.update(phase=None, battleState=None, lastCheck=None)
                        if failure and not stop.is_set():
                            self.failures[roleId] = failure
                            state["hasFailure"] = True
                        report("已停止" if stop.is_set() else reason)
                        self.workers.pop(roleId, None)

            thread = threading.Thread(target=run, name=f"{kind}-{roleId[:6]}")
            self.workers[roleId] = (hwnd, stop, thread)
            report(description)
            try:
                thread.start()
            except RuntimeError:
                self.workers.pop(roleId)
                self.states.pop(roleId)
                raise

    def snapshot(self):
        with self.lock:
            return {key: {**item, "logs": list(item["logs"])} for key, item in self.states.items()}

    def stop(self, roleId=None):
        with self.lock:
            for key, (_, flag, _) in self.workers.items():
                if roleId is None or key == roleId:
                    self.states[key]["status"] = "stopping"
                    flag.set()

    def shutdown(self):
        with self.lock:
            self.closing = True
            self.stop()
            threads = [w[2] for w in self.workers.values()]
        for thread in threads:
            thread.join()
        with self.lock:
            self.failures.clear()
