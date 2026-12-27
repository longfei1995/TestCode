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

    def crowded(self, shifted=False):
        view = self.sample(42)
        view.image[42:46, 82:196] = (240, 50, 25)
        view.image[300:360, 580:700] = (0, 0, 220)
        self.addIcon(view, index=3)
        for x, color in ((824, (210, 120, 40)), (886, (40, 75, 230))):
            view.image[63:91, x:x+28] = (85, 125, 150)
            view.image[65:89, x+2:x+26] = color
        if shifted:
            view.image[63:91, 855:883] = view.image[63:91, 886:914]
            view.image[63:91, 886:914] = 0
        view.position = lambda: ("汗血岭", (82, 53))
        view.systemOptions = lambda: None
        view.travelBlocked = lambda: False
        return view

    def testCrowdedNeedsUniqueMountAndPairedBars(self):
        view = self.crowded()
        self.assertIs(view.mountState(), True)
        self.assertIn("遮挡", view.mountReason)
        for missing in ("蓝条", "左邻", "右邻", "重复"):
            view = self.crowded()
            if missing == "蓝条":
                view.image[42:46] = 0
            elif missing == "左邻":
                view.image[63:91, 824:852] = 0
            elif missing == "右邻":
                view.image[63:91, 886:914] = 0
            else:
                self.addIcon(view, index=3, x=948)
            with self.subTest(missing=missing):
                self.assertIsNone(view.mountState())

    def testOnlyNeighborShiftProvesDismountWhileObscured(self):
        before = self.crowded()
        self.assertTrue(before.mountState())
        after = self.crowded(shifted=True)
        self.assertIsNone(after.mountState())
        self.assertTrue(after.confirmsDismount(before))
        for change in ("遮挡", "左邻变化", "角色变化", "坐骑换格"):
            after = self.crowded(shifted=True)
            if change == "遮挡":
                after.image[63:91, 855:883] = 0
            elif change == "左邻变化":
                after.image[65:89, 826:850] = 100
            elif change == "角色变化":
                after.single = lambda _: "小王"
            else:
                self.addIcon(after, index=3, x=948)
            after.mountState()
            with self.subTest(change=change):
                self.assertFalse(after.confirmsDismount(before))

    def testCrowdedDismountChecksFreshIconAndTwoFrames(self):
        role = dict(newRole(), scene="汗血岭", x=82, y=53)
        for stable, shifts, success in ((True, [True, True], True), (False, [], False),
                                        (True, [True, False, False, False], False)):
            io = TravelIO()
            task = ReturnTask(role, io)
            frames = [self.crowded(), self.crowded()]
            for shifted in shifts:
                frame = self.crowded(shifted=True)
                if not shifted:
                    frame.image[63:91, 855:883] = 0
                frames.append(frame)
            io.see = Mock(side_effect=frames)
            io.unchanged = Mock(return_value=stable)
            self.assertIs(task.changeMount(False, task.scene, task.target), success)
            io.unchanged.assert_called_once()
            self.assertEqual(io.keys, ["F10"] if stable else [])
            self.assertEqual(io.see.call_count, len(frames))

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
    missingMountName = False
    mountRow = None
    mountProfile = None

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
        self.menuOpen = False

        self.clicks = []
        self.skillVisible = False
        self.battleVisible = False
        self.battleTab = None
        self.battleButton = None
        self.fighting = False

    def skillIcon(self):
        return Box(10, 10, 20, 20)

    def unchanged(self, box):
        return box == self.battleButton

    def battleState(self):
        if not self.battleButton:
            return "未确认"
        return "已开启" if self.fighting else "已关闭"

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

    def systemOptions(self):
        return self.menuOpen

    def key(self, key):
        self.keys.append(key)
        if self.toggle and key == "F10":
            self.mounted = not self.mounted
        if key == "ESC" and self.menuOpen:
            self.menuOpen = False
        elif key == "ESC" and self.escapeClosesPanel:
            if self.battleButton:
                self.skillVisible = self.battleVisible = False
                self.battleButton = None
            else:
                self.panelOpen = False

    def showBattlePanel(self):
        self.skillVisible = self.battleVisible = True
        self.battleButton = Box(50, 50, 20, 20)

    def revive(self):
        return Box(0, 0, 10, 10) if self.dead else None

    def click(self, point, double=False):
        if not self.dead and self.foreground and not double:
            if point == (20, 20) and not self.skillVisible:
                self.clicks.append("技能")
                self.skillVisible = True
                self.battleTab = Box(30, 30, 20, 20)
            elif point == (40, 40) and self.battleTab:
                self.clicks.append("战斗")
                self.battleTab = None
                self.showBattlePanel()
            elif point == (60, 60) and self.battleButton:
                self.clicks.append("开启")
                self.fighting = True
            else:
                raise AssertionError("错误的技能面板点击")
            return
        if not self.dead or point != (5, 5):
            raise AssertionError("只可点击出窍")
        self.dead = False
        self.here = ("地府", (2, 3))


