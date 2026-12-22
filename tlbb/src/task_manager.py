"""线程只写入任务快照。界面通过本地接口拉取，停止操作不会阻塞界面。"""
import threading
from collections import deque
from copy import deepcopy
from datetime import datetime

from game_io import GameIO, Stopped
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
        roleId = role["id"]
        with self.lock:
            if self.closing:
                raise ValueError("助手正在关闭")
            if roleId in self.workers or any(w[0] == hwnd for w in self.workers.values()):
                raise ValueError("该角色或窗口已有运行中的任务")
            stop = threading.Event()
            delay = min(len(self.workers)*0.15, 1.5)
            state = dict(status="running", step="启动中", logs=deque(maxlen=80), hwnd=hwnd,
                         hasFailure=False)
            self.failures.pop(roleId, None)
            self.states[roleId] = state

            def report(text):
                with self.lock:
                    state["step"] = text
                    state["logs"].append(dict(time=datetime.now().strftime("%H:%M:%S"), text=text))

            def run():
                io = None
                failure = None
                status, reason = "idle", "已停止"
                try:
                    io = self.ioFactory(hwnd, pid, stop, report, self.inputLock)
                    io.wait(delay)
                    self.taskFactory(deepcopy(role), io).run()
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
                        if failure and not stop.is_set():
                            self.failures[roleId] = failure
                            state["hasFailure"] = True
                        report("已停止" if stop.is_set() else reason)
                        self.workers.pop(roleId, None)

            thread = threading.Thread(target=run, name=f"回点-{roleId[:6]}")
            self.workers[roleId] = (hwnd, stop, thread)
            report("启动回点 · " + role["scene"])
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
