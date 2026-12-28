"""离线测试。严禁在此处对真实游戏窗口执行输入。"""
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import cv2
import win32api

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from game_io import FrameExpired, GameIO, Stopped
from desktop_api import DesktopApi
from return_task import ReturnTask, RouteFailure
from return_vision import Box, Observe, ReturnVision, Uncertain, kDialog, Panel, parseCoords
from role_config import RoleStore, newRole, validateRole
from mount_samples import learnedRole
from task_manager import TaskManager
from vision_preview import previewShot
from window_capture import Geometry, Shot, WindowCapture, WindowChanged, listWindows


class ExportLogTest(unittest.TestCase):
    def testExportsSelectedTaskAndHonorsCancel(self):
        api = DesktopApi.__new__(DesktopApi)
        api._tasks = Mock()
        api._tasks.snapshot.return_value = {
            "selected": {"kind": "return", "status": "paused", "logs": [
                {"time": "10:01:02", "text": "后台消息已投递"},
                {"time": "10:01:03", "text": "未识别到预期画面"},
            ]},
            "other": {"logs": [{"time": "11:00:00", "text": "另一个角色"}]},
        }
        api._window = Mock()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "report.txt"
            api._window.create_file_dialog.side_effect = [None, (str(path),)]
            self.assertEqual(api.exportLogs("selected"), "")
            self.assertFalse(path.exists())
            self.assertEqual(api.exportLogs("selected"), path.name)
            body = path.read_text(encoding="utf-8-sig")
            self.assertIn("10:01:02  后台消息已投递\n10:01:03  未识别到预期画面", body)
            self.assertNotIn("另一个角色", body)
        with self.assertRaisesRegex(ValueError, "没有"):
            api.exportLogs("missing")


