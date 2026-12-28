"""用可控时钟、内存图像和模拟窗口验证行程，绝不调用系统输入。"""
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from game_io import FocusLost, FrameExpired, Stopped
from return_task import RestartRoute, ReturnTask, RouteFailure
from return_vision import Box, Observe, ReturnVision, Uncertain
from mount_samples import learnedRole


class TravelVisionTest(unittest.TestCase):
    def testStatusMessages(self):
        view = ReturnVision(np.zeros((720, 1280, 3), np.uint8))
        for text in ("正在传送", "眩晕", "战斗中", "定身", "取消"):
            view.words = Mock(return_value=[(text, Box(5, 5, 15, 15))])
            self.assertTrue(view.travelBlocked())
            self.assertIn(text, view.blockReason)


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


class BattleTest(unittest.TestCase):
    def setUp(self):
        self.io = TravelIO()
        self.role = learnedRole()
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

    def testBarHiddenAfterConfirmedDismount(self):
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


class ObservationTest(unittest.TestCase):
    """跑完整工作循环，所有输入、截图和等待均为模拟。"""

    def setUp(self):
        self.io = io = TravelIO()
        self.role = dict(learnedRole(), interval=7)
        self.task = ReturnTask(self.role, io)
        io.here = self.task.scene, self.task.target
        io.shot = Mock(bounds="原窗口")
        io.check = Mock()
        self.frames = 0
        self.states = []
        self.onFrame = lambda n: None
        original = io.see

        def see(front=False, passive=False):
            if passive:
                self.assertFalse(front)
                self.frames += 1
                self.assertLess(self.frames, 12, "未能恢复")
                self.onFrame(self.frames)
            return original(front)

        def progress(**state):
            self.states.append(state)
            if state["phase"] == "monitoring":
                raise Stopped()

        io.progress = progress
        io.see = see
        clock = patch("return_task.time.monotonic", side_effect=lambda: io.now)
        clock.start()
        self.addCleanup(clock.stop)

    def runToMonitor(self, frames):
        with self.assertRaises(Stopped):
            self.task.run()
        self.assertEqual(self.frames, frames)
        self.assertEqual(self.states[-1]["phase"], "monitoring")
        self.assertEqual(sum("暂停输入，持续观察" in line for line in self.io.logs), 1)

    def testUnclearMountWaitsForConsistentFreshFrames(self):
        io = self.io
        io.mounted = None
        def update(n):
            self.assertEqual(io.keys + io.clicks, [])
            io.mounted = n == 1
            if n == 3:
                io.shot.bounds = "移动后"
        self.onFrame = update
        io.check.side_effect = [0, 0, 0, FrameExpired("帧过期"), 0, 0]
        self.runToMonitor(6)
        self.assertEqual(io.keys, ["ESC"])
        self.assertTrue(any(s["phase"] == "observing" and "下马" in s["step"] for s in self.states))
        self.assertTrue(any(s.get("lastCheck") and s["step"] == "帧过期" for s in self.states))

    def testDelayedDismountDoesNotRepeatKey(self):
        io = self.io
        io.mountState = lambda: True if not io.keys else (None if self.frames < 2 else False)
        self.runToMonitor(3)
        self.assertEqual(io.keys, ["F10", "ESC"])

    def testPanelRemainsOpenUntilUserClosesIt(self):
        self.io.panelOpen = True
        self.io.escapeClosesPanel = False
        def update(n):
            self.assertEqual(self.io.keys, ["F10", "ESC"])
            self.io.panelOpen = n < 3
        self.onFrame = update
        self.runToMonitor(4)

    def testMissingIconDoesNotRepeatSummon(self):
        self.role["actions"]["summon"]["enabled"] = True
        self.io.skillIcon = lambda: None if self.frames < 3 else Box(10, 10, 20, 20)
        self.runToMonitor(4)
        self.assertEqual(self.io.keys, ["F10", "F5", "ESC"])
        self.assertEqual(self.io.clicks, ["技能", "战斗", "开启"])

    def testLateBattleConfirmationWhileChasing(self):
        io = self.io
        io.battleState = lambda: ("已开启" if self.frames >= 2 else "未确认") if io.fighting else "已关闭"
        self.onFrame = lambda n: setattr(io, "here", ("雪原", (11, n)))
        self.runToMonitor(3)
        self.assertEqual(io.clicks, ["技能", "战斗", "开启"])
        self.assertTrue(self.task.completed)

    def testTwoFailedBattleClicksWaitForManualStart(self):
        io = self.io
        io.battleState = lambda: "已关闭" if self.frames < 5 else "已开启"
        self.runToMonitor(6)
        self.assertEqual(io.clicks.count("开启"), 2)

    def testConfirmedOffAfterAmbiguousResultUsesOnlyRemainingRetry(self):
        io = self.io
        def state():
            if io.clicks.count("开启") == 2:
                return "已开启"
            return "未确认" if io.fighting and not self.frames else "已关闭"
        io.battleState = state
        self.runToMonitor(2)
        self.assertEqual(io.clicks.count("开启"), 2)

    def testDeathCanInterruptObservationWithoutFocusStealing(self):
        self.role["revive"] = True
        self.io.dead = True
        self.task.arriving = True
        self.task.pending = "button"
        self.task.observe(FocusLost("失去焦点", lambda v: self.frames >= 3))
        self.assertEqual(self.frames, 4)
        self.assertEqual(self.io.keys + self.io.clicks, [])
        self.assertIsNone(self.task.pending)

    def testManualReviveWaitsWithoutInput(self):
        self.io.dead = True
        self.onFrame = lambda n: setattr(self.io, "dead", n < 3)
        self.runToMonitor(4)
        self.assertIn("waitingRevive", [state["phase"] for state in self.states])

    def testDeathDuringObservationReplacesOldWaitReason(self):
        self.io.mounted = None
        def update(n):
            self.io.dead = n < 3
            self.io.mounted = False
            self.assertEqual(self.io.keys + self.io.clicks, [])
        self.onFrame = update
        self.runToMonitor(4)
        self.assertTrue(any(s["phase"] == "waitingRevive" and "手动起身" in s["step"] for s in self.states))

    def testAmbiguousSkillWaitsForUniqueResult(self):
        def icon():
            if self.frames < 3:
                raise Observe("多个技能图标", lambda v: v.skillIcon())
            return Box(10, 10, 20, 20)
        self.io.skillIcon = icon
        self.runToMonitor(4)
        self.assertEqual(self.io.clicks, ["技能", "战斗", "开启"])

    def testLateSkillPanelDoesNotToggleIconAgain(self):
        io = self.io
        click = io.click
        def delayed(point):
            click(point)
            if point == (20, 20):
                io.skillVisible, io.battleTab = False, None
        def update(n):
            if n == 2:
                io.skillVisible, io.battleTab = True, Box(30, 30, 20, 20)
        io.click = delayed
        self.onFrame = update
        self.runToMonitor(3)
        self.assertEqual(io.clicks, ["技能", "战斗", "开启"])

    def testFatalFailureEscapesObservation(self):
        self.io.mounted = None
        self.io.check.side_effect = Uncertain("绑定窗口已关闭")
        with self.assertRaisesRegex(Uncertain, "绑定窗口已关闭"):
            self.task.run()
        self.assertEqual(self.frames, 1)
        self.assertEqual(self.io.keys + self.io.clicks, [])


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.io = TravelIO()
        self.role = dict(learnedRole(), interval=7)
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
        self.role = learnedRole()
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