class MountProbeTest(unittest.TestCase):
    def setUp(self):
        self.io = TravelIO()
        role = newRole()
        role["actions"]["dismount"]["key"] = "F8"
        self.task = ReturnTask(role, self.io)
        self.io.unchanged = Mock(return_value=True)
        self.foot = self.frame("ABCDEFG")
        self.ride = self.frame("AXBCDEFG")
        self.io.see = lambda front=False: self.ride if len(self.io.keys)%2 else self.foot

    def frame(self, icons, name="小明"):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[33:37, 82:196] = (0, 0, 240)
        image[42:46, 82:196] = (240, 50, 25)
        for i, label in enumerate(icons):
            if label == " ":
                continue
            x, y = 820+31*(i%6), 66+42*(i//6)
            image[y:y+28, x:x+28] = (85, 125, 150)
            image[y+2:y+26, x+2:x+26] = ((ord(label)*41)%255, 0, 235)
        view = ReturnVision(image)
        view.single = lambda _: name
        view.position = lambda: self.io.here
        view.systemOptions = lambda: False
        view.travelBlocked = lambda: self.io.blocked
        return view

    def testCrossRowShiftAndDifferentCounts(self):
        for count in (1, 4, 6, 7, 12, 15):
            letters = "ABCDEFGHIJKLMNOP"[:count]
            short = self.frame(letters).statusBar()
            long = self.frame(letters[:1]+"X"+letters[1:]).statusBar()
            self.assertEqual(len(short.tiles), count)
            self.assertEqual(len(long.tiles), count+1)
            self.assertEqual(short.changedSlot(long), 1)
            self.assertEqual(long.changedSlot(short), 1)

    def testRejectBrokenOrAmbiguousSequence(self):
        self.assertIsNone(self.frame("A CD").statusBar())
        initial = self.foot.statusBar()
        for icons in ("ABCDEFG", "AXCDEFG", "ABXCDEZY", "AABCDEFG", "ABXYCDEFG"):
            self.assertIsNone(initial.changedSlot(self.frame(icons).statusBar()))
        self.assertIsNone(initial.changedSlot(self.frame("AXBCDEFG", name="小王").statusBar()))

    def testKnockedOffRemountThenDismount(self):
        self.assertTrue(self.task.changeMount(False, *self.io.here))
        self.assertFalse(self.task.riding)
        self.assertEqual(self.io.keys, ["F8", "F8"])
        self.assertTrue(any("7 → 8" in line for line in self.io.logs))
        self.assertTrue(any("8 → 7" in line for line in self.io.logs))

    def testMountedDismountOnce(self):
        self.io.see = lambda front=False: self.foot if self.io.keys else self.ride
        self.assertTrue(self.task.changeMount(False, *self.io.here))
        self.assertEqual(self.io.keys, ["F8"])

    def testWorldAndRecoveryUseSameProbe(self):
        self.task.worldRoute = Mock()
        self.task.goToMap(self.io.here[0])
        self.assertEqual(self.io.keys, ["F8"])
        self.assertTrue(self.task.riding)
        self.io.keys.clear()
        self.task.sendDestination = Mock(return_value=True)
        self.assertTrue(self.task.resumeTravel(False, self.io.here))
        self.assertEqual(self.io.keys, ["F8"])

    def testAlreadyMountedReturnsToMount(self):
        self.io.see = lambda front=False: self.foot if len(self.io.keys)%2 else self.ride
        self.assertTrue(self.task.changeMount(True, self.io.here[0]))
        self.assertTrue(self.task.riding)
        self.assertEqual(self.io.keys, ["F8", "F8"])

    def testProbeRequiresStableOrigin(self):
        self.io.blocked = True
        self.assertFalse(self.task.changeMount(True, *self.io.here))
        self.io.blocked = False
        self.io.see = Mock(side_effect=[self.foot, self.foot, self.ride])
        self.assertFalse(self.task.changeMount(True, *self.io.here))
        self.assertEqual(self.io.keys, [])

    def testNoChangeOrSingleFrameDoesNotTriggerSecondPress(self):
        for frames in ([self.foot]*10, [self.ride]+[self.foot]*9, [self.frame("ACYZ")]):
            self.io.keys.clear()
            self.io.see = Mock(side_effect=[self.foot]*6+frames)
            with self.assertRaises(Uncertain):
                self.task.changeMount(False, *self.io.here)
            self.assertEqual(self.io.keys, ["F8"])

    def testRestorationRequiresFreshEvidence(self):
        self.io.unchanged.return_value = False
        with self.assertRaisesRegex(Uncertain, "取消切回"):
            self.task.changeMount(False, *self.io.here)
        self.assertEqual(self.io.keys, ["F8"])

    def testKnockedOffAgainBeforeRestoreSkipsSecondKey(self):
        self.io.see = Mock(side_effect=[self.foot]*6 + [self.ride]*2 + [self.foot]*3)
        self.assertTrue(self.task.changeMount(False, *self.io.here))
        self.assertEqual(self.io.keys, ["F8"])
        self.assertFalse(self.task.riding)

    def testProbeWaitsForCastingAndStopsOnMovement(self):
        self.io.see = Mock(side_effect=[self.foot]*8 + [self.ride]*2)
        self.assertTrue(self.task.changeMount(True, *self.io.here))
        self.assertEqual(self.io.keys, ["F8"])
        self.io.keys.clear()
        self.ride.position = lambda: ("雪原", (18, 36))
        self.io.see = Mock(side_effect=[self.foot]*3 + [self.ride])
        with self.assertRaisesRegex(Uncertain, "位置变化"):
            self.task.changeMount(True, *self.io.here)
        self.assertEqual(self.io.keys, ["F8"])

    def testNameHiddenOnlyAfterNormalMountKey(self):
        self.foot.mountState()
        self.foot.mountState = lambda: False
        self.assertTrue(self.task.changeMount(True, *self.io.here))
        self.assertEqual(self.io.keys, ["F8"])

    def testRestoreRequiresOriginalIcons(self):
        wrong = self.frame("AXBCDEF")
        self.io.see = Mock(side_effect=[self.foot]*6 + [self.ride]*3 + [wrong]*2)
        with self.assertRaisesRegex(Uncertain, "未恢复"):
            self.task.changeMount(False, *self.io.here)
        self.assertEqual(self.io.keys, ["F8", "F8"])

    def testStopDuringProbe(self):
        def wait(seconds=0):
            if self.io.keys:
                raise Stopped()
        self.io.wait = wait
        with self.assertRaises(Stopped):
            self.task.changeMount(False, *self.io.here)
        self.assertEqual(self.io.keys, ["F8"])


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
        self.assertEqual(self.io.progress.call_args.kwargs["battleState"], "已开启（上次确认）")
        self.assertIn("上次确认", self.io.progress.call_args.kwargs["step"])
        self.assertTrue(self.task.completed)

    def testBattlePanelClosesOnceWithoutStoppingBattle(self):
        self.io.progress = Mock()
        self.task.cycle()
        self.assertFalse(self.io.battleVisible)
        self.assertTrue(self.io.fighting)
        self.io.progress.reset_mock()
        for _ in range(200):
            self.task.cycle()
        self.assertEqual(self.io.progress.call_count, 200)
        self.assertEqual(self.io.keys, ["F10", "ESC"])
        self.assertEqual(self.io.clicks, ["技能", "战斗", "开启"])
        self.assertEqual(self.io.logs.count("监测中 · 雪原 · 自动战斗已开启"), 1)

    def testEscapeIgnoredDoesNotRepeatOrFloodLog(self):
        self.io.escapeClosesPanel = False
        self.task.cycle()
        for _ in range(20):
            self.task.cycle()
        self.assertTrue(self.io.battleVisible)
        self.assertEqual(self.io.keys, ["F10", "ESC"])
        self.assertEqual(self.io.logs.count("监测中 · 雪原 · 自动战斗已开启"), 1)
        self.assertEqual(sum("不重复发送 ESC" in line for line in self.io.logs), 1)

    def testMonitoringReportsChangesAndNewArrival(self):
        self.task.cycle()
        self.task.cycle()
        self.io.showBattlePanel()
        self.io.battleButton = None  # 面板被局部遮挡
        self.task.cycle()
        self.task.cycle()
        self.io.showBattlePanel()
        self.task.cycle()
        self.task.cycle()
        self.io.fighting = False
        self.task.cycle()
        self.task.cycle()
        self.assertEqual([line.split("自动战斗")[-1] for line in self.io.logs if line.startswith("监测中")],
                         ["已开启", "未确认", "已开启", "已关闭", "已开启"])
        self.assertEqual(self.io.keys, ["F10", "ESC", "ESC"])

    def testBattleCloseSkipsChangedButtonOrMenu(self):
        self.io.mounted = False
        self.io.fighting = True
        self.io.showBattlePanel()
        self.io.unchanged = Mock(return_value=False)
        self.assertTrue(self.task.verifyBattle(clicked=False))
        self.io.unchanged.assert_called_once()
        self.io.unchanged.return_value = True
        self.io.menuOpen = True
        self.assertTrue(self.task.verifyBattle(clicked=False))
        self.assertTrue(self.io.menuOpen)
        self.assertEqual(self.io.keys, [])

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
        self.assertEqual(self.io.keys, ["F10", "F5", "ESC"])
        self.assertEqual(self.io.clicks, ["技能", "战斗", "开启"])

    def testSystemOptionsBeforeMountAndPathPanel(self):
        self.io.menuOpen = self.io.panelOpen = True
        self.task.cycle()
        self.assertEqual(self.io.keys, ["ESC", "F10", "ESC", "ESC"])
        self.assertTrue(any("连续确认系统选项菜单关闭" in log for log in self.io.logs))
        self.io.menuOpen = True
        self.task.cycle()
        self.assertTrue(self.io.menuOpen)
        self.assertEqual(self.io.keys.count("ESC"), 3)

    def testOptionsDisappearedBeforeKey(self):
        self.io.systemOptions = Mock(side_effect=[True, False, False])
        self.task.see()
        self.assertEqual(self.io.keys, [])

    def testOptionsNotClosedOrMissedOnce(self):
        self.io.systemOptions = Mock(side_effect=[True, True, False, True, True, True, True, True])
        with self.assertRaisesRegex(Uncertain, "系统选项菜单仍未确认关闭"):
            self.task.cycle()
        self.assertEqual(self.io.keys, ["ESC"])

    def testStopWhileClosingOptions(self):
        self.io.menuOpen = True
        self.io.wait = Mock(side_effect=Stopped)
        with self.assertRaises(Stopped):
            self.task.see()
        self.assertEqual(self.io.keys, ["ESC"])

    def testArrivalClosesPathPanelBeforeSummonAndBattle(self):
        self.io.panelOpen = True
        self.role["actions"]["summon"]["enabled"] = True
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "ESC", "F5", "ESC"])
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
        self.io.showBattlePanel()
        self.io.fighting = False
        self.task.cycle()
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "F5", "ESC", "ESC"])
        self.assertEqual(self.io.clicks, ["技能", "战斗", "开启", "开启"])

    def testMonitorOnlyReturnsAfterConfirmedOff(self):
        self.task.cycle()
        target = self.io.here
        self.io.here = ("雪原", (12, 35))
        self.task.sendDestination = Mock(side_effect=lambda: setattr(self.io, "here", target))
        self.task.cycle()
        self.task.sendDestination.assert_not_called()
        self.io.showBattlePanel()
        self.io.fighting = False
        self.task.cycle()
        self.task.sendDestination.assert_called_once()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "ESC", "ESC"])

    def testMonitorIgnoresUnknownOrSingleOff(self):
        self.task.cycle()
        self.io.showBattlePanel()
        self.io.battleState = Mock(side_effect=["未确认", "已关闭", "已开启"])
        self.task.cycle()
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "ESC"])

    def testMonitorCannotToggleIfEvidenceDisappears(self):
        self.task.cycle()
        self.io.showBattlePanel()
        self.io.battleState = Mock(side_effect=["已关闭", "已关闭"] + ["未确认"]*8)
        with self.assertRaisesRegex(Uncertain, "无法复核"):
            self.task.cycle()
        self.assertFalse(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "ESC"])

    def testObscuredMountRecoversBeforeBattle(self):
        self.io.mountState = lambda: None if self.io.now < 3 else False
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["ESC"])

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
        self.assertEqual(self.io.keys, ["F10", "F5", "ESC"])

    def testAlreadyOnDoesNotToggle(self):
        self.io.mounted = False
        self.io.fighting = True
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["ESC"])
        self.assertEqual(self.io.clicks, ["技能", "战斗"])

    def testExistingSkillPanelSkipsIcon(self):
        self.io.skillVisible = True
        self.io.battleTab = Box(30, 30, 20, 20)
        self.task.cycle()
        self.assertEqual(self.io.clicks, ["战斗", "开启"])

    def testNoIconOrMissingTab(self):
        self.io.skillIcon = lambda: None
        self.assertPaused(["F10"])
        self.io.skillVisible = True
        self.assertPaused(["F10"])
        self.assertEqual(self.io.clicks, [])

    def testNoSecondClickIfPanelDoesNotOpen(self):
        self.io.click = Mock()
        self.assertPaused(["F10"])
        self.io.click.assert_called_once_with((20, 20))

    def testCentralMessageCannotReplaceButton(self):
        self.io.battleVisible = True
        for state in ("已开启", "已关闭", "未确认"):
            self.io.battleState = lambda: state
            self.assertPaused(["F10"])
        self.assertEqual(self.io.clicks, [])

    def testSwitchChangesBeforeClick(self):
        self.io.battleButton = Box(50, 50, 20, 20)
        self.io.battleState = Mock(side_effect=["已关闭", "已开启", "已开启"])
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.clicks, [])

    def testSwitchChangesDuringOcr(self):
        def changed(box):
            self.io.fighting = True
            return False
        self.io.unchanged = changed
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.clicks, ["技能", "战斗"])

    def testMonitorDoesNotReopenHiddenPanelForMessage(self):
        self.task.cycle()
        self.io.battleButton = None
        self.io.battleState = lambda: "已关闭"
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.clicks, ["技能", "战斗", "开启"])

    def testUnknownAfterClickNeverTogglesAgain(self):
        self.io.battleState = lambda: "未确认" if self.io.fighting else "已关闭"
        self.assertPaused(["F10"])
        self.assertEqual(self.io.clicks.count("开启"), 1)

    def testOffDisappearsBeforeRetry(self):
        self.io.mounted = False
        self.io.battleState = lambda: "已关闭" if self.io.now < 5 else "未确认"
        self.assertPaused([])
        self.assertEqual(self.io.clicks.count("开启"), 1)

    def testSlowOcrStillRechecksDelayedStatus(self):
        states = iter(["未确认", "已开启", "已开启"])
        def read():
            self.io.wait(4)
            return next(states) if self.io.fighting else "已关闭"
        self.io.battleState = read
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.clicks.count("开启"), 1)

    def testSinglePositiveIsNotEnough(self):
        states = iter(["已开启", "未确认"])
        self.io.battleState = lambda: next(states, "已关闭") if self.io.fighting else "已关闭"
        self.assertPaused(["F10"])
        self.assertEqual(self.io.clicks.count("开启"), 1)

    def testDelayedSuccessAndChasingOnSameMap(self):
        states = iter(["已关闭", "已关闭", "未确认", "已开启", "已开启"])
        self.io.battleState = lambda: next(states) if self.io.fighting else "已关闭"
        self.io.position = lambda: ("雪原", (10, 11)) if self.io.fighting else self.io.here
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.clicks.count("开启"), 1)

    def testRecheckAndRetryOnlyWhenOff(self):
        self.io.battleState = lambda: "已开启" if self.io.clicks.count("开启") == 2 else "已关闭"
        self.io.mountState = lambda: self.io.fighting and not self.io.keys
        self.task.cycle()
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.keys, ["F10", "ESC"])
        self.assertEqual(self.io.clicks, ["技能", "战斗", "开启", "开启"])

    def testTwoFailedAttemptsPause(self):
        self.io.battleState = lambda: "已关闭"
        self.assertPaused(["F10"])
        self.assertEqual(self.io.clicks.count("开启"), 2)

    def testMapChangeAfterClick(self):
        self.io.position = lambda: ("苏州", (10, 11)) if self.io.fighting else self.io.here
        self.assertPaused(["F10"])

    def testDeathAfterClick(self):
        self.io.revive = lambda: self.io.fighting
        self.assertPaused(["F10"])

    def testContradictoryBattleAndMount(self):
        self.io.mountState = lambda: self.io.fighting
        self.assertPaused([])

    def testBlockedOrConflictingStatusStopsBeforeClick(self):
        self.io.mounted = False
        for state in ("受限", "冲突"):
            self.io.battleState = lambda: state
            self.assertPaused([])
            self.assertEqual(self.io.clicks, [])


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
        self.assertEqual(self.io.keys, ["F10", "ESC"])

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
        self.assertEqual(self.io.keys, ["F10", "ESC"])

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
        self.assertEqual(self.io.keys, ["F10", "ESC"])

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
        self.assertEqual(self.io.keys, ["F10", "ESC"])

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
        self.assertEqual(self.io.keys, ["ESC"])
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
        self.assertEqual(self.io.keys, [self.key, self.key, "ESC"])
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
        self.assertEqual(self.io.keys, [self.key, "ESC"])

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
