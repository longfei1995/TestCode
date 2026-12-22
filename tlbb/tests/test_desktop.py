"""离线测试。严禁在此处对真实游戏窗口执行输入。"""
import sys
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from game_io import GameIO, Stopped
from return_task import ReturnTask
from return_vision import Box, ReturnVision, Uncertain, kDialog, Panel, parseCoords
from role_config import RoleStore, newRole, validateRole
from task_manager import TaskManager
from vision_preview import previewShot
from window_capture import Geometry, Shot, WindowChanged


class VisionTest(unittest.TestCase):
    def setUp(self):
        self.image = np.zeros((720, 1280, 3), np.uint8)

    def testCoordFormats(self):
        for s in ("（107，109）", "坐标:107,109", "107, 109"):
            self.assertEqual(parseCoords(s), (107, 109))
        for s in ("107", "107,109,110", "来源107,109", "107,xxx"):
            self.assertIsNone(parseCoords(s))

    def testRejectMultipleMatches(self):
        items = [([[0, 0], [20, 10]], "确定", 0.99), ([[20, 0], [40, 10]], "确定", 0.98)]
        vision = ReturnVision(self.image, lambda _: items)
        self.assertIsNone(vision.confirm("雪原"))
        with self.assertRaises(Uncertain):
            vision.locate("确定", kDialog)

    def testHeaderSpatialGroups(self):
        def item(text, x, y):
            return ([[x, y], [x+48, y+32]], text, 0.99)

        for scene in ("洛阳", "光明殿", "地府", "大理", "苗人洞", "雪原"):
            items = [item(scene, 360, 40), item("7", 328, 90), item("109", 400, 90)]
            self.assertEqual(ReturnVision(self.image, lambda _: items).position(), (scene, (7, 109)))
        for bad in ("71109", "1,2,3", "XYZ"):
            items = [item("大理城", 360, 40), item(bad, 365, 90)]
            self.assertEqual(ReturnVision(self.image, lambda _: items).position(), ("大理", None))
        items = [item("大理寺", 360, 40), item("9 81", 365, 90)]
        self.assertEqual(ReturnVision(self.image, lambda _: items).position(), ("大理寺", (9, 81)))

    def testNpcListAndDialog(self):
        view = ReturnVision(self.image)
        panel = Panel(Box(1170, 494, 27, 16), Box(1202, 494, 27, 16), Box(1234, 494, 36, 16))
        view.panel = lambda: panel
        view.words = Mock(return_value=[("孟婆", Box(1140, 390, 22, 12))])
        self.assertEqual(view.npc().x, 1140)
        self.assertEqual(view.words.call_args.args[0], panel.names())
        view.words.return_value *= 2
        with self.assertRaises(Uncertain):
            view.npc()
        view.words.return_value = [("林岩", Box(120, 110, 30, 15)), ("大理", Box(65, 210, 35, 14))]
        self.assertIsNone(view.dali())
        view.words.return_value[0] = ("孟婆", Box(120, 110, 30, 15))
        self.assertIsNone(view.dali())
        self.image[139, 9:271] = self.image[440, 9:271] = 200
        self.image[139:441, 9] = self.image[139:441, 270] = 200
        self.assertEqual(view.dali().x, 65)

    def testReviveContext(self):
        view = ReturnVision(self.image)
        view.words = Mock(return_value=[("出窍", Box(610, 360, 40, 20))])
        self.assertIsNone(view.revive())
        view.words.return_value.append(("角色死亡", Box(600, 300, 110, 25)))
        self.assertIsNotNone(view.revive())

    def testCaptureRetriesOnlyBeforeInput(self):
        io = GameIO(0, 0, threading.Event(), lambda _: None, threading.RLock())
        bounds = Geometry(20, 20, 1280, 720, 144)
        io.camera = Mock()
        io.camera.take.side_effect = [WindowChanged(), Shot(self.image, bounds, "模拟", time.monotonic())]
        io.wait = Mock()
        self.assertIs(io.see().image, self.image)
        io.camera.bounds.return_value = Geometry(20, 20, 1280, 720, 96)
        with self.assertRaises(Uncertain):
            io.check()
        self.assertIsNone(io.view)
        self.assertEqual(io.camera.take.call_count, 2)

    def testReadOnlyPreview(self):
        shot = Shot(self.image, Geometry(0, 0, 1280, 720, 96), "测试窗口", time.monotonic())
        with patch("vision_preview.ReturnVision", return_value=ReturnVision(self.image, lambda _: [])):
            data = previewShot(shot)
        self.assertTrue(data["src"].startswith("data:image/jpeg"))
        self.assertIn("地图未确认", data["text"])
        self.assertFalse(self.image.any())

    def testConfirmRequiresDestination(self):
        view = ReturnVision(self.image)
        view.words = Mock(return_value=[("确认前往苗人洞", Box(600, 300, 110, 25)),
                                        ("确定", Box(610, 360, 40, 20))])
        self.assertIsNone(view.confirm("雪原"))
        self.assertIsNotNone(view.confirm("苗人洞"))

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
    def __init__(self, scene, origin="大理"):
        self.scene = scene
        self.origin = origin
        self.index = 0
        self.actions = []
        self.coords = []
        self.foreground = False
        self.mounted = False
        self.steps = ["寻路", "孟婆", "大理选项", origin, scene, "确定", "寻路", "坐标栏", "终点"]
        self.box = Box(10, 10, 30, 22)
        self.mapName = scene
        self.form = Panel(self.box, Box(45, 10, 30, 22), Box(80, 10, 40, 22))

    def exclusive(self):
        return nullcontext()

    def wait(self, seconds=0):
        pass

    def report(self, text):
        pass

    def see(self, front=False):
        self.foreground = self.foreground or front
        return self

    def position(self):
        if self.index < 3:
            return "地府", None
        if self.index < 6:
            return self.origin, (99, 107)
        return self.scene, (107, 109) if self.index == 8 else (12, 34)

    def locate(self, name, *args):
        return self.box if self.steps[self.index] == name else None

    def mountState(self):
        return self.mounted

    def revive(self):
        return None

    def healthScale(self):
        return 1.0

    def travelBlocked(self):
        return False

    def confirm(self, scene):
        return self.locate("确定")

    def worldTarget(self, scene):
        return self.locate(scene)

    def panel(self):
        return self.form if self.index in (1, 2, 7) else None

    def entry(self):
        return self.locate("寻路")

    def npc(self):
        return self.locate("孟婆")

    def dali(self):
        return self.locate("大理选项")

    def verifyFields(self, panel, target):
        return tuple(self.coords) == target

    def key(self, key):
        self.actions.append(key)
        if key == "M":
            self.index += 1
        elif self.index == 3:
            self.mounted = True

    def click(self, point, double=False):
        if self.index == 1 and not double:
            raise AssertionError("孟婆应双击")
        if self.index == 7 and point != self.form.move.point():
            raise AssertionError("未点击实际移动按钮")
        self.index += 1

    def number(self, point, value):
        if point != (self.form.xField, self.form.yField)[len(self.coords) % 2].point():
            raise AssertionError("坐标输入框不正确")
        self.coords.append(value)


