"""离线测试。严禁在此处对真实游戏窗口执行输入。"""
import sys
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from game_io import GameIO, Stopped
from return_task import ReturnTask
from return_vision import Box, ReturnVision, Uncertain, kDialog, kTemplates, parseCoords, template
from role_config import RoleStore, newRole, validateRole
from task_manager import TaskManager
from window_capture import Geometry, Shot


class VisionTest(unittest.TestCase):
    def setUp(self):
        self.image = np.zeros((720, 1280, 3), np.uint8)

    def testCoordFormats(self):
        for s in ("（107，109）", "坐标:107,109", "107, 109"):
            self.assertEqual(parseCoords(s), (107, 109))
        for s in ("107", "107,109,110", "来源107,109", "107,xxx"):
            self.assertIsNone(parseCoords(s))

    def testPanelScales(self):
        panel = template(kTemplates["坐标栏"])
        for factor in (0.8, 1, 1.25, 1.5, 2):
            with self.subTest(scale=factor):
                image = self.image.copy()
                crop = cv2.resize(panel, None, fx=factor, fy=factor)
                h, w = crop.shape[:2]
                image[315:315+h, 940:940+w] = crop
                box = ReturnVision(image).panel()
                self.assertIsNotNone(box)
                for x in (44, 75, 113):
                    self.assertAlmostEqual(box.point(x/136)[0], 940+x*factor, delta=3)

    def testRejectMultipleMatches(self):
        items = [([[0, 0], [20, 10]], "确定", 0.99), ([[20, 0], [40, 10]], "确定", 0.98)]
        vision = ReturnVision(self.image, lambda _: items)
        self.assertIsNone(vision.confirm("雪原"))
        with self.assertRaises(Uncertain):
            vision.locate("确定", kDialog)

    def testActualMapTemplates(self):
        for name in ("雪原", "苗人洞", "地府"):
            img = self.image.copy()
            crop = template(kTemplates[name])
            h, w = crop.shape[:2]
            img[20:20+h, 1100:1100+w] = crop
            self.assertEqual(ReturnVision(img, lambda _: []).position(), (name, None))

    def testOcrPosition(self):
        for title in ("银皑雪原", "苗人洞"):
            found = [([[1, 1], [20, 10]], title + "(107,109)", 0.97)]
            expected = "雪原" if title.endswith("雪原") else title
            self.assertEqual(ReturnVision(self.image, lambda _: found).position(), (expected, (107, 109)))

    def testInputGuard(self):
        bounds = Geometry(0, 0, 1280, 720, 96)
        io = GameIO(0, 0, threading.Event(), lambda _: None, threading.RLock())
        io.shot = Shot(self.image, bounds, "模拟", time.monotonic())
        io.camera = Mock()
        io.camera.bounds.return_value = Geometry(1, 0, 1280, 720, 96)
        with self.assertRaises(Uncertain):
            io.check()
        io.stop.set()
        with self.assertRaises(Stopped):
            io.check()

    def testMapContext(self):
        words = [([[20, 5], [80, 25]], "雪原", 0.99)]
        self.assertIsNone(ReturnVision(self.image, lambda _: words).worldTarget("雪原"))
        words.append(([[50, 2], [90, 22]], "世界地图", 0.99))
        self.assertIsNotNone(ReturnVision(self.image, lambda _: words).worldTarget("雪原"))


class RoleTest(unittest.TestCase):
    def testStoreAndIsolation(self):
        with tempfile.TemporaryDirectory() as folder:
            store = RoleStore(folder)
            second = store.save(newRole("乙"))
            second["actions"]["summon"]["key"] = "F3"
            store.save(second)
            self.assertEqual(len(RoleStore(folder).roles), 2)
            self.assertNotIn("hwnd", store.path.read_text("utf-8"))
            self.assertFalse(next(iter(store.roles.values()))["actions"]["battle"]["enabled"])
            for key, value in (("x", 1000), ("y", -1), ("interval", 0), ("scene", "四象")):
                with self.assertRaises(ValueError):
                    validateRole({**second, key: value})
            store.remove(second["id"])
            self.assertEqual(len(RoleStore(folder).roles), 1)


