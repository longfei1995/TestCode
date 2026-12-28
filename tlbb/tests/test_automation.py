"""只模拟输入和热键注册，消息仅发送至测试自己的线程。"""
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import win32api
import win32con
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from auto_key import parseSequence, runAutoKey, validateAutoKey
from desktop_api import DesktopApi
from keyboard_simulator import KeyboardSimulator, repeatInput
from mouse_clicker import ClickHotkeys, kDefaultClick, runClick, validateClick
from role_config import RoleStore, newRole
from task_manager import TaskManager
from mount_samples import learnedRole


class ConfigTest(unittest.TestCase):
    def testSequence(self):
        self.assertEqual(parseSequence(" f1， q q, 1\nSpace   LEFT\tNUMPAD0 "),
                         ["F1", "Q", "Q", "1", "SPACE", "LEFT", "NUMPAD0"])
        for text in ("F1 Ctrl+A", "1 SHIFT", "AB", "foo", "F13"):
            with self.assertRaises(ValueError):
                parseSequence(text)
        with patch("auto_key.geometry") as check, patch("keyboard_simulator.win32api.PostMessage") as post:
            for text in (" ,， ", "F1 wrong"):
                with self.assertRaises(ValueError):
                    runAutoKey(dict(sequence=text, intervalMs=100), 1, 2, threading.Event(), Mock())
            check.assert_not_called()
            post.assert_not_called()

    def testIntervalsAndHotkeys(self):
        for n in (10, 60000):
            self.assertEqual(validateClick(dict(kDefaultClick, intervalMs=n))["intervalMs"], n)
            self.assertEqual(validateAutoKey(dict(sequence="F1", intervalMs=n))["intervalMs"], n)
        for n in (None, True, 9, 60001, 20.5, "100"):
            with self.assertRaises(ValueError):
                validateClick(dict(kDefaultClick, intervalMs=n))
            with self.assertRaises(ValueError):
                validateAutoKey(dict(sequence="F1", intervalMs=n))
        for invalid in (dict(start="Ctrl+F12"), dict(button="middle"), dict(start="Ctrl+Ctrl+K"),
                        dict(start="A"), dict(start="F"), dict(stop="CTRL+Z", start="ctrl + z")):
            with self.assertRaises(ValueError):
                validateClick({**kDefaultClick, **invalid})

    def testOldRolesAndRoundTrip(self):
        with tempfile.TemporaryDirectory() as folder:
            old = newRole()
            old.pop("autoKey")
            old["actions"] = {
                "dismount": {"key": "F8", "enabled": False},
                "summon": {"key": "F4", "enabled": True},
                "battle": {"key": "K", "enabled": False},
            }
            path = Path(folder) / "roles.yaml"
            path.write_text(yaml.safe_dump([old]), encoding="utf-8")
            store = RoleStore(folder)
            role = store.roles[old["id"]]
            self.assertEqual(role["autoKey"], dict(sequence="", intervalMs=300))
            self.assertEqual(role["actions"], {
                "dismount": {"key": "F8"}, "summon": {"key": "F4", "enabled": True},
            })
            self.assertEqual(yaml.safe_load(path.read_text(encoding="utf-8")), [old])
            role["autoKey"] = dict(sequence="q, q 2", intervalMs=135)
            store.save(role)
            second = store.save(newRole("乙"))
            rows = RoleStore(folder).roles
            self.assertEqual(rows[role["id"]]["actions"], role["actions"])
            self.assertEqual(rows[role["id"]]["autoKey"], dict(sequence="Q Q 2", intervalMs=135))
            self.assertEqual(rows[second["id"]]["autoKey"]["sequence"], "")


