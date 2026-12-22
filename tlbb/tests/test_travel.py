"""用可控时钟、内存图像和模拟窗口验证行程，绝不调用系统输入。"""
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from return_task import RestartRoute, ReturnTask
from return_vision import Box, ReturnVision, Uncertain
from role_config import newRole


class MountVisionTest(unittest.TestCase):
    def sample(self, lift, name="小明", extra=False):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[33:37, 82:196] = (0, 0, 240)
        image[355-lift:365-lift, 615:665] = (240, 55, 120)
        if extra:
            image[250:260, 615:665] = (240, 55, 120)
        def ocr(crop, single):
            return [("小明" if crop.shape[1] > 350 else name, 0.99)]
        return ReturnVision(image, ocr)

    def testMountEvidence(self):
        self.assertIs(self.sample(90).mountState(), True)
        self.assertIs(self.sample(42).mountState(), False)
        self.assertIsNone(self.sample(65).mountState())
        self.assertIsNone(self.sample(90, name="路人").mountState())
        self.assertIsNone(self.sample(42, extra=True).mountState())
        self.assertIsNone(ReturnVision(np.zeros((420, 600, 3), np.uint8)).mountState())

    def testStatusMessages(self):
        view = self.sample(42)
        for text in ("正在传送", "眩晕", "战斗中", "定身", "取消"):
            view.words = Mock(return_value=[(text, Box(5, 5, 15, 15))])
            self.assertTrue(view.travelBlocked())


class TravelIO:
    def __init__(self):
        self.now = 0
        self.here = ("雪原", (14, 25))
        self.foreground = False
        self.mounted = True
        self.dead = False
        self.blocked = False
        self.keys = []
        self.logs = []
        self.toggle = True
        self.mapName = "雪原"

    def report(self, text):
        self.logs.append(text)

    def exclusive(self):
        return nullcontext()

    def wait(self, seconds=0):
        self.now += seconds

    def position(self):
        return self.here

    def see(self, front=False):
        self.foreground = self.foreground or front
        return self

    def mountState(self):
        return self.mounted

    def healthScale(self):
        return None if self.dead else 1

    def travelBlocked(self):
        return self.blocked

    def key(self, key):
        self.keys.append(key)
        if self.toggle:
            self.mounted = not self.mounted

    def revive(self):
        return Box(0, 0, 10, 10) if self.dead else None

    def click(self, point, double=False):
        if not self.dead or point != (5, 5):
            raise AssertionError("只可点击出窍")
        self.dead = False
        self.here = ("地府", (2, 3))


