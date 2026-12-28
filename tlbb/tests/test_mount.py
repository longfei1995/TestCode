"""仅使用内存图像、模拟按键和临时角色目录。"""
import sys
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from desktop_api import DesktopApi
from game_io import Stopped
from mount_icon import decodeIcon
from mount_learning import MountLearning
from mount_samples import learnedRole
from return_task import ReturnTask
from return_vision import ReturnVision, Uncertain
from role_config import RoleStore, newRole, validateRole
from task_manager import TaskManager


def frame(icons, icon=None, scale=1, scene="大理", xy=(12, 34)):
    image = np.zeros((720, 1280, 3), np.uint8)
    image[33:37, 82:196] = (0, 0, 240)
    image[42:46, 82:196] = (240, 50, 25)
    for i, label in enumerate(icons):
        if label == " ":
            continue
        x, y = 820+31*(i%6), 66+42*(i//6)
        image[y:y+28, x:x+28] = (85, 125, 150)
        color = (40, 80, 200) if label == "X" else ((ord(label)*57)%255, 0, 12)
        image[y+2:y+26, x+2:x+26] = color
    if scale != 1:
        image = cv2.resize(image, None, fx=scale, fy=scale)
    view = ReturnVision(image, mountIcon=icon)
    view.position = lambda: (scene, xy)
    view.revive = view.systemOptions = view.travelBlocked = lambda: False
    return view


class IconTest(unittest.TestCase):
    def setUp(self):
        self.icon = decodeIcon(learnedRole()["mountIcon"])

    def testAllRowsAndScales(self):
        for scale in (0.8, 1, 1.25, 1.5, 1.75, 2):
            for count in (1, 6, 7, 12, 15, 40):
                with self.subTest(scale=scale, count=count):
                    view = frame("A"*(count-1)+"X", self.icon, scale)
                    self.assertIs(view.mountState(), True, view.mountReason)
                    self.assertEqual(view.hits["坐骑状态"], view.statusBar().boxes[count-1])
                    self.assertEqual(len(view.statusBar().tiles), count)

    def testNoNameOrCountFallback(self):
        for icons in ("AB", "ABCDE", "ABCDEFGH"):
            view = frame(icons, self.icon)
            view.image[260:270, 615:665] = (240, 55, 120)
            view.ocr = Mock(side_effect=AssertionError("不应读取角色名称"))
            self.assertIs(view.mountState(), False)
        self.assertIsNone(frame("AX").mountState())
        self.assertIsNone(frame("X", self.icon+11).mountState())

    def testIncompleteAmbiguousOrHidden(self):
        for icons in ("", " AB", "A CD", "AB      X", "XX", "AXBCDEFX"):
            with self.subTest(icons=icons):
                self.assertIsNone(frame(icons, self.icon).mountState())
        view = frame("AX", self.icon)
        view.image[66:68, 851:879] = 0
        self.assertIsNone(view.mountState())

    def testLostUnrelatedBuffDoesNotConfirmDismount(self):
        io = Mock(foreground=False)
        io.exclusive.return_value = nullcontext()
        io.see.side_effect = lambda **_: frame("ABCDEFGX" if not io.key.called else "ABCDFGX", io.mountIcon)
        task = ReturnTask(learnedRole(), io)
        self.assertFalse(task.changeMount(False, "大理", (12, 34)))
        self.assertFalse(task.changeMount(True, "地府"))
        self.assertEqual(io.key.call_count, 2)

    def testUnknownNeverProbes(self):
        io = Mock(foreground=False)
        io.see.side_effect = lambda **_: frame("A B", io.mountIcon)
        self.assertFalse(ReturnTask(learnedRole(), io).changeMount(True, "大理"))
        io.key.assert_not_called()


class LearningTest(unittest.TestCase):
    def setUp(self):
        self.role = newRole()
        self.role["actions"]["dismount"]["key"] = "F8"
        self.io = Mock(foreground=False)
        self.io.exclusive.return_value = nullcontext()
        self.before = frame("ABCDEFG")
        self.after = frame("ABCDEFXG")
        self.task = MountLearning(self.role, self.io)

    def testBothDirectionsWithDelayedCasting(self):
        for first, second in ((self.before, self.after), (self.after, self.before)):
            self.io.key.reset_mock()
            self.io.see.side_effect = [first]*4 + [second]*4 + [first]*2
            icon = self.task.run()
            self.assertEqual(icon, learnedRole()["mountIcon"])
            self.assertEqual([c.args for c in self.io.key.call_args_list], [("F8",), ("F8",)])

    def testRemountCanRestoreSameIconInDifferentSlot(self):
        self.io.see.side_effect = [self.after]*2 + [self.before]*3 + [frame("XABCDEFG")]*2
        self.assertEqual(self.task.run(), learnedRole()["mountIcon"])

    def testHellOrMissingCoordinatesBeforeKey(self):
        for view in (frame("AB", scene="地府"), frame("AB", xy=None), frame("AB", scene=None),
                     frame("A C"), frame("")):
            self.io.see.return_value = view
            with self.assertRaises(Uncertain):
                self.task.run()
        self.io.key.assert_not_called()

    def testMovedBlockedOrChangedBeforeKey(self):
        blocked = frame("ABCDEFG")
        blocked.travelBlocked = lambda: True
        for view in (frame("ABCDEFG", xy=(13, 34)), frame("ABCDEFG", scene="地府"),
                     frame("ABCDEFG", scale=2), frame("AB"), blocked):
            self.io.see.side_effect = [self.before, view]
            with self.assertRaises(Uncertain):
                self.task.run()
        self.io.key.assert_not_called()

    def testAmbiguousFirstChangeNeverTogglesBack(self):
        for frames in ([self.before]*10, [frame("AABCDEFG")], [frame("ABCXXDEFG")],
                       [frame("ABXDEFG")], [self.after, self.before], [self.after]*2+[self.before]):
            self.io.key.reset_mock()
            self.io.see.side_effect = [self.before]*2 + frames
            with self.assertRaises(Uncertain):
                self.task.run()
            self.io.key.assert_called_once_with("F8")

    def testRestoreMustMatchOriginal(self):
        self.io.see.side_effect = [self.before]*2+[self.after]*3+[frame("ABCEFXG")]
        with self.assertRaisesRegex(Uncertain, "未恢复"):
            self.task.run()
        self.assertEqual(self.io.key.call_count, 2)

    def testStopBetweenPresses(self):
        self.io.see.return_value = self.before
        self.io.wait.side_effect = [None, Stopped()]
        with self.assertRaises(Stopped):
            self.task.run()
        self.io.key.assert_called_once_with("F8")


class MountStoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.store = RoleStore(folder.name)
        with patch("desktop_api.RoleStore", return_value=self.store), patch("desktop_api.ClickHotkeys"):
            self.api = DesktopApi(enableHotkeys=False)
        self.addCleanup(self.api._close)
        self.api._binding = Mock()
        self.role = next(iter(self.store.roles.values()))
        self.io = Mock(foreground=False)
        self.io.exclusive.return_value = nullcontext()
        self.api._tasks.ioFactory = Mock(return_value=self.io)

    def testAllEntrypointsRequireLearnedRole(self):
        legacy = self.role.copy()
        del legacy["mountIcon"]
        self.assertIsNone(validateRole(legacy)["mountIcon"])
        with self.assertRaises(ValueError):
            validateRole(dict(legacy, mountIcon="broken"))
        with self.assertRaisesRegex(ValueError, "学习"):
            self.api.start(dict(legacy, mountIcon=learnedRole()["mountIcon"]), 1, 2)
        with self.assertRaisesRegex(ValueError, "学习"):
            TaskManager().start(legacy, 1, 2)
        with self.assertRaisesRegex(ValueError, "学习"):
            ReturnTask(legacy, self.io)
        self.api._tasks.ioFactory.assert_not_called()
        self.assertFalse(self.api._tasks.workers)

    def learn(self):
        with self.api._tasks.lock:
            self.api.learnMount(self.role, 1, 2)
            worker = self.api._tasks.workers[self.role["id"]][2]
        worker.join(3)
        self.assertFalse(worker.is_alive())
        return self.api.status()[self.role["id"]]

    def testPersistenceIsolationAndStalePage(self):
        other = self.api.create()
        self.io.see.side_effect = lambda **_: frame("AXBC" if self.io.key.call_count%2 else "ABC")
        state = self.learn()
        self.assertEqual(state["status"], "idle", state["step"])
        icon = state["mountIcon"]
        self.assertEqual(icon, learnedRole()["mountIcon"])
        self.assertEqual(self.api.save(self.role)["mountIcon"], icon)
        self.io.see.side_effect = lambda **_: frame("ABC", scene="地府")
        self.assertEqual(self.learn()["status"], "paused")
        self.assertEqual(self.io.key.call_count, 2)
        rows = RoleStore(self.folder).roles
        self.assertEqual(rows[self.role["id"]]["mountIcon"], icon)
        self.assertIsNone(rows[other["id"]]["mountIcon"])
        with patch.object(self.api._tasks, "start") as start:
            self.api.start(self.role, 1, 2)
            self.assertEqual(start.call_args.args[0]["mountIcon"], icon)

    def testMutexAndStopBeforeCommit(self):
        ready, finish = threading.Event(), threading.Event()
        def delayed(_):
            ready.set()
            finish.wait(3)
            return learnedRole()["mountIcon"]
        with patch.object(MountLearning, "run", delayed):
            self.api.learnMount(self.role, 1, 2)
            try:
                self.assertTrue(ready.wait(2))
                manager = self.api._tasks
                for args in (("learn", "other", 1), ("keys", self.role["id"], 3), ("click", "click", None)):
                    with self.assertRaises(ValueError):
                        manager.checkStart(*args)
                self.api.stop(self.role["id"])
            finally:
                finish.set()
                self.api._tasks.shutdown()
        self.assertIsNone(RoleStore(self.folder).roles[self.role["id"]]["mountIcon"])
