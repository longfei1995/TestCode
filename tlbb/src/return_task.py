"""雪原、苗人洞共用回点步骤。任务只使用本角色的配置和绑定窗口。"""
import time

from return_vision import Uncertain
from role_config import kActions

kNames = {"summon": "召唤宠物", "battle": "开启战斗"}
kStallSeconds = 12
kRecoveryLimit = 2


class RestartRoute(Exception):
    """已死亡或意外返回地府，退出当前步骤，释放输入锁后从头回点。"""


class ReturnTask:
    def __init__(self, role, io):
        self.role = role
        self.io = io
        self.scene = role["scene"]
        self.target = (role["x"], role["y"])
        self.inTrip = False
        self.completed = False
        self.leftHell = False
        self.riding = None
        self.nextDeathCheck = 0
        self.travelDeadline = None

    def see(self, front=False, beforeInput=False):
        view = self.io.see(front=front)
        if self.travelDeadline is not None and time.monotonic() >= self.travelDeadline:
            raise Uncertain("恢复寻路时已超过行程时限，取消本次操作")
        if self.inTrip:
            # 监测时按红条与间隔复核，实际操作前不能沿用上次的存活判断。
            if beforeInput or not view.healthScale() or time.monotonic() >= self.nextDeathCheck:
                if view.revive():
                    if not self.role["revive"]:
                        raise Uncertain("途中死亡，未开启死亡后立即起身，请手动处理")
                    raise RestartRoute("途中死亡")
                self.nextDeathCheck = time.monotonic()+6
            if self.leftHell and view.position()[0] == "地府":
                raise RestartRoute("途中返回地府")
        return view

    def until(self, test, timeout, interval=0.55):
        end = time.monotonic() + timeout
        while True:
            self.io.wait(interval)
            result = test(self.see())
            if result:
                return result
            if time.monotonic() >= end:
                return None

    def transition(self, title, locate, done, timeout=4, double=False, key=None):
        """后台结果不明时，切前台复核。原目标仍存在且下一步没有发生才重试。"""
        io = self.io
        io.report(title)
        sent = False
        missed = False
        while True:
            with io.exclusive():
                view = self.see(front=io.foreground or sent, beforeInput=True)
                if done(view):
                    return
                target = locate(view)
                if not target:
                    if not missed and not sent:
                        missed = True
                        io.report(f"{title}：未找到目标，重新取帧复核")
                        continue
                    raise Uncertain(f"{title}：未识别到唯一目标")
                if key:
                    io.key(key)
                else:
                    io.click(target.point(), double)
                performedInFront = io.foreground or sent
                sent = True
            if self.until(done, timeout):
                return
            if key or performedInFront:
                # 地图键可能是开关，不能因画面延迟而把刚打开的地图关掉。
                with io.exclusive():
                    if done(self.see(front=True)):
                        return
                break
        raise Uncertain(f"{title}：未能确认操作结果")

    def openPanel(self, scene):
        def entry(view):
            if view.position()[0] != scene:
                return None
            return view.entry()

        self.transition("打开寻路面板", entry,
                        lambda v: v.position()[0] == scene and v.panel())

    def leaveHell(self):
        self.openPanel("地府")
        self.transition("寻找孟婆", lambda v: v.position()[0] == "地府" and v.npc(),
                        lambda v: v.dali(), 16, double=True)
        self.transition("前往大理", lambda v: v.position()[0] == "地府" and v.dali(),
                        lambda v: v.position()[0] == "大理", 16)

    def goToMap(self, origin):
        if origin == "地府":
            self.leaveHell()
            origin = "大理"
            self.leftHell = True
        self.changeMount(True, origin)
        self.worldRoute(origin)
        self.io.report("等待进入" + self.scene)
        self.watchTravel(world=True)

    def worldRoute(self, origin, stoppedAt=None):
        io = self.io
        scene = self.scene

        def canOpen(view):
            here, xy = view.position()
            return here == origin and (stoppedAt is None or xy == stoppedAt)

        self.transition("打开世界地图", canOpen,
                        lambda v: v.worldTarget(scene), key="M")
        self.transition("选择" + scene, lambda v: v.worldTarget(scene),
                        lambda v: v.confirm(scene) or v.position()[0] == scene)
        io.report("确认前往" + scene)
        with io.exclusive():
            view = self.see(front=io.foreground, beforeInput=True)
            if view.position()[0] == scene:
                return
            confirm = view.confirm(scene)
            if not confirm:
                raise Uncertain("无法确认切换场景的弹窗")
            io.click(confirm.point())
        io.wait(1)
        with io.exclusive():
            view = self.see()
            if view.confirm(scene):
                # 后台点击没有关闭弹窗。只有在前台再次验证弹窗后才能点击。
                view = self.see(front=True, beforeInput=True)
                button = view.confirm(scene)
                if button and view.position()[0] != scene:
                    io.click(button.point())
        io.wait(1)
        with io.exclusive():
            view = self.see(front=io.foreground, beforeInput=True)
            if view.confirm(scene):
                raise Uncertain("切图弹窗仍未关闭")
            if view.position()[0] != scene and view.worldTarget(scene):
                io.key("ESC")

    def navigate(self):
        self.sendDestination()
        self.io.report("等待到达并复核地图和坐标")
        self.verifyArrival()

    def sendDestination(self, stoppedAt=None):
        io = self.io
        self.openPanel(self.scene)
        io.report(f"输入目标坐标 {self.target}")
        with io.exclusive():
            for attempt in range(2):
                view = self.see(front=io.foreground or bool(attempt), beforeInput=True)
                scene, xy = view.position()
                if scene != self.scene:
                    raise Uncertain("输入坐标前无法确认地图")
                if stoppedAt is not None and xy != stoppedAt:
                    return False
                panel = view.panel()
                if not panel:
                    raise Uncertain("未找到完整坐标栏")
                if view.verifyFields(panel, self.target):
                    break
                for field, number in zip((panel.xField, panel.yField), self.target):
                    io.number(field.point(), number)
                io.wait(0.25)
                view = self.see(beforeInput=True)
                panel = view.panel()
                if (panel and view.position()[0] == self.scene and
                        view.verifyFields(panel, self.target)):
                    break
            else:
                raise Uncertain("无法核对寻路面板或输入坐标，取消移动")
            if stoppedAt is not None and view.position()[1] != stoppedAt:
                return False
            io.click(panel.move.point())
            return True

    def changeMount(self, wanted, scene, xy=None):
        """上下马共用一个切换键。只有两次确认当前状态相反，才能发送一次。"""
        io = self.io
        action = "上马" if wanted else "下马"
        key = self.role["actions"]["dismount"]["key"]
        for attempt in range(2):
            # 首帧可能被特效遮住。只补采一次，后面仍需连续两帧明确一致。
            for sample in range(2):
                if sample:
                    io.wait(0.4)
                before = self.see()
                here, pos = before.position()
                if here != scene or (xy is not None and pos != xy):
                    io.report(f"位置变化，取消{action}")
                    return False
                state = before.mountState()
                if state is not None:
                    break
            else:
                reason = getattr(before, "mountReason", "") or "坐骑状态未确认"
                io.report(f"{reason}，跳过{action}键")
                self.riding = None
                return False
            io.wait(0.4)
            with io.exclusive():
                view = self.see(front=io.foreground or bool(attempt), beforeInput=True)
                here, pos = view.position()
                if here != scene or (xy is not None and pos != xy):
                    io.report(f"位置变化，取消{action}")
                    return False
                current = view.mountState()
                if current != state:
                    self.riding = None
                    reason = getattr(view, "mountReason", "") if current is None else "两帧坐骑状态不一致"
                    io.report(f"{reason or '坐骑状态未确认'}，跳过{action}键")
                    return False
                self.riding = state
                if state == wanted:
                    io.report("已在坐骑上" if wanted else "已是步行状态，无需下马")
                    return True
                if view.travelBlocked():
                    io.report(f"检测到控制、战斗或弹窗，暂不{action}")
                    return False
                io.report(f"{action} · {key} · 第 {attempt+1} 次")
                io.key(key)
            # 读条时其余角色仍能操作。状态不明时不能靠重复切换试探。
            previous = None
            checks = 8 if wanted else 4
            for i in range(checks+1):
                if i == checks and previous != wanted:
                    break
                io.wait(1)
                check = self.see()
                current = check.mountState()
                if current == wanted and previous == wanted:
                    here, pos = check.position()
                    if here != scene or (xy is not None and pos != xy):
                        io.report("位置已变化，结束骑乘复核")
                        return False
                    self.riding = wanted
                    io.report(f"已连续确认{action}成功")
                    return True
                previous = current
            self.riding = None
            if previous is None or previous == wanted:
                break
        io.report(f"无法确认{action}成功")
        return False

    def resumeTravel(self, world, position):
        """仅恢复当前任务，过图、移动中或目标不明确时不重发。"""
        scene, xy = position
        view = self.see()
        if view.position() != position or view.travelBlocked():
            return False
        if view.mountState() is False:
            self.changeMount(True, scene, xy)
        # 上马读条或等待输入锁期间，可能已解除控制并自行继续寻路。
        view = self.see()
        if view.position() != position or view.travelBlocked():
            return False
        if world:
            self.worldRoute(scene, xy)
            return True
        return self.sendDestination(xy)

    def watchTravel(self, world=False):
        """跨地图和局部寻路共用监测。单次重寻路不重置总超时。"""
        io = self.io
        deadline = time.monotonic() + (300 if world else 100)
        last = None
        previousMount = None
        since = 0
        samples = arrivals = retries = 0
        while True:
            io.wait(2 if world else 1)
            view = self.see()
            position = view.position()
            scene, xy = position
            now = time.monotonic()
            if now >= deadline:
                raise Uncertain("等待进入目标地图超时" if world else "无法确认实际坐标，已取消全部到点动作")
            if world and scene == self.scene:
                return
            arrived = position == (self.scene, self.target)
            arrivals = arrivals+1 if arrived else 0
            if arrivals >= 2:
                return

            mount = view.mountState()
            if mount is not None and mount == previousMount and mount != self.riding:
                if self.riding is True and not mount:
                    io.report("检测到途中落马，继续监测步行进度")
                else:
                    io.report("途中骑乘已确认" if mount else "途中步行已确认")
                self.riding = mount
            previousMount = mount

            if arrived or not scene or xy is None or (not world and scene != self.scene):
                last = None
                continue
            if last != position:
                last, since, samples = position, now, 1
                continue
            samples += 1
            if samples < 4 or now-since < kStallSeconds:
                continue
            last = None
            if view.travelBlocked():
                io.report("检测到控制、传送或弹窗，等待恢复")
                continue
            if retries >= kRecoveryLimit:
                raise Uncertain("多次重新寻路后仍停滞，请检查路线、战斗或遮挡")
            io.report(f"{scene} {xy} 持续停滞，复核后尝试恢复寻路")
            self.travelDeadline = deadline
            try:
                if self.resumeTravel(world, position):
                    retries += 1
                    io.report(f"已重新寻路 {retries}/{kRecoveryLimit}")
            finally:
                self.travelDeadline = None

    def verifyArrival(self):
        self.watchTravel()

    def finish(self):
        io = self.io
        for name in kActions:
            action = self.role["actions"][name]
            if not action["enabled"]:
                continue
            if name == "dismount":
                if not self.changeMount(False, self.scene, self.target):
                    raise Uncertain("无法确认到点下马，已暂停剩余动作")
                continue
            with io.exclusive():
                if self.see(front=io.foreground, beforeInput=True).position() != (self.scene, self.target):
                    raise Uncertain("角色位置有变化，已取消剩余动作")
                io.report(kNames[name] + " · " + action["key"])
                io.key(action["key"])
            io.wait(0.8)
        io.report("已到达目标，回点完成")

    def cycle(self):
        io = self.io
        for _ in range(3):
            io.foreground = False
            self.riding = None
            view = self.see()
            if view.revive():
                self.completed = False
                if not self.role["revive"]:
                    io.report("未开启死亡后立即起身，等待手动起身")
                    return
                self.transition("死亡后起身", lambda v: v.revive(),
                                lambda v: v.position()[0] == "地府" and not v.revive(), 8)
                view = self.see()
            scene, xy = view.position()
            if not scene:
                io.report("地图未确认，扩大搜索后重新取帧")
                view = self.see()
                scene, xy = view.position()
                if not scene:
                    raise Uncertain("右上角地图名无法确认，请检查窗口遮挡或界面缩放")
            # 到点后允许在本图内战斗走动。换图或重新启动任务时才再次回点。
            if self.completed:
                if scene == self.scene:
                    io.report("监测中 · " + (view.mapName or scene))
                    return
                io.wait(0.55)
                if self.see().position()[0] != scene:
                    io.report("未连续确认换图，继续监测")
                    return
            self.completed = False
            self.leftHell = scene != "地府"
            self.inTrip = True
            try:
                io.report(f"从{view.mapName or scene}回点至{self.scene} {self.target}")
                if scene != self.scene:
                    self.goToMap(scene)
                    scene, xy = self.see().position()
                if (scene, xy) == (self.scene, self.target):
                    io.report("已在目标坐标，复核位置")
                    self.verifyArrival()
                else:
                    self.navigate()
                self.finish()
                self.completed = True
                return
            except RestartRoute as exc:
                io.report(f"{exc}，停止当前操作并重新检查当前位置")
            finally:
                self.inTrip = False
        raise Uncertain("回点途中连续死亡或返回地府，已暂停该角色")

    def run(self):
        while True:
            self.io.wait()
            self.cycle()
            self.io.wait(self.role["interval"])
