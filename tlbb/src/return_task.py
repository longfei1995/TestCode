"""雪原、苗人洞共用回点步骤。任务只使用本角色的配置和绑定窗口。"""
import time

from return_vision import Uncertain, kDialog, kWhole
from role_config import kActions

kFind = (0.55, 0, 1, 0.58)
kNames = {"dismount": "下马", "summon": "召唤宠物", "battle": "开启战斗"}


class ReturnTask:
    def __init__(self, role, io):
        self.role = role
        self.io = io
        self.scene = role["scene"]
        self.target = (role["x"], role["y"])

    def until(self, test, timeout, interval=0.55):
        end = time.monotonic() + timeout
        while True:
            self.io.wait(interval)
            result = test(self.io.see())
            if result:
                return result
            if time.monotonic() >= end:
                return None

    def transition(self, title, locate, done, timeout=4, double=False, key=None):
        """后台结果不明时，切前台复核。原目标仍存在且下一步没有发生才重试。"""
        io = self.io
        io.report(title)
        for front in (False, True):
            with io.exclusive():
                view = io.see(front=front or io.foreground)
                if done(view):
                    return
                target = locate(view)
                if not target:
                    if not front:
                        continue
                    raise Uncertain(f"{title}：未识别到唯一目标")
                if key:
                    io.key(key)
                else:
                    io.click(target.point(), double)
                performedInFront = io.foreground
            if self.until(done, timeout):
                return
            if key or performedInFront:
                # 地图键可能是开关，不能因画面延迟而把刚打开的地图关掉。
                with io.exclusive():
                    if done(io.see(front=True)):
                        return
                break
        raise Uncertain(f"{title}：未能确认操作结果")

    def goToMap(self):
        io = self.io
        scene = self.scene
        self.transition("打开地府寻路", lambda v: v.locate("寻路", kFind),
                        lambda v: v.locate("孟婆", kWhole))
        self.transition("寻找孟婆", lambda v: v.locate("孟婆", kWhole),
                        lambda v: v.locate("大理选项", kDialog, "大理"), 16, double=True)
        self.transition("前往大理", lambda v: v.locate("大理选项", kDialog, "大理"),
                        lambda v: v.position()[0] == "大理", 16)
        io.report("骑乘并准备打开世界地图")
        with io.exclusive():
            if io.see(front=io.foreground).position()[0] != "大理":
                raise Uncertain("尚未确认进入大理")
            io.key(self.role["actions"]["dismount"]["key"])
        io.wait(7)
        self.transition("打开世界地图", lambda v: v.position()[0] == "大理",
                        lambda v: v.worldTarget(scene), key="M")
        self.transition("选择" + scene, lambda v: v.worldTarget(scene),
                        lambda v: v.confirm(scene) or v.position()[0] == scene)
        io.report("确认前往" + scene)
        with io.exclusive():
            view = io.see(front=io.foreground)
            if view.position()[0] == scene:
                return
            confirm = view.confirm(scene)
            if not confirm:
                raise Uncertain("无法确认切换场景的弹窗")
            io.click(confirm.point())
        io.wait(1)
        with io.exclusive():
            view = io.see()
            if view.confirm(scene):
                # 后台点击没有关闭弹窗。只有在前台再次验证弹窗后才能点击。
                view = io.see(front=True)
                button = view.confirm(scene)
                if button and view.position()[0] != scene:
                    io.click(button.point())
                    io.wait(1)
                    view = io.see()
            if view.confirm(scene):
                raise Uncertain("切图弹窗仍未关闭")
            if view.position()[0] != scene and view.worldTarget(scene):
                io.key("ESC")
        io.report("等待进入" + scene)
        if not self.until(lambda v: v.position()[0] == scene, 300, 2):
            raise Uncertain("等待进入目标地图超时")

    def navigate(self):
        io = self.io
        self.transition("打开坐标寻路", lambda v: v.locate("寻路", kFind),
                        lambda v: v.panel())
        io.report(f"输入目标坐标 {self.target}")
        with io.exclusive():
            view = io.see(front=io.foreground)
            panel = view.panel()
            if panel is None:
                raise Uncertain("寻路面板已消失")
            # 1.png 的原始控件宽 136 像素。按当前匹配框的比例定位两个输入框。
            for attempt in range(2):
                if attempt:
                    # 尚未发出移动命令，可以在前台重新定位和填写表单。
                    view = io.see(front=True)
                    panel = view.panel()
                    if not panel:
                        raise Uncertain("切换后未找到寻路面板")
                    if view.verifyFields(panel, self.target):
                        break
                for fraction, number in zip((44/136, 75/136), self.target):
                    io.number(panel.point(fraction), number)
                io.wait(0.25)
                view = io.see()
                if view.panel() == panel and view.verifyFields(panel, self.target):
                    break
            else:
                raise Uncertain("无法核对寻路面板或输入坐标，取消移动")
            io.click(panel.point(113/136))
        io.report("等待到达并复核地图和坐标")
        self.verifyArrival()

    def verifyArrival(self):
        count = 0

        def arrived(view):
            nonlocal count
            scene, xy = view.position()
            count = count + 1 if scene == self.scene and xy == self.target else 0
            return count >= 2

        if not self.until(arrived, 100, 1):
            raise Uncertain("无法确认实际坐标，已取消全部到点动作")

    def finish(self):
        io = self.io
        with io.exclusive():
            for name in kActions:
                action = self.role["actions"][name]
                if not action["enabled"]:
                    continue
                if io.see(front=io.foreground).position() != (self.scene, self.target):
                    raise Uncertain("角色位置有变化，已取消剩余动作")
                io.report(kNames[name] + " · " + action["key"])
                io.key(action["key"])
                io.wait(0.8)
        io.report("已到达目标，回点完成")

    def cycle(self):
        io = self.io
        io.foreground = False
        view = io.see()
        if self.role["revive"] and view.locate("出窍", kDialog):
            self.transition("死亡后起身", lambda v: v.locate("出窍", kDialog),
                            lambda v: v.position()[0] == "地府", 8)
            view = io.see()
        scene, _ = view.position()
        if scene != "地府":
            io.report("监测中 · " + (scene or "暂未识别到地府"))
            return
        self.goToMap()
        self.navigate()
        self.finish()

    def run(self):
        while True:
            self.io.wait()
            self.cycle()
            self.io.wait(self.role["interval"])