class InputTest(unittest.TestCase):
    def testPeriodAndMissedTicks(self):
        # 第一次耗时 30ms，第二次耗时 240ms，跳过错过的两次按键。
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.side_effect = [False, True]
        send = Mock()
        with patch("keyboard_simulator.time.monotonic", side_effect=[0, 0.03, 0.10, 0.34]):
            repeatInput(stop, 100, send)
        self.assertEqual(send.call_count, 2)
        self.assertAlmostEqual(stop.wait.call_args_list[0].args[0], 0.07)
        self.assertAlmostEqual(stop.wait.call_args_list[1].args[0], 0.06)

    def testPairingOnInterruptedHold(self):
        keyboard = KeyboardSimulator()
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.side_effect = RuntimeError("中断")
        with patch("keyboard_simulator.win32api.PostMessage") as post:
            with self.assertRaises(RuntimeError):
                keyboard.tapKey("Q", 123, stop, 0.03)
            self.assertEqual([c.args[:3] for c in post.call_args_list],
                             [(123, win32con.WM_KEYDOWN, 81), (123, win32con.WM_KEYUP, 81)])
        with patch("keyboard_simulator.win32api.mouse_event") as mouse:
            with self.assertRaises(RuntimeError):
                keyboard.clickCurrent("left", stop, 0.01)
            self.assertEqual([c.args[0] for c in mouse.call_args_list],
                             [win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP])

    def testLoopAndWindowFailure(self):
        progress = Mock()
        with patch("auto_key.geometry", side_effect=[None]*5+[ValueError("窗口失效")]) as check, \
                patch("keyboard_simulator.win32api.PostMessage") as post, \
                patch("win32gui.SetForegroundWindow") as activate:
            with self.assertRaisesRegex(ValueError, "窗口失效"):
                runAutoKey(dict(sequence="1 F1", intervalMs=10), 42, 9, threading.Event(), progress)
            self.assertEqual(check.call_args_list, [call(42, 9)]*6)
            self.assertEqual([c.args[2] for c in post.call_args_list[::2]], [49, 112, 49, 112, 49])
            self.assertTrue(all(c.args[0] == 42 for c in post.call_args_list))
            progress.assert_called_with(currentKey="1", cycles=2)
            activate.assert_not_called()

    def testFollowCursorAndStop(self):
        for button, down, up in (("left", win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP),
                                 ("right", win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP)):
            stop = threading.Event()
            counts = []

            def progress(count):
                counts.append(count)
                if count == 2:
                    stop.set()

            with patch("mouse_clicker.win32api.GetAsyncKeyState", side_effect=[0x8000, 0, 0, 0]) as mods, \
                    patch("keyboard_simulator.win32api.mouse_event") as mouse, \
                    patch("keyboard_simulator.win32api.SetCursorPos") as move:
                runClick(dict(kDefaultClick, button=button, intervalMs=10), stop, progress)
                self.assertEqual(mods.call_count, 4)
                self.assertEqual(counts, [1, 2])
                self.assertEqual([c.args[0] for c in mouse.call_args_list], [down, up]*2)
                move.assert_not_called()

    def testStopBeforeModifierRelease(self):
        stop = threading.Event()
        stop.set()
        with patch("mouse_clicker.win32api.GetAsyncKeyState", return_value=0x8000), \
                patch("keyboard_simulator.win32api.mouse_event") as mouse:
            runClick(kDefaultClick, stop, Mock())
            mouse.assert_not_called()


class HotkeyTest(unittest.TestCase):
    def testFailedMessageDoesNotApplyOnNextSave(self):
        with tempfile.TemporaryDirectory() as folder, patch("mouse_clicker.ctypes"):
            keys = ClickHotkeys(TaskManager(), folder)
            keys.start()
            try:
                with patch("mouse_clicker.win32api.PostThreadMessage", side_effect=OSError("发送失败")):
                    with self.assertRaises(OSError):
                        keys.save(dict(kDefaultClick, start="F8"))
                pending = threading.Thread(target=keys.save, args=(dict(kDefaultClick, start="F9"),), daemon=True)
                pending.start()
                pending.join(2)
                self.assertFalse(pending.is_alive())
                self.assertEqual(keys.config["start"], "F9")
            finally:
                keys.close()

    def testRegistrationRollbackChangeAndReload(self):
        with tempfile.TemporaryDirectory() as folder, patch("mouse_clicker.ctypes") as native:
            api = native.windll.user32
            tasks = TaskManager()
            keys = ClickHotkeys(tasks, folder)
            keys.start()
            try:
                self.assertEqual(len(keys.registered), 2)
                initial = keys.registered.copy()
                api.RegisterHotKey.side_effect = [1, 0]
                with self.assertRaisesRegex(ValueError, "Alt\\+J"):
                    keys.save(dict(kDefaultClick, start="Alt+K", stop="Alt+J"))
                self.assertEqual(keys.registered, initial)
                self.assertFalse(keys.path.exists())
                api.UnregisterHotKey.assert_called_once_with(None, 3)
                api.RegisterHotKey.side_effect = None
                with patch("mouse_clicker.os.replace", side_effect=OSError("写入失败")):
                    with self.assertRaises(OSError):
                        keys.save(dict(kDefaultClick, start="F8"))
                self.assertEqual(keys.registered, initial)
                config = keys.save(dict(kDefaultClick, start="shift+ctrl+k", button="right"))
                self.assertEqual(config["start"], "Ctrl+Shift+K")
                self.assertNotIn("Ctrl+F11", keys.registered)
            finally:
                keys.close()
            self.assertFalse(keys.registered)
            loaded = ClickHotkeys(tasks, folder)
            loaded.start()
            try:
                self.assertEqual(loaded.config, config)
                self.assertFalse(tasks.workers)
            finally:
                loaded.close()

    def testThreadMessagesAndStopDespiteLongInterval(self):
        with tempfile.TemporaryDirectory() as folder, patch("mouse_clicker.ctypes"), \
                patch("mouse_clicker.win32api.GetAsyncKeyState", return_value=0), \
                patch("keyboard_simulator.win32api.mouse_event") as mouse:
            manager = TaskManager()
            first = threading.Event()
            mouse.side_effect = lambda *_: first.set()
            keys = ClickHotkeys(manager, folder)
            keys.start()
            try:
                keys.save(dict(kDefaultClick, intervalMs=60000))
                for name in ("start", "start"):
                    win32api.PostThreadMessage(keys.thread.native_id, win32con.WM_HOTKEY,
                                               keys.registered[keys.config[name]], 0)
                self.assertTrue(first.wait(2))
                worker = manager.workers["click"][2]
                with self.assertRaises(ValueError):
                    keys.save(kDefaultClick)
                win32api.PostThreadMessage(keys.thread.native_id, win32con.WM_HOTKEY,
                                           keys.registered[keys.config["stop"]], 0)
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(manager.snapshot()["click"]["count"], 1)
                self.assertEqual(mouse.call_count, 2)
            finally:
                keys.close()
                manager.shutdown()


