"""任务线程与底层采集、识别、输入共用的停止信号。"""
import logging
import time

kShutdownTimeout = 5


class Stopped(Exception):
    pass


def checkStopped(stop):
    if stop is not None and stop.is_set():
        raise Stopped()


def waitForThreads(threads):
    # 共用等待时限。超时不强杀线程，工作线程仍持有任务占位并在 finally 中清理。
    deadline = time.monotonic() + kShutdownTimeout
    for thread in threads:
        thread.join(timeout=max(0, deadline-time.monotonic()))
        if thread.is_alive():
            logging.getLogger(__name__).warning("等待线程 %s 退出超时，仍在等待资源释放", thread.name)
