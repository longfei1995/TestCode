"""只使用模拟输入、内存画面和临时配置目录验证停止与并发边界。"""
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from desktop_api import DesktopApi
from game_io import FrameExpired, GameIO, Stopped, sendMouseButton
from mount_learning import MountLearning
from mount_samples import learnedRole
from mouse_clicker import ClickHotkeys, kDefaultClick
from return_vision import LocalOcr, Observe
from role_config import RoleStore, newRole
from task_manager import TaskManager
from window_capture import Geometry, Shot, WindowCapture, kCaptureRetrySeconds


class InputSafetyTest(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.io = GameIO(1, 2, self.stop, Mock(), threading.RLock())
        self.bounds = Geometry(0, 0, 640, 480, 96)
        self.io.camera.bounds = Mock(return_value=self.bounds)
        self.io.shot = Shot(None, self.bounds, "模拟", time.monotonic())

    def testStopDuringGeometryOrKeyMapping(self):
        def cancel(value):
            self.stop.set()
            return value

        with patch("keyboard_simulator.win32api") as api:
            self.io.camera.bounds.side_effect = lambda: cancel(self.bounds)
            with self.assertRaises(Stopped):
                self.io.key("Q")
            api.MapVirtualKey.assert_not_called()
            self.stop.clear()
            self.io.camera.bounds.side_effect = None
            api.MapVirtualKey.side_effect = lambda *_: cancel(1)
            with self.assertRaises(Stopped):
                self.io.key("Q")
            api.PostMessage.assert_not_called()
            with self.assertRaises(Stopped):
                self.io.keyboard.clickCurrent("left", self.stop, 0.01)
            api.mouse_event.assert_not_called()

    def testStopDuringFinalOwnershipCheck(self):
        self.io.foreground = True
        with patch("game_io.win32gui") as gui, patch("game_io.win32api") as api, \
                patch("game_io.sendMouseButton") as send:
            gui.GetForegroundWindow.return_value = 1
            gui.GetAncestor.return_value = 1
            api.GetCursorPos.side_effect = lambda: self.stop.set() or (10, 20)
            with self.assertRaises(Stopped):
                self.io.click((10, 20))
            send.assert_not_called()

    def testStopDuringNativeSetupStillAllowsRelease(self):
        with patch("game_io.ctypes.WinDLL") as library:
            send = library.return_value.SendInput
            send.return_value = 1
            library.side_effect = lambda *_args, **_kwargs: self.stop.set() or library.return_value
            with self.assertRaises(Stopped):
                sendMouseButton(2, self.stop)
            send.assert_not_called()
            sendMouseButton(4, self.stop)
            send.assert_called_once()

    def testLearningAfterFallbackWaitsForInputLock(self):
        io = self.io
        io.camera.take = Mock(side_effect=[None, io.shot])
        io.activate = Mock()
        view = Mock()
        view.position.return_value = ("大理", (1, 2))
        view.revive.return_value = view.systemOptions.return_value = view.travelBlocked.return_value = False
        waiting = threading.Event()
        io.report.side_effect = lambda _: waiting.set()
        with patch("game_io.ReturnVision", return_value=view), ThreadPoolExecutor(1) as pool:
            learning = MountLearning(newRole(), io)
            learning.readBar()
            self.assertTrue(io.foreground)
            with io.mutex:
                result = pool.submit(learning.readBar)
                try:
                    self.assertTrue(waiting.wait(1))
                finally:
                    self.stop.set()
            with self.assertRaises(Stopped):
                result.result(timeout=1)
            io.activate.assert_called_once()

    def testDesktopCaptureAgeIncludesGrab(self):
        io = self.io
        io.frameTimeout = 1
        io.camera._start = Mock(side_effect=RuntimeError("模拟回退"))
        clock = Mock()
        clock.monotonic.return_value = 10

        def grab(**kwargs):
            clock.monotonic.return_value = 11.1
            return np.arange(480*640*3, dtype=np.uint8).reshape(480, 640, 3)

        with patch("window_capture.win32gui") as gui, patch("window_capture.time", clock), \
                patch("window_capture.ImageGrab.grab", side_effect=grab), patch("game_io.time", clock):
            gui.GetAncestor.return_value = gui.GetForegroundWindow.return_value = 1
            io.shot = io.camera.take()
            with self.assertRaises(FrameExpired):
                io.check()


class ConfigConcurrencyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = RoleStore(folder.name)
        self.role = self.store.save(learnedRole())
        with patch("desktop_api.RoleStore", return_value=self.store), patch("desktop_api.ClickHotkeys"):
            self.api = DesktopApi(enableHotkeys=False)
        self.addCleanup(self.api._close)
        self.tasks = self.api._tasks
        self.api._binding = Mock()

    def testAllStopDuringRoleSave(self):
        writing, release = threading.Event(), threading.Event()

        def slowWrite(*args):
            writing.set()
            release.wait(3)

        with patch.object(self.store, "write", side_effect=slowWrite), \
                patch("task_manager.runClick", side_effect=lambda c, s, cb: s.wait(5)), \
                ThreadPoolExecutor(2) as pool:
            self.tasks.startClick(kDefaultClick)
            flag = self.tasks.workers["click"][1]
            save = pool.submit(self.api.save, self.role)
            try:
                self.assertTrue(writing.wait(1))
                pool.submit(self.api.stop, None).result(timeout=1)
                self.assertTrue(flag.is_set())
            finally:
                release.set()
            save.result(timeout=1)

    def testPendingStartStaysExclusiveAndCanStop(self):
        binding, release = threading.Event(), threading.Event()
        self.api._binding.side_effect = lambda *_: binding.set() or release.wait(3)
        self.tasks.ioFactory = Mock()
        with ThreadPoolExecutor(1) as pool, patch("task_manager.runClick") as click:
            future = pool.submit(self.api.start, dict(self.role, name="未提交"), 1, 2)
            try:
                self.assertTrue(binding.wait(1))
                self.tasks.startClick(kDefaultClick)
                with self.assertRaisesRegex(ValueError, "窗口"):
                    self.tasks.checkStart("keys", "other", 1)
                self.api.stop(None)
            finally:
                release.set()
            with self.assertRaisesRegex(ValueError, "启动已取消"):
                future.result(timeout=1)
            click.assert_not_called()
        self.tasks.ioFactory.assert_not_called()
        self.assertFalse(self.tasks.pending)
        self.assertEqual(self.store.roles[self.role["id"]]["name"], self.role["name"])

    def testWriteFailureReleasesReservation(self):
        with patch.object(self.store, "write", side_effect=OSError("写盘失败")):
            with self.assertRaises(OSError):
                self.api.start(self.role, 1, 2)
        self.tasks.checkStart("click", "click", None)
        self.tasks.checkStart("return", self.role["id"], 1)

    def testStopBeforeIconReplaceKeepsOriginal(self):
        stop = threading.Event()
        role = self.store.save(newRole())
        original = self.store.path.read_bytes()
        write = Path.write_text

        def cancel(path, *args, **kwargs):
            write(path, *args, **kwargs)
            stop.set()

        with patch.object(Path, "write_text", cancel), self.assertRaises(Stopped):
            self.api._saveIcon(role["id"], self.role["mountIcon"], stop)
        self.assertIsNone(self.store.roles[role["id"]]["mountIcon"])
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertFalse(self.store.path.with_suffix(".tmp").exists())


class ResourceTest(unittest.TestCase):
    def testCancelQueuedOcrWithoutWaitingForModel(self):
        stop = threading.Event()
        ocr = LocalOcr()
        ocr.model = Mock(return_value=([], None))
        waiting = threading.Event()
        with patch("game_io.kOcr", ocr):
            io = GameIO(1, 2, stop, Mock(), threading.RLock())
        image = np.zeros((320, 480, 3), np.uint8)
        io.camera.take = Mock(return_value=Shot(image, Geometry(0, 0, 480, 320, 96), "模拟", 0))
        view = io.see()
        lock = ocr.lock

        def acquire(timeout):
            waiting.set()
            return lock.acquire(timeout=timeout)

        with ThreadPoolExecutor(1) as pool, lock, patch.object(ocr, "lock", wraps=lock) as mutex:
            mutex.acquire.side_effect = acquire
            future = pool.submit(view.revive)
            self.assertTrue(waiting.wait(1))
            stop.set()
            with self.assertRaises(Stopped):
                future.result(timeout=1)
        ocr.model.assert_not_called()
        self.assertEqual(ocr(image), [])

    def testOcrAlwaysReleasesLock(self):
        ocr = LocalOcr()
        stop = threading.Event()
        ocr.model = Mock(side_effect=RuntimeError("识别失败"))
        with self.assertRaisesRegex(RuntimeError, "识别失败"):
            ocr(None, stop=stop)
        self.assertFalse(ocr.lock.locked())
        ocr.model.side_effect = lambda *_args, **_kwargs: (stop.set(), None)
        with self.assertRaises(Stopped):
            ocr(None, single=True, stop=stop)
        self.assertFalse(ocr.lock.locked())

    def testCaptureRetryThrottledAndCloseIdempotent(self):
        camera = WindowCapture(1, 2)
        camera.bounds = Mock(return_value=Geometry(0, 0, 480, 320, 96))
        control = Mock()
        with patch("windows_capture.WindowsCapture") as capture, \
                patch("window_capture.win32gui.GetForegroundWindow", return_value=0), \
                patch("window_capture.time") as clock:
            start = capture.return_value.start_free_threaded
            start.side_effect = [RuntimeError("初始化失败"), control]
            clock.monotonic.return_value = 10
            self.assertIsNone(camera.take())
            self.assertIsNone(camera.take())
            start.assert_called_once()
            clock.monotonic.return_value += kCaptureRetrySeconds
            with patch.object(camera, "_waitFrame", return_value=None):
                self.assertIsNone(camera.take())
            self.assertEqual(start.call_count, 2)
            camera.close()
            camera.close()
            control.stop.assert_called_once()

    def testFrameCopyFailureDeliveredToOriginalRequest(self):
        camera = WindowCapture(1, 2)
        callbacks = {}
        with patch("windows_capture.WindowsCapture") as capture:
            capture.return_value.event.side_effect = lambda fn: callbacks.update({fn.__name__: fn})
            camera._start()
            self.addCleanup(camera.close)
        frame = Mock(timespan=1)
        frame.frame_buffer.__getitem__ = Mock(side_effect=RuntimeError("模拟复制异常"))
        camera.request = request = Future()
        callbacks["on_frame_arrived"](frame, None)
        with self.assertRaisesRegex(Observe, "模拟复制异常"):
            request.result(timeout=0)
        self.assertIsNone(camera.request)

    def testCancelFrameWaitClearsRequest(self):
        stop = threading.Event()
        camera = WindowCapture(1, 2, stop)
        request = Mock()

        def cancel(timeout):
            self.assertLessEqual(timeout, 0.1)
            stop.set()
            raise TimeoutError()

        request.result.side_effect = cancel
        with patch("window_capture.Future", return_value=request), self.assertRaises(Stopped):
            camera._waitFrame(time.monotonic()+1)
        self.assertIsNone(camera.request)

    def testHotkeyThreadCanRetryAfterStartFailure(self):
        with tempfile.TemporaryDirectory() as folder, patch("mouse_clicker.ctypes"):
            keys = ClickHotkeys(TaskManager(), folder)
            with patch("mouse_clicker.threading.Thread.start", side_effect=RuntimeError("创建失败")):
                keys.start()
            self.assertIsNone(keys.thread)
            self.assertIn("创建失败", keys.error)
            try:
                keys.start()
                self.assertTrue(keys.thread.is_alive())
                self.assertFalse(keys.error)
            finally:
                keys.close()
                keys.close()
            self.assertFalse(keys.thread.is_alive())

    def testUnexpectedListenerExitStopsClickAndRejectsSave(self):
        with tempfile.TemporaryDirectory() as folder, patch("mouse_clicker.ctypes"), \
                patch("mouse_clicker.win32gui.GetMessage", side_effect=RuntimeError("消息异常")):
            tasks = Mock()
            keys = ClickHotkeys(tasks, folder)
            keys.start()
            keys.thread.join(1)
            self.assertFalse(keys.thread.is_alive())
            self.assertIn("消息异常", keys.error)
            self.assertFalse(keys.registered)
            tasks.stop.assert_called_once_with("click")
            with self.assertRaisesRegex(ValueError, "未启动"):
                keys.save(kDefaultClick)
            keys.close()

    def testShutdownTimeoutKeepsOwnershipUntilCleanup(self):
        manager = TaskManager()
        started, release = threading.Event(), threading.Event()

        def waitForCleanup(config, stop, progress):
            started.set()
            release.wait(3)

        with patch("task_manager.runClick", side_effect=waitForCleanup):
            manager.startClick(kDefaultClick)
            self.assertTrue(started.wait(1))
            worker = manager.workers["click"][2]
            try:
                with patch("task_control.kShutdownTimeout", 0), self.assertLogs("task_control", "WARNING"):
                    manager.shutdown()
                self.assertEqual(manager.snapshot()["click"]["status"], "stopping")
                self.assertIn("click", manager.workers)
                with self.assertRaisesRegex(ValueError, "正在关闭"):
                    manager.checkStart("keys", "other", 1)
            finally:
                release.set()
                worker.join(1)
            manager.shutdown()
            self.assertFalse(manager.workers)
