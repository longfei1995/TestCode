"""用可控时钟、内存图像和模拟窗口验证行程，绝不调用系统输入。"""
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from game_io import Stopped
from return_task import RestartRoute, ReturnTask, RouteFailure
from return_vision import Box, ReturnVision, Uncertain, kMountBgr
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

    def addIcon(self, view, index=0, x=855, border=True):
        # 使用分块色值构造测试图标，不依赖或保存用户截图。
        icon = view.image[63:91, x:x+28]
        if border:
            icon[:] = (85, 125, 150)
        blocks = kMountBgr[index].reshape(4, 4, 3)
        icon[2:-2, 2:-2] = blocks.repeat(6, axis=0).repeat(6, axis=1)

    def testCloseCameraNeedsBothIconAndName(self):
        for i in range(len(kMountBgr)):
            view = self.sample(225)
            self.addIcon(view, i, x=850+31*i)
            self.assertIs(view.mountState(), True)
            self.assertIn("坐骑状态", view.hits)
        for view in (self.sample(225, name="路人"), self.sample(225, extra=True), self.sample(42)):
            self.addIcon(view)
            self.assertIsNone(view.mountState())
        self.assertIsNone(self.sample(225).mountState())

    def testIgnoreWrongRegionAndUnframedIcons(self):
        view = self.sample(200)
        self.addIcon(view, border=False)
        self.addIcon(view, x=100)
        self.assertIsNone(view.mountState())
        view = self.sample(200)
        self.addIcon(view)
        view.image[65:89, 857:881] = (20, 110, 185)
        self.assertIsNone(view.mountState())

    def testScaledAndCompressedIcon(self):
        view = self.sample(180)
        self.addIcon(view)
        for scale in (0.8, 1.25, 1.5, 2):
            image = cv2.resize(view.image, None, fx=scale, fy=scale)
            image = cv2.imdecode(cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])[1], 1)
            with self.subTest(scale=scale):
                self.assertIsNotNone(ReturnVision(image).mountIcon(scale))

    def testDistantMountWithLargeText(self):
        for lift, shift, paired, expected in (
            (104, 8, True, True), (66, -8, True, None),
            (94, -36, True, True), (104, 8, False, None),
        ):
            with self.subTest(lift=lift, shift=shift, paired=paired):
                sample = self.sample(42)
                self.addIcon(sample, index=3)
                view = ReturnVision(cv2.resize(sample.image, None, fx=2, fy=2))
                view.mountScale = lambda: (2, paired)
                view.single = lambda _: "小明"
                box = Box(1280+shift-69, 720-lift-15, 138, 30)
                view.matchNames = Mock(side_effect=[[box], []])
                self.assertIs(view.mountState(), expected)

    def testWalkingAfterTurnNeedsOutline(self):
        for shift, outline, expected in ((-19, True, False), (-19, False, None), (-24, True, None)):
            view = ReturnVision(np.zeros((1826, 2558, 3), np.uint8))
            view.mountScale = lambda: (2, True)
            view.single = lambda _: "小明"
            box = Box(1279+shift-69, 832, 138, 30)
            if outline:
                view.crop(box)[:, ::6] = 255
            view.matchNames = Mock(side_effect=[[box], []])
            self.assertIs(view.mountState(), expected)

    def testClassicBarsAndCenteredName(self):
        view = self.sample(64)
        view.image[33:37] = 0
        view.image[32:38, 67:207] = (0, 0, 240)
        view.image[41:45, 67:170] = (235, 40, 15)
        view.image[289:303, 615:665] = (240, 55, 120)
        self.assertEqual(view.mountScale(), (1, True))
        self.assertIs(view.mountState(), False)
        shifted = ReturnVision(np.roll(view.image, 11, axis=1), view.ocr)
        shifted.image[:110] = view.image[:110]
        self.assertIsNone(shifted.mountState())

    def testNamePaddingRetryAndCache(self):
        view = self.sample(44)
        view.ocr = Mock(side_effect=[[("小明", 0.99)], [("小明", 0.5)], [("小明", 0.95)]])
        self.assertIs(view.mountState(), False)
        self.assertIs(view.mountState(), False)
        self.assertEqual(view.ocr.call_count, 3)
        self.assertIn("步行", view.mountReason)

    def testScaledWalkingNameWithTrailingDot(self):
        def sample(portraitDot=True, overheadDot=True, name="小明：", shift=0):
            image = np.zeros((1080, 1920, 3), np.uint8)
            image[66:76, 164:420] = (0, 0, 240)
            image[80:88, 164:334] = (235, 40, 15)
            gold, purple = (100, 190, 240), (240, 55, 120)
            image[32:54, 260:310] = gold
            if portraitDot:
                image[48:52, 324:328] = gold
            image[461:485, 914+shift:990+shift] = purple
            if overheadDot:
                image[483:487, 1002+shift:1006+shift] = purple
            # 脚下特效的零星像素不应拉高文字框。
            image[487:491, 950:952] = image[489:491, 952:954] = purple
            image[489:495, 980:984] = (240, 145, 155)
            # 附近玩家的蓝字与本人紫字仅相隔几像素。
            image[477:501, 856:910] = (255, 0, 0)
            def ocr(crop, single):
                return [("小明" if crop.shape[1] > 800 else name, 0.99)]
            return ReturnVision(image, ocr)

        self.assertIs(sample().mountState(), False)
        self.assertIs(sample(name="小明。").mountState(), False)
        self.assertIsNone(sample(name="小明。", portraitDot=False).mountState())
        self.assertIsNone(sample(portraitDot=False).mountState())
        self.assertIsNone(sample(overheadDot=False).mountState())
        self.assertIsNone(sample(name="小月：").mountState())
        self.assertIsNone(sample(shift=18).mountState())

    def testStatusMessages(self):
        view = self.sample(42)
        for text in ("正在传送", "眩晕", "战斗中", "定身", "取消"):
            view.words = Mock(return_value=[(text, Box(5, 5, 15, 15))])
            self.assertTrue(view.travelBlocked())
            self.assertIn(text, view.blockReason)

    def testNameAndOutlineMustOverlap(self):
        for offset, expected in ((0, False), (50, None)):
            view = ReturnVision(np.zeros((1828, 2560, 3), np.uint8))
            view.mountScale = lambda: (2, True)
            view.single = lambda _: "小明"
            view.matchNames = Mock(side_effect=[[Box(1205, 832, 119, 28)],
                                                [Box(1203, 832+offset, 138, 34)]])
            self.assertIs(view.mountState(), expected)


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
        self.battleReason = "模拟提示"
        self.panelOpen = False
        self.escapeClosesPanel = True

    def battleState(self):
        return "已开启" if "L" in self.keys else "未确认"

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

    def panel(self):
        return self.panelOpen

    def key(self, key):
        self.keys.append(key)
        if self.toggle and key == "F10":
            self.mounted = not self.mounted
        if key == "ESC" and self.escapeClosesPanel:
            self.panelOpen = False

    def revive(self):
        return Box(0, 0, 10, 10) if self.dead else None

    def click(self, point, double=False):
        if not self.dead or point != (5, 5):
            raise AssertionError("只可点击出窍")
        self.dead = False
        self.here = ("地府", (2, 3))