class TaskTest(unittest.TestCase):
    def testRejectedStartDoesNotOverwriteRole(self):
        with tempfile.TemporaryDirectory() as folder, patch("desktop_api.RoleStore", return_value=RoleStore(folder)), \
                patch("desktop_api.listWindows", return_value=[dict(hwnd=1, pid=2)]), \
                patch("task_manager.runAutoKey", side_effect=lambda c, h, p, s, cb: s.wait(5)):
            api = DesktopApi(enableHotkeys=False)
            try:
                first = api.load()["roles"][0]
                second = api.create()
                api.startAutoKey(dict(first, autoKey=dict(sequence="Q", intervalMs=100)), 1, 2)
                with self.assertRaisesRegex(ValueError, "窗口"):
                    api.start(dict(second, name="不应保存"), 1, 2)
                self.assertEqual(RoleStore(folder).roles[second["id"]]["name"], second["name"])
            finally:
                api._close()

    def testConflictsAndDifferentWindows(self):
        role, other = learnedRole(), newRole()
        for item in (role, other):
            item["autoKey"]["sequence"] = "Q"
        with patch("task_manager.runAutoKey", side_effect=lambda c, h, p, s, cb: s.wait(5)), \
                patch("task_manager.runClick", side_effect=lambda c, s, cb: s.wait(5)):
            manager = TaskManager(taskFactory=lambda role, io: Mock(run=lambda: io.wait(5)))
            try:
                manager.start(role, 1, 10)
                manager.startClick(kDefaultClick)
                self.assertNotIn("click", manager.workers)
                self.assertIn("回点", manager.snapshot()["click"]["step"])
                with self.assertRaises(ValueError):
                    manager.startAutoKey(other, 1, 10)
                manager.startAutoKey(other, 2, 20)
                self.assertEqual(len(manager.workers), 2)
                worker = manager.workers[role["id"]][2]
                with manager.lock:
                    manager.stop(role["id"])
                    manager.startClick(kDefaultClick)
                    self.assertNotIn("click", manager.workers)
                worker.join(2)
                with self.assertRaises(ValueError):
                    manager.start(role, 2, 20)
                manager.startAutoKey(role, 1, 10)
                manager.startClick(kDefaultClick)
                self.assertEqual(len(manager.workers), 3)
                with self.assertRaisesRegex(ValueError, "连点"):
                    manager.start(newRole(), 3, 30)
                manager.stop()
                self.assertTrue(all(w[1].is_set() for w in list(manager.workers.values())))
            finally:
                manager.shutdown()
            self.assertFalse(manager.workers)
            manager.startClick(kDefaultClick)
            self.assertFalse(manager.workers)

    def testBridgeWindowFailureAndCleanup(self):
        with tempfile.TemporaryDirectory() as folder, patch("desktop_api.RoleStore", return_value=RoleStore(folder)), \
                patch("desktop_api.listWindows", return_value=[dict(hwnd=1, pid=2)]), \
                patch("auto_key.geometry", side_effect=ValueError("已最小化")), \
                patch("keyboard_simulator.win32api.PostMessage") as post:
            api = DesktopApi(enableHotkeys=False)
            try:
                role = api.load()["roles"][0]
                with self.assertRaisesRegex(ValueError, "序列"):
                    api.startAutoKey(role, 1, 2)
                role["autoKey"]["sequence"] = "f1"
                with self.assertRaisesRegex(ValueError, "窗口"):
                    api.startAutoKey(role, 1, 99)
                api.startAutoKey(role, 1, 2)
                api._close()
                self.assertEqual(api.status()[role["id"]]["kind"], "keys")
                self.assertFalse(api._tasks.workers)
                post.assert_not_called()
            finally:
                api._close()