class TravelTest(unittest.TestCase):
    def setUp(self):
        self.io = TravelIO()
        self.role = newRole()
        self.role["actions"]["dismount"]["enabled"] = True
        self.key = self.role["actions"]["dismount"]["key"]
        self.task = ReturnTask(self.role, self.io)
        self.end = (self.task.scene, self.task.target)
        clock = patch("return_task.time.monotonic", side_effect=lambda: self.io.now)
        clock.start()
        self.addCleanup(clock.stop)

    def testOnFootStillMoving(self):
        self.task.riding = True
        self.io.mounted = False
        self.io.position = lambda: ("雪原", (int(self.io.now), 17)) if self.io.now < 20 else self.end
        self.task.verifyArrival()
        self.task.finish()
        self.assertEqual(self.io.keys, [])
        self.assertTrue(any("落马" in line for line in self.io.logs))

    def testLocalRemountAndResume(self):
        self.io.mounted = False
        def resume(xy):
            self.assertEqual(xy, (14, 25))
            self.io.here = self.end
            return True
        self.task.sendDestination = Mock(side_effect=resume)
        self.task.verifyArrival()
        self.task.sendDestination.assert_called_once()
        self.assertEqual(self.io.keys, [self.key])
        self.assertTrue(self.io.mounted)
        self.task.finish()
        self.assertEqual(self.io.keys, [self.key, self.key])
        self.assertFalse(self.io.mounted)

    def testWorldRecovery(self):
        self.io.here = ("大理", (29, 45))
        self.task.worldRoute = Mock(side_effect=lambda *_: setattr(self.io, "here", self.end))
        self.task.watchTravel(world=True)
        self.task.worldRoute.assert_called_once_with("大理", (29, 45))
        self.assertEqual(self.io.keys, [])

    def testNoDataIsNotAStall(self):
        self.io.position = lambda: ("雪原", None)
        self.task.resumeTravel = Mock()
        with self.assertRaisesRegex(Uncertain, "无法确认实际坐标"):
            self.task.verifyArrival()
        self.task.resumeTravel.assert_not_called()

    def testControlAndTransferDelay(self):
        self.io.position = lambda: self.end if self.io.now > 26 else self.io.here
        self.io.blocked = True
        self.task.resumeTravel = Mock()
        self.task.verifyArrival()
        self.task.resumeTravel.assert_not_called()

    def testProgressBeforeRetry(self):
        self.io.position = Mock(side_effect=[self.io.here, self.end])
        self.task.sendDestination = Mock()
        self.assertFalse(self.task.resumeTravel(False, self.io.here))
        self.task.sendDestination.assert_not_called()

    def testStallBudget(self):
        self.task.sendDestination = Mock(return_value=True)
        with self.assertRaisesRegex(Uncertain, "仍停滞"):
            self.task.verifyArrival()
        self.assertEqual(self.task.sendDestination.call_count, 2)
        self.assertGreaterEqual(self.io.now, 36)

    def testDeadlineDuringRecovery(self):
        def slowRecovery(world, position):
            self.io.wait(100)
            self.task.see()
        self.task.resumeTravel = slowRecovery
        with self.assertRaisesRegex(Uncertain, "行程时限"):
            self.task.verifyArrival()
        self.assertIsNone(self.task.travelDeadline)
        self.assertEqual(self.io.keys, [])

    def testReturnToHellInterruptsTravel(self):
        self.task.inTrip = self.task.leftHell = True
        self.io.here = ("地府", (10, 12))
        with self.assertRaises(RestartRoute):
            self.task.verifyArrival()
        self.assertEqual(self.io.keys, [])

    def testSwitchNeedsConsistentEvidence(self):
        self.io.mountState = Mock(side_effect=[True, False])
        self.io.here = self.end
        with self.assertRaisesRegex(Uncertain, "下马"):
            self.task.finish()
        self.assertEqual(self.io.keys, [])

    def testUnclearMountNeverToggles(self):
        self.io.mounted = None
        self.io.here = self.end
        self.assertFalse(self.task.changeMount(True, "雪原"))
        with self.assertRaisesRegex(Uncertain, "下马"):
            self.task.finish()
        self.assertEqual(self.io.keys, [])

    def testMissedMountAttemptsBounded(self):
        self.io.toggle = self.io.mounted = False
        self.assertFalse(self.task.changeMount(True, "雪原"))
        self.assertEqual(self.io.keys, [self.key, self.key])
        self.assertTrue(self.io.foreground)

    def testDelayedMountDoesNotToggleTwice(self):
        self.io.mountState = lambda: self.io.now > 8
        self.assertTrue(self.task.changeMount(True, "雪原"))
        self.assertEqual(self.io.keys, [self.key])

    def testDeathOnRouteRestartsAtHell(self):
        self.io.here = ("地府", None)
        self.role["revive"] = True
        def travel(origin):
            self.assertEqual(origin, "地府")
            self.assertEqual(self.io.here[0], "地府")
            self.io.here = ("雪原", (2, 3))
            self.task.leftHell = True
        def navigate():
            if self.task.navigate.call_count == 1:
                self.io.dead = True
                self.task.verifyArrival()
            self.io.here = self.end
        self.task.goToMap = Mock(side_effect=travel)
        self.task.navigate = Mock(side_effect=navigate)
        self.task.cycle()
        self.assertEqual(self.task.goToMap.call_count, 2)
        self.assertEqual(self.io.keys, [self.key])

    def testWaitForManualReviveBeforeStarting(self):
        self.io.dead = True
        self.task.cycle()
        self.assertTrue(self.io.dead)
        self.assertEqual(self.io.keys, [])
        self.assertFalse(self.task.completed)

    def testReviveDisabledStopsActions(self):
        self.io.dead = True
        self.task.inTrip = True
        with self.assertRaisesRegex(Uncertain, "未开启"):
            self.task.finish()
        self.assertTrue(self.io.dead)
        self.assertEqual(self.io.keys, [])