class Replay:
    """预录步骤代替游戏。只在模拟点击正确目标后切换到下一帧。"""
    def __init__(self, scene):
        self.scene = scene
        self.index = 0
        self.actions = []
        self.coords = []
        self.foreground = False
        self.steps = ["寻路", "孟婆", "大理选项", "大理", scene, "确定", "寻路", "坐标栏", "终点"]
        self.box = Box(10, 10, 136, 22)

    def exclusive(self):
        return nullcontext()

    def wait(self, seconds=0):
        pass

    def report(self, text):
        pass

    def see(self, front=False):
        self.foreground = front
        return self

    def position(self):
        if self.index < 3:
            return "地府", None
        if self.index < 6:
            return "大理", None
        return self.scene, (107, 109) if self.index == 8 else None

    def locate(self, name, *args):
        return self.box if self.steps[self.index] == name else None

    def confirm(self, scene):
        return self.locate("确定")

    def worldTarget(self, scene):
        return self.locate(scene)

    def panel(self):
        return self.locate("坐标栏")

    def verifyFields(self, panel, target):
        return tuple(self.coords) == target

    def key(self, key):
        self.actions.append(key)
        if key == "M":
            self.index += 1

    def click(self, point, double=False):
        if self.index == 1 and not double:
            raise AssertionError("孟婆应双击")
        self.index += 1

    def number(self, point, value):
        self.coords.append(value)


class FlowTest(unittest.TestCase):
    def testCompleteRoutes(self):
        for scene in ("雪原", "苗人洞"):
            role = newRole()
            role["scene"] = scene
            role["actions"]["battle"] = {"enabled": True, "key": "F3"}
            io = Replay(scene)
            task = ReturnTask(role, io)
            task.cycle()
            task.cycle()
            self.assertEqual(io.coords, [107, 109])
            self.assertEqual(io.actions, [role["actions"]["dismount"]["key"], "M", "F3"])

    def testMissingEvidence(self):
        io = Replay("雪原")
        role = newRole()
        role["actions"]["battle"]["enabled"] = True
        io.position = lambda: ("雪原", None)
        task = ReturnTask(role, io)
        with patch("return_task.time.monotonic", side_effect=[0, 101]):
            with self.assertRaises(Uncertain):
                task.verifyArrival()
        with self.assertRaises(Uncertain):
            task.finish()
        self.assertEqual(io.actions, [])

    def testNoDuplicateAfterFallback(self):
        io = Replay("雪原")
        task = ReturnTask(newRole(), io)
        with patch.object(task, "until", return_value=None):
            task.transition("寻路", lambda v: v.locate("寻路"), lambda v: v.locate("孟婆"))
        self.assertEqual(io.index, 1)
        self.assertTrue(io.foreground)

    def testWrongFieldsBlockMovement(self):
        io = Replay("雪原")
        io.index = 7
        io.verifyFields = lambda *_: False
        task = ReturnTask(newRole(), io)
        with self.assertRaises(Uncertain):
            task.navigate()
        self.assertEqual(io.index, 7)
        self.assertEqual(io.actions, [])

    def testShutdownWhileWaitingForInput(self):
        class FakeIO(GameIO):
            def close(self):
                pass

        class Job(ReturnTask):
            def run(self):
                with self.io.exclusive():
                    executed.append(self.role["id"])

        executed = []
        manager = TaskManager(FakeIO, Job)
        with manager.inputLock:
            manager.start(newRole("甲"), 1, 12)
            manager.start(newRole("乙"), 2, 13)
            manager.shutdown()
        self.assertEqual(executed, [])
        self.assertFalse(manager.workers)

    def testConcurrentStops(self):
        class FakeIO(GameIO):
            def close(self):
                pass

        class Waiting(ReturnTask):
            def run(self):
                self.io.report(self.role["name"])
                with self.io.exclusive():
                    self.io.wait(300)

        manager = TaskManager(FakeIO, Waiting)
        a, b = newRole("甲"), newRole("乙")
        try:
            manager.start(a, 1, 12)
            with self.assertRaises(ValueError):
                manager.start(b, 1, 12)
            manager.start(b, 2, 13)
            t = manager.workers[b["id"]][2]
            manager.stop(b["id"])
            t.join(2)
            statuses = manager.snapshot()
            self.assertEqual(statuses[a["id"]]["status"], "running")
            self.assertEqual(statuses[b["id"]]["status"], "idle")
        finally:
            manager.shutdown()
        self.assertFalse(manager.workers)