class WindowTest(unittest.TestCase):
    def testOnlyUsableWindowsAreListed(self):
        with patch("window_capture.win32gui") as gui, patch("window_capture.win32process") as process, \
                patch("window_capture.os.getpid", return_value=7):
            gui.EnumWindows.side_effect = lambda visit, arg: [visit(i, arg) for i in range(1, 7)]
            gui.IsWindowVisible.side_effect = lambda hwnd: hwnd != 1
            process.GetWindowThreadProcessId.side_effect = lambda hwnd: (0, 7 if hwnd == 2 else 8)
            gui.GetClientRect.side_effect = lambda hwnd: (0, 0, 100 if hwnd == 3 else 800, 600)
            gui.GetWindowText.side_effect = lambda hwnd: {3: "小窗口", 4: "", 5: "普通窗口", 6: "天龙八部"}[hwnd]
            self.assertEqual([item["hwnd"] for item in listWindows()], [6, 5])

    def testLateFrameCannotSatisfyNextRequest(self):
        camera = WindowCapture(7, 9)
        camera.bounds = Mock(return_value=Geometry(0, 0, 1280, 720, 96))
        callbacks = {}
        with patch("windows_capture.WindowsCapture") as capture, patch("window_capture.win32gui") as gui:
            capture.return_value.event.side_effect = lambda fn: callbacks.update({fn.__name__: fn})
            gui.GetForegroundWindow.return_value = 0
            # 模拟第一次复制画面尚未结束，第二次申请已到达。
            camera._start()
            first, second = Future(), Future()
            camera.request = first
            frame = Mock(timespan=1)
            pixels = np.zeros((720, 1280, 3), np.uint8)
            def copyPixels():
                clock.return_value = 13.0
                camera.request = second
                return pixels
            frame.frame_buffer = Mock()
            frame.frame_buffer.__getitem__ = Mock(return_value=Mock(copy=copyPixels))
            with patch("window_capture.time.monotonic", return_value=12.0) as clock:
                callbacks["on_frame_arrived"](frame, None)
            image, stamp = first.result(timeout=1)
            self.assertIs(image, pixels)
            self.assertEqual(stamp, 12.0)
            self.assertFalse(second.done())
            callbacks["on_closed"]()
            self.assertIsNone(second.result(timeout=1))
            self.assertIsNone(camera.take())
            camera.close()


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

    def testHorizontalHeaderAndEntry(self):
        view = ReturnVision(self.image)
        label = Box(1142, 5, 39, 15)
        items = [("苏州", label), ("240", Box(1213, 6, 21, 12)), ("259", Box(1243, 7, 21, 11))]
        button = Box(1157, 173, 60, 20)
        view.words = lambda box, zoom=None: items if box.y == 0 else (
            [("自动寻路", button)] if box.y < 160 else [])
        self.assertEqual(view.position(), ("苏州", (240, 259)))
        self.assertIsNone(view.entry())
        self.image[174:182, 1158:1200] = (60, 180, 230)
        self.assertEqual(view.entry(), button)

    def testRetryOverlongCoordinate(self):
        view = ReturnVision(self.image)
        title = ("洛阳", Box(1022, 38, 74, 27))
        left, right = Box(1030, 75, 36, 18), Box(1088, 74, 38, 20)
        for x, y, readings, expected in (
            ("2010", "205", ["200", "200", "205"], (200, 205)),
            ("200", "2015", ["200", "205", "205"], (200, 205)),
            ("2010", "205", ["200", "201"], None),
            ("2010", "205", ["200", "200", "206"], None),
            ("2010", "205", ["2010"], None),
            ("2010", "2015", [], None),
        ):
            with self.subTest(readings=readings):
                view.words = Mock(return_value=[title, (x, left), (y, right)])
                view.single = Mock(side_effect=readings)
                self.assertEqual(view.header(Box(870, 0, 410, 148))[2], expected)

    def testRecoverSingleDetectedCoordinate(self):
        area = Box(870, 0, 410, 148)
        title = ("汗血岭", Box(1004, 38, 115, 27))
        left, right = Box(1039, 74, 28, 20), Box(1087, 74, 28, 20)
        self.image[76:92, 1042:1064] = self.image[76:92, 1090:1112] = (90, 210, 240)
        view = ReturnVision(self.image)
        for detected, readings, expected in (
            (("53", right), ["82", "53", "82"], (82, 53)),
            (("46", left), ["46", "58", "58"], (46, 58)),
            (("53", right), ["82", "53", "32"], None),
            (("53", right), ["82", "58"], None),
            (("53", left), ["82", "53"], None),
            (("53", right), ["8?"], None),
        ):
            with self.subTest(detected=detected, readings=readings):
                view.words = Mock(return_value=[title, detected])
                view.single = Mock(side_effect=readings)
                result = view.header(area)
                self.assertEqual(result[2], expected)
                self.assertEqual(result[3], Box(1039, 74, 76, 20) if expected else None)

        # 第三组金色数字、只剩一栏或只有寻路面板读数时，不得补出坐标。
        view.words = Mock(return_value=[title, ("53", right)])
        view.single = Mock(side_effect=AssertionError("分栏不唯一"))
        self.image[76:92, 990:1012] = (90, 210, 240)
        self.assertIsNone(view.header(area)[2])
        self.image[76:92, :1087] = 0
        self.assertIsNone(view.header(area)[2])
        self.image[600:616, 1042:1064] = self.image[600:616, 1090:1112] = (90, 210, 240)
        view.words = Mock(return_value=[title, ("53", Box(1087, 598, 28, 20))])
        self.assertIsNone(view.header(area)[2])

    def testSnowHeaderButtonsAndJoinedDigits(self):
        view = ReturnVision(self.image)
        area = Box(870, 0, 410, 148)
        title = Box(983, 36, 222, 31)
        digits = Box(1028, 72, 100, 24)
        view.words = Mock(return_value=[("银皓雪原音", title), ("223244", digits)])
        self.image[76:92, 1030:1064] = self.image[76:92, 1090:1124] = (90, 210, 240)
        view.single = Mock(side_effect=["银雪原", "223", "244"])
        self.assertEqual(view.header(area)[:3], ("银雪原", Box(983, 36, 158, 31), (223, 244)))
        view.single = Mock(side_effect=["其他地图", "223", "245"])
        self.assertEqual(view.header(area)[:3], ("银皓雪原音", title, None))
        view.words.return_value = [("辽西", title), ("13:3", Box(1088, 74, 38, 20))]
        self.assertIsNone(view.header(area)[2])
        self.image[:] = 0
        self.assertIsNone(view.splitDigits("223244", digits))

    def testSystemOptionsRequiresCenteredMenuAndButtons(self):
        self.image[:] = 150
        view = ReturnVision(self.image)
        title = ("系统选项", Box(600, 215, 80, 14))
        upper = ("显示设置", Box(610, 271, 60, 14))
        lower = ("返回游戏", Box(610, 450, 60, 14))
        view.words = Mock(return_value=[title, upper, lower])
        self.assertIsNone(view.systemOptions())
        view.words.assert_not_called()
        self.image[235:472, 555:725] = 20
        self.assertEqual(view.systemOptions(), Box(555, 208, 170, 264))
        for words in ([title], [upper, lower], [title, upper, ("退出游戏", Box(510, 450, 60, 14))],
                      [title, upper, lower, ("确定", Box(610, 350, 30, 14))]):
            view.words.return_value = words
            with self.assertRaisesRegex(Uncertain, "系统选项"):
                view.systemOptions()
        view.words.return_value = [("自动战斗设置", title[1]), ("开启自动战斗", lower[1])]
        self.assertIsNone(view.systemOptions())

    def testKeyAccessDenied(self):
        io = GameIO(5, 2, threading.Event(), Mock(), threading.RLock())
        io.check = Mock()
        io.keyboard.tapKey = Mock(side_effect=win32api.error(5, "PostMessage", "拒绝访问"))
        with self.assertRaisesRegex(Uncertain, "F10.*运行权限"):
            io.key("F10")

    def testFreshButtonCheckDoesNotExtendFrameTimeout(self):
        io = GameIO(5, 2, threading.Event(), Mock(), threading.RLock())
        bounds = Geometry(0, 0, 1280, 720, 96)
        old = io.shot = Shot(self.image, bounds, "模拟", time.monotonic())
        fresh = Shot(self.image.copy(), bounds, "模拟", time.monotonic())
        io.camera.bounds = Mock(return_value=bounds)
        io.camera.take = Mock(return_value=fresh)
        box = Box(150, 100, 70, 21)
        fresh.image[0, 0] = 255
        self.assertTrue(io.unchanged(box))
        fresh.image[101, 151] = 255
        self.assertFalse(io.unchanged(box))
        self.assertIs(io.shot, old)
        old.stamp -= 40
        with self.assertRaises(FrameExpired):
            io.unchanged(box)

    def testOverlayAfterCursorMoveBlocksClick(self):
        io = GameIO(5, 2, threading.Event(), Mock(), threading.RLock())
        io.foreground = True
        bounds = Geometry(0, 0, 1280, 720, 96)
        io.shot = Shot(self.image, bounds, "模拟", time.monotonic())
        io.camera.bounds = Mock(return_value=bounds)
        with patch("game_io.win32gui") as gui, patch("game_io.win32api") as api, \
                patch("game_io.sendMouseButton") as send:
            gui.GetForegroundWindow.return_value = 5
            gui.GetAncestor.side_effect = [5, 6]
            api.GetCursorPos.return_value = (42, 53)
            with self.assertRaisesRegex(Uncertain, "遮挡"):
                io.click((42, 53))
            send.assert_not_called()

    def testBackgroundClickIsRejectedWithoutAnyInput(self):
        io = GameIO(5, 2, threading.Event(), Mock(), threading.RLock())
        bounds = Geometry(10, 20, 1280, 720, 96)
        io.shot = Shot(self.image, bounds, "模拟", time.monotonic())
        io.camera.bounds = Mock(return_value=bounds)
        io.wait = Mock()
        with patch("game_io.win32api.PostMessage") as post, patch("game_io.sendMouseButton") as send:
            with self.assertRaisesRegex(Uncertain, "仅支持前台"):
                io.click((42, 53))
        post.assert_not_called()
        send.assert_not_called()

    def testForegroundClickUsesClientOriginAndReleases(self):
        io = GameIO(5, 2, threading.Event(), Mock(), threading.RLock())
        io.foreground = True
        bounds = Geometry(10, 20, 1280, 720, 144)
        io.shot = Shot(self.image, bounds, "模拟", time.monotonic())
        io.camera.bounds = Mock(return_value=bounds)
        io.wait = Mock()
        with patch("game_io.win32gui") as gui, patch("game_io.win32api") as api, \
                patch("game_io.sendMouseButton") as send:
            gui.GetForegroundWindow.return_value = 5
            gui.GetAncestor.return_value = 5
            api.GetCursorPos.return_value = (52, 73)
            io.click((42, 53))
        api.SetCursorPos.assert_called_once_with((52, 73))
        self.assertEqual([entry.args[0] for entry in send.call_args_list], [2, 4])
        self.assertIn("DPI 144", io.report.call_args.args[0])

    def testSendInputZeroIsReportedAsRejected(self):
        from game_io import sendMouseButton
        with patch("game_io.ctypes.WinDLL") as library:
            library.return_value.SendInput.return_value = 0
            with self.assertRaisesRegex(Uncertain, "未接受前台鼠标按下"):
                sendMouseButton(2)

    def testCursorMoveFailureNeverPressesMouseButton(self):
        io = GameIO(5, 2, threading.Event(), Mock(), threading.RLock())
        io.foreground = True
        bounds = Geometry(10, 20, 1280, 720, 96)
        io.shot = Shot(self.image, bounds, "模拟", time.monotonic())
        io.camera.bounds = Mock(return_value=bounds)
        with patch("game_io.win32gui") as gui, patch("game_io.sendMouseButton") as send, \
                patch("game_io.win32api.SetCursorPos", side_effect=win32api.error(0, "SetCursorPos", "")):
            gui.GetForegroundWindow.return_value = 5
            gui.GetAncestor.return_value = 5
            with self.assertRaisesRegex(Uncertain, "SetCursorPos.*未发送点击"):
                io.click((42, 53))
        send.assert_not_called()

    def testNativeCaptureExceptionDoesNotBypassFallback(self):
        camera = WindowCapture(5, 2)
        camera.bounds = Mock(return_value=Geometry(0, 0, 1280, 720, 96))
        camera._start = Mock(side_effect=Exception("GraphicsCaptureItem"))
        with patch("window_capture.win32gui.GetForegroundWindow", return_value=6):
            self.assertIsNone(camera.take())
        self.assertIn("GraphicsCaptureItem", camera.reason)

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
        view.words.return_value[0] = ("你确定要前往银雪原吗？", Box(600, 300, 110, 25))
        self.assertIsNotNone(view.confirm("雪原"))
        self.assertIsNone(view.confirm("苗人洞"))
        view.words.return_value[0] = ("是否离开雪原？", Box(600, 300, 110, 25))
        self.assertIsNone(view.confirm("雪原"))
        self.assertNotIn("确定", view.hits)

    def testMapLabelIsNotADestinationPrompt(self):
        view = ReturnVision(self.image)
        view.words = Mock(return_value=[("雪原", Box(600, 300, 50, 25)),
                                        ("确认删除角色", Box(580, 330, 130, 20)),
                                        ("确定", Box(610, 360, 40, 20))])
        self.assertIsNone(view.confirm("雪原"))

    def testSpacedTravelWarning(self):
        view = ReturnVision(self.image)
        view.words = Mock(return_value=[("正 在 传 送", Box(600, 300, 110, 25))])
        self.assertTrue(view.travelBlocked())

    def testOcrPosition(self):
        for title in ("银皑雪原", "银雪原", "苗人洞"):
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

    def testFrameTimeoutIsPerRoleAndCheckedBeforeInput(self):
        bounds = Geometry(0, 0, 1280, 720, 96)
        for limit, age in ((30, 9), (30, 30), (30, 31), (5, 6), (60, 45)):
            with self.subTest(limit=limit, age=age):
                io = GameIO(1, 2, threading.Event(), Mock(), threading.RLock())
                ReturnTask(dict(learnedRole(), frameTimeout=limit), io)
                io.camera = Mock()
                io.camera.bounds.return_value = bounds
                io.keyboard = Mock()
                io.shot = Shot(self.image, bounds, "模拟", 100)
                with patch("game_io.time.monotonic", return_value=100+age):
                    if age > limit:
                        with self.assertRaisesRegex(FrameExpired, f"时限 {limit} 秒"):
                            io.key("M")
                        io.keyboard.tapKey.assert_not_called()
                        io.foreground = True
                        with patch("game_io.win32gui.GetForegroundWindow", return_value=1), \
                                self.assertRaises(FrameExpired):
                            io.click((40, 60))
                    else:
                        self.assertEqual(io.key("M"), age)
                        io.keyboard.tapKey.assert_called_once()

    def testMapContext(self):
        words = [([[20, 5], [80, 25]], "雪原", 0.99)]
        self.assertIsNone(ReturnVision(self.image, lambda _: words).worldTarget("雪原"))
        words.append(([[50, 2], [90, 22]], "世界地图", 0.99))
        view = ReturnVision(self.image, lambda _: words)
        self.assertIsNone(view.worldTarget("雪原"))
        self.assertTrue(view.worldVisible)
        self.assertIsNotNone(view.worldTarget("雪原", requireIcon=False))

    def testLargeMapSharesOneScanWithDialogs(self):
        image = np.zeros((1828, 2560, 3), np.uint8)
        def item(text, x, y):
            return ([[x, y], [x+110, y+35]], text, 0.99)

        cities = [item("洛阳", 1050, 760), item("大理", 720, 1310)]
        snow = item("银雪原", 1150, 16)
        nearby = [item("辽西", 1170, 155), item("雪狼湖", 1360, 95)]
        ocr = Mock(return_value=cities + [snow] + nearby)
        view = ReturnVision(image, ocr)
        self.assertIsNone(view.revive())
        self.assertIsNone(view.confirm("雪原"))
        self.assertEqual(view.worldTarget("雪原", requireIcon=False).point(), (1308, 107))
        self.assertIsNone(view.worldTarget("雪原"))
        ocr.assert_called_once()
        ocr.return_value = cities + [snow] + nearby[:1]
        self.assertIsNone(ReturnVision(image, ocr).worldTarget("雪原"))
        ocr.return_value = cities + [snow] + nearby + [item("雪原", 1050, 620)]
        with self.assertRaisesRegex(Uncertain, "多个"):
            ReturnVision(image, ocr).worldTarget("雪原")

    def testSnowNeedsContextForOneWrongCharacter(self):
        def item(text, x, y, score=0.99):
            return ([[x-50, y-15], [x+49, y+14]], text, score)

        anchors = [item("大理", 800, 850), item("洛阳", 900, 710),
                   item("雪狼湖", 1090, 170), item("黄龙府", 1100, 250),
                   item("先王坟", 980, 190)]
        image = np.zeros((1200, 1920, 3), np.uint8)
        image[173:211, 927:1037] = 200
        for text in ("银蛇雪原", "银皑雪园", "根皑雪原", "银皑雷原"):
            for score in (0.735, 0.98):
                words = anchors + [item(text, 900, 100, score)]
                view = ReturnVision(image, lambda _: words)
                self.assertEqual(view.worldTarget("雪原").point(), (982, 192))
                self.assertEqual(view.worldTarget("雪原").point(), (982, 192))
                self.assertIsNone(view.confirm("雪原"))
        for words in (anchors[:-1] + [item("银蛇雪原", 900, 100)],
                      anchors + [item("银蛇雪原", 900, 100, 0.60)],
                      anchors + [item("银蛇雪原", 450, 100)],
                      anchors + [item("根蛇雪原", 900, 100)]):
            self.assertIsNone(ReturnVision(image, lambda _: words).worldTarget("雪原"))
        words = anchors + [item("银蛇雪原", 900, 100), item("雪原", 400, 380)]
        with self.assertRaisesRegex(Uncertain, "多个"):
            ReturnVision(image, lambda _: words).worldTarget("雪原")

    def testSceneMapAndTravelWarning(self):
        image = np.zeros((1080, 1920, 3), np.uint8)
        title = ("银雪原", Box(810, 65, 100, 20))
        footer = ("左键点击地图即可自动跨场景寻路", Box(690, 970, 340, 20))
        zoom = ("点击按钮缩放地图", Box(1340, 100, 170, 20))
        prompt = ("你确认要开启跨场景自动寻路吗？", Box(780, 555, 320, 20))
        ok = ("确定", Box(1000, 630, 44, 20))
        cancel = ("取消", Box(1060, 630, 44, 20))
        view = ReturnVision(image)
        view.words = Mock(return_value=[title, footer, zoom])
        self.assertIsNone(view.sceneTarget("雪原"))
        image[500:550, 825:900] = (200, 140, 50)
        self.assertEqual(view.sceneTarget("雪原").point(), (860, 527))
        self.assertIsNone(view.sceneTarget("苗人洞"))
        words = [title, footer, zoom, prompt, ok, cancel]
        view.words.return_value = words
        self.assertEqual(view.confirm("雪原"), ok[1])
        self.assertIsNone(view.confirm("苗人洞"))
        for missing in words:
            view.words.return_value = [word for word in words if word != missing]
            self.assertIsNone(view.confirm("雪原"))
        view.words.return_value = words + [ok]
        with self.assertRaisesRegex(Uncertain, "多个"):
            view.confirm("雪原")

    def testRidgeWorldNeedsIconAboveLabelAtLeftEdge(self):
        image = np.full((720, 1280, 3), 180, np.uint8)
        words = [("楼兰", Box(122, 300, 41, 25)), ("洛阳", Box(600, 410, 44, 22))]
        view = ReturnVision(image)
        view.words = lambda area: [item for item in words if item[1].x >= area.x]
        cv2.circle(image, (65, 296), 6, (40,)*3, 2)
        words.append(("汗血岭大宛", Box(7, 300, 75, 28)))
        self.assertIsNone(view.worldTarget("汗血岭"))
        cv2.fillPoly(image, [np.array([[31, 302], [36, 293], [42, 293], [47, 302]])], (60,)*3)
        self.assertEqual(view.worldTarget("汗血岭").point(), (40, 298))
        words[-1] = ("汗血岭", Box(9, 305, 42, 16))
        self.assertEqual(view.worldTarget("汗血岭").point(), (40, 298))
        words.append(("汗血岭", Box(240, 120, 44, 18)))
        with self.assertRaisesRegex(Uncertain, "多个"):
            view.worldTarget("汗血岭")

    def testRidgeSceneGrassAndConfirmation(self):
        image = np.zeros((1826, 2558, 3), np.uint8)
        view = ReturnVision(image)
        words = [("汗血岭", Box(1073, 108, 125, 33)),
                 ("点击按钮缩放地图", Box(1967, 157, 209, 32)),
                 ("左键点击地图即可自动跨场景寻路", Box(812, 1657, 650, 28))]
        view.words = Mock(return_value=words)
        image[900:950, 920:965] = (110, 72, 50)
        self.assertIsNone(view.sceneTarget("汗血岭"))
        image[900:950, 920:965] = (14, 74, 51)
        self.assertEqual(view.sceneTarget("汗血岭").point(), (942, 925))
        self.assertIsNone(view.sceneTarget("苗人洞"))
        button = Box(1379, 1078, 61, 27)
        words.extend([("你确认要开启跨场景自动寻路吗？", Box(1093, 960, 383, 29)),
                      ("确定", button), ("取消", Box(1454, 1077, 62, 31))])
        self.assertIsNone(view.sceneTarget("汗血岭"))
        self.assertEqual(view.confirm("汗血岭"), button)
        self.assertIsNone(view.confirm("雪原"))
        words.append(("前往苗人洞", Box(1190, 855, 130, 29)))
        self.assertIsNone(view.confirm("汗血岭"))
        words.pop()
        words.pop(0)
        self.assertIsNone(view.confirm("汗血岭"))

    def testRidgeSmallTitleAndJoinedButtonsNeedSeparateReadings(self):
        view = ReturnVision(self.image)
        button = Box(689, 428, 29, 16)
        buttons = [("确定", button), ("取消", Box(729, 428, 30, 16))]
        def words(area, zoom=None):
            if zoom == 3:
                return [("汗血岭", Box(538, 54, 60, 16))] if area.y == 0 else buttons
            return [("点击按钮缩放地图", Box(981, 77, 110, 20)),
                    ("左键点击地图即可自动跨场景寻路", Box(404, 650, 328, 18)),
                    ("你确认要开启跨场景自动寻路吗？", Box(547, 370, 192, 14)),
                    ("确定取消", Box(686, 424, 76, 21))]
        view.words = words
        self.assertTrue(view.travelBlocked())
        self.assertEqual(view.confirm("汗血岭"), button)
        buttons.pop()
        self.assertIsNone(view.confirm("汗血岭"))

    def testMiaoWorldClicksCaveNotLabelOrAdjacentRing(self):
        for scale in (0.75, 1, 1.25):
            def b(x, y, w, h):
                return Box(*(round(n*scale) for n in (x, y, w, h)))
            image = np.full((round(700*scale), round(900*scale), 3), 170, np.uint8)
            words = [("世界地图", b(400, 80, 120, 25)), ("苗人洞", b(420, 440, 90, 36))]
            cv2.circle(image, (round(491*scale), round(505*scale)), round(12*scale), (50,)*3, 2)
            view = ReturnVision(image)
            view.words = Mock(return_value=words)
            self.assertIsNone(view.worldTarget("苗人洞"))
            self.assertTrue(view.worldVisible)
            points = np.rint(np.array([[441, 495], [449, 478], [468, 476], [476, 495]])*scale).astype(np.int32)
            cv2.fillPoly(image, [points], (70,)*3)
            icon = view.worldTarget("苗人洞")
            self.assertIsNotNone(icon)
            self.assertGreater(icon.point()[1], words[1][1].y+words[1][1].h)
            self.assertLess(icon.point()[0], round(480*scale))

    def testMiaoSceneLayoutGroundAndWarning(self):
        image = np.zeros((1080, 1920, 3), np.uint8)
        title = ("苗人洞", Box(810, 65, 100, 20))
        footer = ("左键点击地图即可自动跨场景寻路", Box(690, 970, 340, 20))
        zoom = ("点击按钮缩放地图", Box(1340, 100, 140, 20))
        view = ReturnVision(image)
        view.words = Mock(return_value=[title, footer, zoom])
        self.assertIsNotNone(view.sceneLayout("苗人洞"))
        self.assertIsNone(view.sceneTarget("苗人洞"))
        image[547:569, 948:972] = (31, 46, 78)
        self.assertEqual(view.sceneTarget("苗人洞").point(), (960, 557))
        self.assertIsNone(view.sceneTarget("雪原"))
        view.words.return_value += [
            ("你确认要开启跨场景自动寻路吗？", Box(780, 555, 320, 20)),
            ("确定", Box(1000, 630, 44, 20)), ("取消", Box(1060, 630, 44, 20))]
        self.assertIsNotNone(view.confirm("苗人洞"))

    def testLargeDialogKeepsClientCoordinatesAndBounds(self):
        words = [([[1100, 710], [1200, 735]], "角色死亡", 0.99),
                 ([[1110, 800], [1170, 826]], "出窍", 0.99),
                 ([[10, 10], [70, 36]], "出窍", 0.99)]
        view = ReturnVision(np.zeros((1828, 2560, 3), np.uint8), lambda _: words)
        self.assertEqual(view.revive(), Box(1212, 873, 61, 27))