class BattleTest(unittest.TestCase):
    def setUp(self):
        self.io = TravelIO()
        self.role = newRole()
        self.task = ReturnTask(self.role, self.io)
        self.io.here = self.task.scene, self.task.target
        clock = patch("return_task.time.monotonic", side_effect=lambda: self.io.now)
        clock.start()
        self.addCleanup(clock.stop)

    def testStatusContinuesMonitoringAfterArrival(self):
        self.io.progress = Mock()
        self.task.cycle()
        self.assertTrue(self.task.completed)
        first = self.io.progress.call_args.kwargs
        self.assertEqual((first["phase"], first["battleState"]), ("monitoring", "已开启"))
        self.assertRegex(first["lastCheck"], r"^\d\d:\d\d:\d\d$")
        self.io.progress.reset_mock()
        self.task.cycle()
        self.io.progress.assert_called_once()
        self.assertEqual(self.io.progress.call_args.kwargs["phase"], "monitoring")
        self.assertTrue(self.task.completed)

    def assertPaused(self, keys):
        with self.assertRaises(Uncertain):
            self.task.cycle()
        self.assertFalse(self.task.completed)
        self.assertFalse(any("回点完成" in msg for msg in self.io.logs))
        self.assertEqual(self.io.keys, keys)

    def testBattleForcesDismountBeforeSummon(self):
        self.role["actions"]["summon"]["enabled"] = True
        self.task.cycle()
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "F5", "L"])

    def testArrivalClosesPathPanelBeforeSummonAndBattle(self):
        self.io.panelOpen = True
        self.role["actions"]["summon"]["enabled"] = True
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "ESC", "F5", "L"])
        self.assertFalse(self.io.panelOpen)

    def testArrivalPanelThatStaysOpenPreventsBattle(self):
        self.io.panelOpen = True
        self.io.escapeClosesPanel = False
        with self.assertRaisesRegex(Uncertain, "仍未确认关闭"):
            self.task.cycle()
        self.assertFalse(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "ESC"])

    def testOneMissedPanelFrameDoesNotAllowBattle(self):
        self.io.mounted = False
        self.io.panel = Mock(side_effect=[True, False, True, True, True, True, True])
        with self.assertRaisesRegex(Uncertain, "仍未确认关闭"):
            self.task.finish()
        self.assertEqual(self.io.keys, ["ESC"])

    def testPanelReopeningAfterSummonPreventsBattle(self):
        self.role["actions"]["summon"]["enabled"] = True
        self.io.panel = Mock(side_effect=lambda: "F5" in self.io.keys)
        with self.assertRaisesRegex(Uncertain, "仍打开"):
            self.task.cycle()
        self.assertEqual(self.io.keys, ["F10", "F5"])

    def testMonitorRestartsBattleWithoutSummoningAgain(self):
        self.role["actions"]["summon"]["enabled"] = True
        self.task.cycle()
        self.io.battleState = lambda: "已开启" if self.io.keys.count("L") == 2 else "已关闭"
        self.task.cycle()
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "F5", "L", "L"])

    def testMonitorOnlyReturnsAfterConfirmedOff(self):
        self.task.cycle()
        target = self.io.here
        self.io.here = ("雪原", (12, 35))
        self.task.sendDestination = Mock(side_effect=lambda: setattr(self.io, "here", target))
        self.task.cycle()
        self.task.sendDestination.assert_not_called()
        self.io.battleState = lambda: "已开启" if self.io.keys.count("L") == 2 else "已关闭"
        self.task.cycle()
        self.task.sendDestination.assert_called_once()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "L", "L"])

    def testMonitorIgnoresUnknownOrSingleOff(self):
        self.task.cycle()
        self.io.battleState = Mock(side_effect=["未确认", "已关闭", "已开启"])
        self.task.cycle()
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "L"])

    def testMonitorCannotToggleIfEvidenceDisappears(self):
        self.task.cycle()
        self.io.battleState = Mock(side_effect=["已关闭", "已关闭", "未确认"])
        with self.assertRaisesRegex(Uncertain, "无法复核"):
            self.task.cycle()
        self.assertFalse(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "L"])

    def testObscuredMountRecoversBeforeBattle(self):
        self.io.mountState = lambda: None if self.io.now < 3 else False
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["L"])

    def testUnknownOrFailedMountBlocksBattle(self):
        self.io.mounted = None
        self.assertPaused([])
        self.io.mounted = True
        self.io.toggle = False
        self.assertPaused(["F10", "F10"])

    def testMountChangesAfterSummon(self):
        self.role["actions"]["summon"]["enabled"] = True
        self.io.mountState = lambda: "F5" in self.io.keys
        self.assertPaused(["F5"])

    def testPetHidesNameAfterConfirmedDismount(self):
        self.role["actions"]["summon"]["enabled"] = True
        self.io.mountState = lambda: None if "F5" in self.io.keys else self.io.mounted
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "F5", "L"])

    def testAlreadyOnDoesNotToggle(self):
        self.io.mounted = False
        self.io.battleState = lambda: "已开启"
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, [])

    def testUnknownAfterPressNeverTogglesAgain(self):
        self.io.battleState = lambda: "未确认"
        self.assertPaused(["F10", "L"])

    def testBriefMessageCapturedBeforeSlowOcr(self):
        def press(key):
            self.io.keys.append(key)
            self.io.pressedAt = self.io.now

        def capture(front=False):
            view = Mock(wraps=self.io)
            view.mapName = "雪原"
            visible = "L" in self.io.keys and self.io.now - self.io.pressedAt < 0.5
            def read():
                self.io.wait(1)
                return "已开启" if visible else "未确认"
            view.battleState = read
            view.battleReason = "短暂提示"
            return view

        self.io.mounted = False
        self.io.see = capture
        self.io.key = press
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["L"])

    def testOffDisappearsBeforeRetry(self):
        self.io.mounted = False
        self.io.battleState = lambda: "已关闭" if self.io.now < 4.3 else "未确认"
        self.assertPaused(["L"])

    def testSlowOcrStillRechecksDelayedStatus(self):
        states = iter(["未确认", "未确认", "未确认", "已开启", "已开启"])
        def read():
            self.io.wait(4)
            return next(states)

        self.io.battleState = read
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "L"])

    def testSinglePositiveIsNotEnough(self):
        states = iter(["未确认", "已开启", "未确认"])
        self.io.battleState = lambda: next(states, "已关闭")
        self.assertPaused(["F10", "L"])

    def testDelayedSuccessAndChasingOnSameMap(self):
        states = iter(["已关闭", "已关闭", "已关闭", "未确认", "已开启", "已开启"])
        self.io.battleState = lambda: next(states)
        self.io.position = lambda: ("雪原", (10, 11)) if "L" in self.io.keys else self.io.here
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "L"])

    def testRecheckAndRetryOnlyWhenOff(self):
        self.io.battleState = lambda: "已开启" if self.io.keys.count("L") == 2 else "已关闭"
        self.io.mountState = lambda: self.io.keys == ["L"]
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["L", "F10", "L"])

    def testTwoFailedAttemptsPause(self):
        self.io.battleState = lambda: "已关闭"
        self.assertPaused(["F10", "L", "L"])

    def testMapChangeAfterPress(self):
        self.io.position = lambda: ("苏州", (10, 11)) if "L" in self.io.keys else self.io.here
        self.assertPaused(["F10", "L"])

    def testDeathAfterPress(self):
        self.io.revive = lambda: "L" in self.io.keys
        self.assertPaused(["F10", "L"])

    def testContradictoryBattleAndMount(self):
        self.io.mountState = lambda: "L" in self.io.keys
        self.assertPaused(["L"])

    def testBlockedOrConflictingStatusStopsBeforeKey(self):
        self.io.mounted = False
        for state in ("受限", "冲突"):
            self.io.battleState = lambda: state
            self.assertPaused([])


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.io = TravelIO()
        self.role = dict(newRole(), interval=7)
        self.task = ReturnTask(self.role, self.io)
        self.end = self.task.scene, self.task.target
        clock = patch("return_task.time.monotonic", side_effect=lambda: self.io.now)
        clock.start()
        self.addCleanup(clock.stop)

    def testReplanFromNewMapAfterCooldown(self):
        self.task.navigate = Mock(side_effect=RouteFailure("多次重新寻路后仍停滞"))
        wait = self.io.wait
        def moveDuringWait(seconds=0):
            if seconds == 7:
                self.io.here = ("大理", (1, 2))
            wait(seconds)
        self.io.wait = moveDuringWait
        self.task.goToMap = Mock(side_effect=lambda origin: setattr(self.io, "here", self.end))
        self.task.cycle()
        self.task.goToMap.assert_called_once_with("大理")
        self.task.navigate.assert_called_once()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "L"])

    def testArrivalDuringCooldownSkipsRoute(self):
        def arrive():
            self.io.here = self.end
            raise RouteFailure("等待超时")
        self.task.navigate = Mock(side_effect=arrive)
        self.task.cycle()
        self.task.navigate.assert_called_once()
        self.assertTrue(self.task.completed)
        self.assertGreaterEqual(self.io.now, 7)

    def testStillWalkingAfterCooldownDoesNotReissue(self):
        self.task.navigate = Mock(side_effect=RouteFailure("寻路超时"))
        self.io.position = lambda: ("雪原", (int(2*self.io.now), 17)) if self.io.now < 14 else self.end
        self.task.cycle()
        self.task.navigate.assert_called_once()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "L"])

    def testDisabledRevivePausesWithoutRetry(self):
        def die():
            self.io.dead = True
            self.task.see(beforeInput=True)
        self.task.navigate = Mock(side_effect=die)
        with self.assertRaisesRegex(Uncertain, "未开启死亡后立即起身"):
            self.task.cycle()
        self.task.navigate.assert_called_once()
        self.assertTrue(self.io.dead)
        self.assertEqual(self.io.now, 0)

    def testPersistentRouteFailuresEventuallyReachTarget(self):
        def navigate():
            if self.task.navigate.call_count <= 25:
                raise RouteFailure("寻路失败")
            self.io.here = self.end
            self.task.verifyArrival()
        self.task.navigate = Mock(side_effect=navigate)
        self.task.cycle()
        self.assertEqual(self.task.navigate.call_count, 26)
        self.assertEqual(sum("7 秒后重新定位" in line for line in self.io.logs), 25)
        self.assertFalse(self.task.inTrip)
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "L"])

    def testSingleIntervalForRecoveryAndMonitoring(self):
        self.role["interval"] = 13
        self.task.routeOnce = Mock(side_effect=[RouteFailure("超时"), None, None])
        waits = []
        def stopAfterMonitoring(seconds=0):
            if seconds:
                waits.append(seconds)
                if len(waits) == 3:
                    raise Stopped()
        self.io.wait = stopAfterMonitoring
        with self.assertRaises(Stopped):
            self.task.run()
        self.assertEqual(waits, [13, 13, 13])
        self.assertEqual([call.args[0] for call in self.task.routeOnce.call_args_list], [False, True, False])

    def testStopDuringCooldown(self):
        self.task.navigate = Mock(side_effect=RouteFailure("寻路失败"))
        def cancel(seconds=0):
            self.assertEqual(seconds, 7)
            self.assertFalse(self.task.inTrip)
            raise Stopped()
        self.io.wait = cancel
        with self.assertRaises(Stopped):
            self.task.cycle()
        self.task.navigate.assert_called_once()
        self.assertEqual(self.io.keys, [])

    def testRepeatedDeathsReviveBeforeCooldownUntilSuccess(self):
        self.role["revive"] = True
        self.io.here = ("大理", (1, 2))
        def die(origin):
            if self.task.goToMap.call_count == 9:
                self.io.here = self.end
                return
            self.io.dead = True
            self.task.see(beforeInput=True)
        self.task.goToMap = Mock(side_effect=die)
        wait = self.io.wait
        def verifyCooldown(seconds=0):
            if seconds == 7:
                self.assertFalse(self.io.dead)
                self.assertEqual(self.io.here[0], "地府")
            wait(seconds)
        self.io.wait = verifyCooldown
        self.task.cycle()
        self.assertEqual(self.task.goToMap.call_count, 9)
        self.assertEqual(sum("7 秒后" in line for line in self.io.logs), 8)
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "L"])

    def testUnsafeInputCannotBeRetried(self):
        self.task.navigate = Mock(side_effect=Uncertain("窗口位置变化"))
        with self.assertRaisesRegex(Uncertain, "窗口位置变化"):
            self.task.cycle()
        self.task.navigate.assert_called_once()
        self.assertEqual(self.io.now, 0)