class FlowTest(unittest.TestCase):
    def testStartFromOtherMaps(self):
        for origin in ("苏州", "洛阳", "大理", "光明殿", "大理寺", "地府入口", "苗人洞"):
            with self.subTest(origin=origin):
                role = newRole()
                io = Replay("雪原", origin)
                io.index = 3
                ReturnTask(role, io).cycle()
                self.assertEqual(io.actions, [role["actions"]["dismount"]["key"], "M"])
                self.assertEqual(io.coords, [107, 109])
                self.assertEqual(io.index, 8)

    def testStartInTargetMapThenChangeMap(self):
        role = newRole()
        role["scene"] = "苗人洞"
        io = Replay("苗人洞", "苏州")
        io.index = 6
        task = ReturnTask(role, io)
        task.cycle()
        self.assertEqual(io.coords, [107, 109])
        self.assertEqual(io.actions, [])
        io.index = 6  # 到点后在本图走动，不重复寻路
        task.cycle()
        self.assertEqual(io.index, 6)
        io.index = 3  # 离开目标地图，重新回点
        io.coords.clear()
        task.cycle()
        self.assertIn("M", io.actions)
        self.assertEqual(io.index, 8)

    def testStartAtDestination(self):
        role = newRole()
        role["actions"]["battle"] = {"enabled": True, "key": "F3"}
        io = Replay("雪原")
        io.index = 8
        task = ReturnTask(role, io)
        task.cycle()
        task.cycle()
        self.assertEqual(io.coords, [])
        self.assertEqual(io.actions, ["F3"])

    def testSingleMisreadAfterArrival(self):
        io = Replay("雪原")
        io.index = 8
        task = ReturnTask(newRole(), io)
        task.cycle()
        io.position = Mock(side_effect=[("苏州", (10, 20)), ("雪原", (15, 28))])
        task.cycle()
        self.assertTrue(task.completed)
        self.assertEqual(io.actions, [])

    def testUnknownOriginBlocksInput(self):
        io = Replay("雪原")
        io.position = lambda: (None, None)
        with self.assertRaisesRegex(Uncertain, "地图名无法确认"):
            ReturnTask(newRole(), io).cycle()
        self.assertEqual((io.actions, io.index), ([], 0))

    def testNoToggleOrScrollWhenNpcIsMissing(self):
        io = Replay("雪原")
        io.index = 1
        io.npc = lambda: None
        with self.assertRaisesRegex(Uncertain, "寻找孟婆"):
            ReturnTask(newRole(), io).cycle()
        self.assertEqual(io.index, 1)
        self.assertFalse(io.foreground)

    def testArrivalMustBeConsecutive(self):
        io = Replay("雪原")
        io.position = Mock(side_effect=[("雪原", pos) for pos in
                                        ((107, 109), None, (107, 109), (107, 109))])
        ReturnTask(newRole(), io).verifyArrival()
        self.assertEqual(io.position.call_count, 4)

    def testNoClickAfterForegroundFailure(self):
        io = Replay("雪原")
        io.see = Mock(side_effect=[io, Uncertain("无法切换前台")])
        task = ReturnTask(newRole(), io)
        with patch.object(task, "until", return_value=None):
            with self.assertRaisesRegex(Uncertain, "前台"):
                task.transition("寻路", lambda v: v.entry(), lambda v: None)
        self.assertEqual(io.index, 1)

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

    def testFailureImageLifetime(self):
        class FailedTask(ReturnTask):
            def run(self):
                self.io.view = ReturnVision(np.zeros((700, 900, 3), np.uint8))
                self.io.view.search("坐标栏", Box(550, 240, 170, 100))
                self.io.shot = Mock(source="模拟")
                raise Uncertain("坐标未确认")

        manager = TaskManager(GameIO, FailedTask)
        a, b = newRole(), newRole()
        def waitForEnd(role):
            with manager.lock:
                worker = manager.workers.get(role["id"])
            if worker:
                worker[2].join(2)

        try:
            manager.start(a, 1, 12)
            waitForEnd(a)
            state = manager.snapshot()[a["id"]]
            self.assertTrue(state["hasFailure"])
            self.assertNotIn("data:image", str(state))
            self.assertTrue(manager.failures[a["id"]]["src"].startswith("data:image/jpeg"))
            manager.start(b, 2, 13)
            waitForEnd(b)
            self.assertEqual(len(manager.failures), 2)
            with manager.lock:
                manager.start(a, 1, 12)
                self.assertNotIn(a["id"], manager.failures)
                self.assertIn(b["id"], manager.failures)
        finally:
            manager.shutdown()
        self.assertEqual(manager.failures, {})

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