class RoleTest(unittest.TestCase):
    def testRidgeDestinationPersists(self):
        with tempfile.TemporaryDirectory() as folder:
            store = RoleStore(folder)
            role = next(iter(store.roles.values()))
            self.assertEqual(role["scene"], "雪原")
            store.save(dict(role, scene="汗血岭", x=82, y=53))
            saved = RoleStore(folder).roles[role["id"]]
            self.assertEqual(saved, dict(role, scene="汗血岭", x=82, y=53))

    def testFrameTimeoutDefaultsAndPersistence(self):
        role = newRole()
        self.assertEqual(role.pop("frameTimeout"), 30)
        self.assertEqual(validateRole(role)["frameTimeout"], 30)
        for invalid in (0, 61, 3.5, True, None, "30"):
            with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, "识别时限"):
                validateRole(dict(role, frameTimeout=invalid))
        with tempfile.TemporaryDirectory() as folder:
            store = RoleStore(folder)
            store.save(dict(role, frameTimeout=1))
            other = store.save(dict(newRole("乙"), frameTimeout=60))
            saved = RoleStore(folder).roles
            self.assertEqual(saved[role["id"]]["frameTimeout"], 1)
            self.assertEqual(saved[other["id"]]["frameTimeout"], 60)

    def testIntervalReplacesOldRecoverySettings(self):
        role = newRole()
        self.assertNotIn("recoveryLimit", role)
        self.assertNotIn("recoveryDelay", role)
        for invalid in (0, 3601, "3", True, 2.5, None):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                validateRole(dict(role, interval=invalid))
        with tempfile.TemporaryDirectory() as folder:
            store = RoleStore(folder)
            for interval in (1, 3600):
                store.save(dict(role, interval=interval, recoveryLimit=0, recoveryDelay=15))
                saved = RoleStore(folder).roles[role["id"]]
                self.assertEqual(saved, dict(role, interval=interval))
                self.assertNotIn("recovery", store.path.read_text("utf-8"))

    def testInvalidRoleStructure(self):
        role = newRole()
        for invalid in (dict(id=None), dict(id=12), dict(actions=None), dict(actions={}),
                        dict(actions=dict(role["actions"], summon=None)),
                        dict(actions=dict(role["actions"], summon={"key": "F5"})),
                        dict(actions=dict(role["actions"], summon={"key": "F5", "enabled": 1})),
                        dict(actions=dict(role["actions"], dismount={"key": "F13"}))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validateRole({**role, **invalid})

    def testDefaultAndSavedKeys(self):
        role = newRole()
        self.assertEqual(role["actions"], {
            "dismount": {"key": "F10"}, "summon": {"enabled": False, "key": "F5"},
        })
        with tempfile.TemporaryDirectory() as folder:
            store = RoleStore(folder)
            role["actions"]["dismount"]["key"] = "F8"
            store.save(role)
            self.assertEqual(RoleStore(folder).roles[role["id"]]["actions"]["dismount"]["key"], "F8")

    def testStoreAndIsolation(self):
        with tempfile.TemporaryDirectory() as folder:
            store = RoleStore(folder)
            second = store.save(newRole("乙"))
            second["actions"]["summon"]["key"] = "F3"
            store.save(second)
            self.assertEqual(len(RoleStore(folder).roles), 2)
            self.assertNotIn("hwnd", store.path.read_text("utf-8"))
            self.assertEqual(next(iter(store.roles.values()))["actions"]["summon"]["key"], "F5")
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
        self.battleReason = "自动战斗已开启"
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

    def systemOptions(self):
        return None

    def mountState(self):
        return self.mounted

    def battleState(self):
        self.battleVisible = self.actions[-1:] != ["ESC"]
        self.battleButton = self.box if self.battleVisible else None
        if not self.battleVisible:
            return "未确认"
        return "已开启" if self.actions and self.actions[-1] == "点击开启" else "已关闭"

    def unchanged(self, box):
        return box == self.box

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

    def sceneTarget(self, scene):
        return self.locate("场景图")

    def sceneLayout(self, scene):
        return self.sceneTarget(scene)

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
        elif key == "F10":
            self.mounted = not self.mounted

    def click(self, point, double=False):
        if self.index == 8:
            if not self.foreground or double or point != self.box.point():
                raise AssertionError("开战应在前台单击已识别按钮")
            self.actions.append("点击开启")
            return
        if self.index == 1 and not double:
            raise AssertionError("孟婆应双击")
        if self.index == 7 and point != self.form.move.point():
            raise AssertionError("未点击实际移动按钮")
        self.index += 1

    def number(self, point, value):
        if point != (self.form.xField, self.form.yField)[len(self.coords) % 2].point():
            raise AssertionError("坐标输入框不正确")
        self.coords.append(value)


class HellReplay(Replay):
    """首轮双击未抵达，寻路面板已收起。再次定位后才出现大理选项。"""
    def __init__(self):
        super().__init__("雪原")
        self.now = 0
        self.npcClicks = 0
        self.panelClicks = 0
        self.misses = 1
        self.logs = []

    def wait(self, seconds=0):
        self.now += seconds

    def report(self, text):
        self.logs.append(text)

    def position(self):
        if self.index < 3:
            return "地府", (20, 30)
        return super().position()

    def click(self, point, double=False):
        if self.index == 0:
            self.panelClicks += 1
        if self.index == 1:
            if not double:
                raise AssertionError("未双击孟婆")
            self.npcClicks += 1
            if self.npcClicks <= self.misses:
                self.index = 0
                return
        super().click(point, double)


class MengpoTest(unittest.TestCase):
    def setUp(self):
        self.io = HellReplay()
        self.task = ReturnTask(learnedRole(), self.io)
        clock = patch("return_task.time.monotonic", side_effect=lambda: self.io.now)
        clock.start()
        self.addCleanup(clock.stop)

    def testStallReopensPanelAndFinishes(self):
        self.task.cycle()
        self.assertEqual((self.io.npcClicks, self.io.panelClicks), (2, 2))
        self.assertGreaterEqual(self.io.now, 12)
        self.assertTrue(self.task.completed)
        self.assertEqual(self.io.actions, ["F10", "M", "F10", "点击开启", "ESC"])

    def testReplanAfterLocalRetries(self):
        self.io.misses = 3
        self.task.cycle()
        self.assertEqual(self.io.npcClicks, 4)
        self.assertTrue(any("20 秒后重新定位" in line for line in self.io.logs))
        self.assertTrue(self.task.completed)

    def testWalkingLongerThanOldTimeout(self):
        def position():
            if self.io.now >= 25 and self.io.index == 0:
                self.io.index = 2
            return ("地府", (20, int(self.io.now))) if self.io.index < 3 else ("大理", None)
        self.io.position = position
        self.task.leaveHell()
        self.assertEqual(self.io.npcClicks, 1)
        self.assertTrue(self.io.foreground)

    def testDialogAlreadyVisible(self):
        self.io.index = 2
        self.task.leaveHell()
        self.assertEqual(self.io.index, 3)
        self.assertEqual((self.io.panelClicks, self.io.npcClicks), (0, 0))

    def testResumeDuringReopenCancelsDoubleClick(self):
        self.io.position = lambda: ("地府", (20+self.io.panelClicks, 30))
        self.assertFalse(self.task.seekMengpo((20, 30)))
        self.assertEqual((self.io.panelClicks, self.io.npcClicks), (1, 0))

    def testControlDefersNpcRetry(self):
        self.io.travelBlocked = lambda: self.io.now < 22
        self.task.leaveHell()
        self.assertGreaterEqual(self.io.now, 22)
        self.assertEqual(self.io.npcClicks, 2)

    def testMissingCoordinatesCannotTriggerDoubleClick(self):
        self.io.position = lambda: ("地府", None)
        with self.assertRaisesRegex(RouteFailure, "寻找孟婆超时"):
            self.task.watchTravel(mengpo=True)
        self.assertEqual(self.io.npcClicks, 0)

    def testAmbiguousTargetIsNeverRetried(self):
        self.io.npc = Mock(side_effect=Uncertain("检测到多个孟婆"))
        with self.assertRaisesRegex(Uncertain, "多个孟婆"):
            self.task.cycle()
        self.io.npc.assert_called_once()
        self.assertEqual(self.io.npcClicks, 0)

    def testMissingNpcRecoversWithoutTogglingPanel(self):
        self.io.index = 1
        self.io.misses = 0
        self.io.npc = lambda: self.io.box if self.io.now >= 15 else None
        self.task.cycle()
        self.assertEqual((self.io.panelClicks, self.io.npcClicks), (0, 1))
        self.assertTrue(self.task.completed)


class FlowTest(unittest.TestCase):
    def testResumeOpenWorldWithoutHeader(self):
        io = Replay("雪原", "洛阳")
        io.index = 4
        position = io.position
        io.position = lambda: (None, None) if io.index in (4, 5) else position()
        task = ReturnTask(learnedRole(), io)
        task.routeOnce(recovering=True)
        self.assertTrue(task.completed)
        self.assertEqual(io.actions, ["点击开启", "ESC"])

    def testExpiredMapFrameIsRecheckedBeforeSending(self):
        for opened, expired, count in ((False, False, 1), (True, False, 0), (False, True, 0)):
            with self.subTest(opened=opened, expired=expired):
                io = GameIO(5, 2, threading.Event(), Mock(), threading.RLock())
                io.camera = Mock()
                io.keyboard = Mock()
                bounds = Geometry(0, 0, 1280, 720, 96)
                io.camera.bounds.return_value = bounds
                def shot(age):
                    return Shot(np.zeros((720, 1280, 3), np.uint8), bounds, "模拟", time.monotonic()-age)
                io.camera.take.side_effect = [shot(31), shot(31 if expired else 0)]
                first, second = Mock(), Mock()
                first.systemOptions.return_value = second.systemOptions.return_value = None
                first.worldTarget.return_value = None
                second.worldTarget.return_value = opened
                task = ReturnTask(learnedRole(), io)
                task.until = Mock(return_value=True)
                with patch("game_io.ReturnVision", side_effect=[first, second]):
                    def openMap():
                        task.transition("打开世界地图", lambda v: True, lambda v: v.worldTarget("雪原"), key="M")
                    if expired:
                        with self.assertRaises(FrameExpired):
                            openMap()
                    else:
                        openMap()
                self.assertEqual(io.camera.take.call_count, 2)
                self.assertEqual(io.keyboard.tapKey.call_count, count)
                self.assertEqual(sum("已发送 M" in c.args[0] for c in io.report.call_args_list), count)

    def testMapMissingTargetDoesNotToggle(self):
        io = Replay("雪原", "洛阳")
        io.index = 3
        io.worldVisible = True
        with self.assertRaisesRegex(RouteFailure, "未定位到雪原"):
            ReturnTask(learnedRole(), io).worldRoute("洛阳")
        self.assertEqual(io.actions, [])

    def testUnconfirmedMapKeyIsNotSentTwice(self):
        io = Replay("雪原", "洛阳")
        io.index = 3
        io.worldTarget = Mock(return_value=None)
        task = ReturnTask(learnedRole(), io)
        task.until = Mock(return_value=None)
        with self.assertRaisesRegex(RouteFailure, "前台复核仍未识别到世界地图"):
            task.worldRoute("洛阳")
        self.assertEqual(io.actions, ["M"])

    def testStartFromOtherMaps(self):
        for origin in ("苏州", "洛阳", "大理", "光明殿", "大理寺", "地府入口", "苗人洞"):
            with self.subTest(origin=origin):
                role = learnedRole()
                io = Replay("雪原", origin)
                io.index = 3
                ReturnTask(role, io).cycle()
                self.assertEqual(io.actions, ["F10", "M", "F10", "点击开启", "ESC"])
                self.assertEqual(io.coords, [107, 109])
                self.assertEqual(io.index, 8)

    def testStartInTargetMapThenChangeMap(self):
        role = learnedRole()
        role["scene"] = "苗人洞"
        io = Replay("苗人洞", "苏州")
        io.index = 6
        task = ReturnTask(role, io)
        task.cycle()
        self.assertEqual(io.coords, [107, 109])
        self.assertEqual(io.actions, ["点击开启", "ESC"])
        io.index = 6  # 到点后在本图走动，不重复寻路
        task.cycle()
        self.assertEqual(io.index, 6)
        self.assertEqual(io.actions, ["点击开启", "ESC"])
        io.index = 3  # 离开目标地图，重新回点
        io.coords.clear()
        task.cycle()
        self.assertEqual(io.actions, ["点击开启", "ESC", "F10", "M", "F10", "点击开启", "ESC"])
        self.assertEqual(io.index, 8)

    def testStartAtDestination(self):
        role = learnedRole()
        role["actions"]["battle"] = {"key": "F3"}  # 旧配置不能触发按键
        io = Replay("雪原")
        io.index = 8
        task = ReturnTask(role, io)
        task.cycle()
        task.cycle()
        self.assertEqual(io.coords, [])
        self.assertEqual(io.actions, ["点击开启", "ESC"])

    def testSingleMisreadAfterArrival(self):
        io = Replay("雪原")
        io.index = 8
        task = ReturnTask(learnedRole(), io)
        task.cycle()
        io.position = Mock(side_effect=[("苏州", (10, 20)), ("雪原", (15, 28))])
        task.cycle()
        self.assertTrue(task.completed)
        self.assertEqual(io.actions, ["点击开启", "ESC"])

    def testUnknownOriginBlocksInput(self):
        io = Replay("雪原")
        io.position = lambda: (None, None)
        with self.assertRaisesRegex(RouteFailure, "地图名无法确认"):
            ReturnTask(learnedRole(), io).routeOnce(recovering=False)
        self.assertEqual((io.actions, io.index), ([], 0))

    def testNoToggleOrScrollWhenNpcIsMissing(self):
        io = Replay("雪原")
        io.index = 1
        io.npc = lambda: None
        with self.assertRaisesRegex(RouteFailure, "寻找孟婆"):
            ReturnTask(learnedRole(), io).routeOnce(recovering=False)
        self.assertEqual(io.index, 1)
        self.assertTrue(io.foreground)

    def testArrivalMustBeConsecutive(self):
        io = Replay("雪原")
        io.position = Mock(side_effect=[("雪原", pos) for pos in
                                        ((107, 109), None, (107, 109), (107, 109))])
        ReturnTask(learnedRole(), io).verifyArrival()
        self.assertEqual(io.position.call_count, 4)

    def testNoClickAfterForegroundFailure(self):
        io = Replay("雪原")
        io.see = Mock(side_effect=[io, Uncertain("无法切换前台")])
        task = ReturnTask(learnedRole(), io)
        with patch.object(task, "until", return_value=None):
            with self.assertRaisesRegex(Uncertain, "前台"):
                task.transition("寻路", lambda v: v.entry(), lambda v: None)
        self.assertEqual(io.index, 1)

    def testCompleteRoutes(self):
        for scene in ("雪原", "苗人洞"):
            role = learnedRole()
            role["scene"] = scene
            io = Replay(scene)
            task = ReturnTask(role, io)
            task.cycle()
            task.cycle()
            self.assertEqual(io.coords, [107, 109])
            self.assertEqual(io.actions, ["F10", "M", "F10", "点击开启", "ESC"])
            self.assertTrue(task.completed)

    def testMissingEvidence(self):
        io = Replay("雪原")
        role = learnedRole()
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
        task = ReturnTask(learnedRole(), io)
        with patch.object(task, "until", return_value=None):
            task.transition("寻路", lambda v: v.locate("寻路"), lambda v: v.locate("孟婆"))
        self.assertEqual(io.index, 1)
        self.assertTrue(io.foreground)

    def testWrongFieldsBlockMovement(self):
        io = Replay("雪原")
        io.index = 7
        io.verifyFields = lambda *_: False
        task = ReturnTask(learnedRole(), io)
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
            manager.start(learnedRole("甲"), 1, 12)
            manager.start(learnedRole("乙"), 2, 13)
            manager.shutdown()
        self.assertEqual(executed, [])
        self.assertFalse(manager.workers)

    def testPassiveCaptureNeverActivatesWindow(self):
        io = GameIO(1, 12, threading.Event(), Mock(), threading.RLock())
        io.camera = Mock(reason="暂无画面")
        io.camera.take.return_value = None
        io.activate = Mock()
        io.exclusive = Mock()
        with self.assertRaisesRegex(Observe, "暂无画面"):
            io.see(passive=True)
        io.activate.assert_not_called()
        io.exclusive.assert_not_called()
        io.camera.take.assert_called_once()

    def testObservationKeepsRoleButReleasesInputAndCanStop(self):
        waiting = threading.Event()
        class FakeIO(GameIO):
            def wait(self, seconds=0):
                if seconds == 600:
                    waiting.set()
                super().wait(seconds)

        class Blocked(ReturnTask):
            def routeOnce(self, recovering):
                with self.io.exclusive():
                    raise Observe("无法确认步行")

        manager = TaskManager(FakeIO, Blocked)
        role = dict(learnedRole(), interval=600)
        try:
            manager.start(role, 1, 12)
            self.assertTrue(waiting.wait(2))
            state = manager.snapshot()[role["id"]]
            self.assertEqual((state["status"], state["phase"]), ("running", "observing"))
            self.assertIn("无法确认步行", state["step"])
            self.assertTrue(manager.inputLock.acquire(timeout=1))
            manager.inputLock.release()
            with self.assertRaises(ValueError):
                manager.start(learnedRole("乙"), 1, 12)
            with self.assertRaises(ValueError):
                manager.checkStart("click", "click", None)
            manager.stop(role["id"])
        finally:
            manager.shutdown()
        state = manager.snapshot()[role["id"]]
        self.assertEqual((state["status"], state["phase"]), ("idle", None))

    def testCooldownReleasesInputAndCanStop(self):
        cooling = threading.Event()
        closed = threading.Event()

        class FakeIO(GameIO):
            def wait(self, seconds=0):
                if seconds == 600:
                    cooling.set()
                super().wait(seconds)

            def close(self):
                closed.set()

        class FailedRoute(ReturnTask):
            def routeOnce(self, recovering):
                with self.io.exclusive():
                    raise RouteFailure("寻路超时")

        manager = TaskManager(FakeIO, FailedRoute)
        role = dict(learnedRole(), interval=600)
        try:
            manager.start(role, 1, 12)
            self.assertTrue(cooling.wait(2))
            self.assertTrue(manager.inputLock.acquire(timeout=1))
            manager.inputLock.release()
            self.assertIn("600 秒后", manager.snapshot()[role["id"]]["step"])
            self.assertEqual(manager.snapshot()[role["id"]]["phase"], "retrying")
            with self.assertRaises(ValueError):
                manager.start(learnedRole("乙"), 1, 12)
            manager.stop(role["id"])
            self.assertTrue(closed.wait(2))
        finally:
            manager.shutdown()
        self.assertEqual(manager.snapshot()[role["id"]]["status"], "idle")

    def testFailureImageLifetime(self):
        class FailedTask(ReturnTask):
            def run(self):
                self.io.view = ReturnVision(np.zeros((700, 900, 3), np.uint8))
                self.io.view.search("坐标栏", Box(550, 240, 170, 100))
                self.io.shot = Mock(source="模拟")
                raise Uncertain("坐标未确认")

        manager = TaskManager(GameIO, FailedTask)
        a, b = learnedRole(), learnedRole()
        def waitForEnd(role):
            with manager.lock:
                worker = manager.workers.get(role["id"])
            if worker:
                worker[2].join(2)

        try:
            manager.start(a, 1, 12)
            waitForEnd(a)
            state = manager.snapshot()[a["id"]]
            self.assertEqual((state["status"], state["phase"]), ("paused", None))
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
        a, b = learnedRole("甲"), learnedRole("乙")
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