class TravelTest(unittest.TestCase):
    def setUp(self):
        self.io = TravelIO()
        self.role = newRole()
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
        self.assertEqual(self.io.keys, ["L"])
        self.assertTrue(any("落马" in line for line in self.io.logs))
        self.assertTrue(any("位置有变化" in line for line in self.io.logs))
        self.assertTrue(any("连续两帧确认到达" in line for line in self.io.logs))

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
        self.assertEqual(self.io.keys, [self.key, self.key, "L"])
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
        self.assertIn("坐标未识别，无法判断是否移动", self.io.logs[0])
        self.assertFalse(any("读数相同" in line for line in self.io.logs))
        self.assertLess(len(self.io.logs), 16)

    def testControlAndTransferDelay(self):
        self.io.position = lambda: self.end if self.io.now > 26 else self.io.here
        self.io.blocked = True
        self.io.blockReason = "画面出现“定身”"
        self.task.resumeTravel = Mock()
        self.task.verifyArrival()
        self.task.resumeTravel.assert_not_called()
        self.assertTrue(any("定身" in line and "暂不重发" in line for line in self.io.logs))
        self.assertTrue(any("(14, 25)" in line and "停留 12 秒" in line for line in self.io.logs))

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

    def testObscuredFirstFrameNeedsTwoClearFrames(self):
        self.io.mountState = Mock(side_effect=[None, False, False, True, True])
        self.assertTrue(self.task.changeMount(True, "雪原"))
        self.assertEqual(self.io.keys, [self.key])

    def testObscuredThenConflictingNeverToggles(self):
        self.io.mountState = Mock(side_effect=[None, False, True])
        self.assertFalse(self.task.changeMount(True, "雪原"))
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
        self.assertEqual(self.io.keys, [self.key, "L"])

    def testWaitForManualReviveBeforeStarting(self):
        self.io.progress = Mock()
        self.io.dead = True
        self.task.cycle()
        self.io.progress.assert_called_once_with(phase="waitingRevive", battleState=None)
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

    def testDeathJustBeforeArrivalKey(self):
        self.task.inTrip = True
        self.task.nextDeathCheck = self.io.now + 5
        self.io.here = self.end
        self.io.dead = True
        self.io.healthScale = lambda: 1
        with self.assertRaisesRegex(Uncertain, "途中死亡"):
            self.task.finish()
        self.assertEqual(self.io.keys, [])

    def testNoMountToggleAfterChangingMap(self):
        self.io.mounted = False
        self.io.position = Mock(side_effect=[self.io.here, ("苏州", (15, 20))])
        self.assertFalse(self.task.changeMount(True, "雪原"))
        self.assertEqual(self.io.keys, [])
