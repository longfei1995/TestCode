"""雪原、苗人洞共用回点步骤。任务只使用本角色的配置和绑定窗口。"""
import time

from return_vision import Uncertain

kStallSeconds = 12
kRecoveryLimit = 2


class RestartRoute(Exception):
    """已死亡或意外返回地府，退出当前步骤，释放输入锁后从头回点。"""


class RouteFailure(Uncertain):
    """可重新定位的行程失败。窗口校验、目标冲突和输入异常不在此范围内。"""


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
        self.restoringBattle = False

    def see(self, front=False, beforeInput=False):
        view = self.io.see(front=front)
        self.checkTrip(view, beforeInput)
        return view

    def checkTrip(self, view, beforeInput):
        if self.travelDeadline is not None and time.monotonic() >= self.travelDeadline:
            raise RouteFailure("恢复寻路时已超过行程时限，取消本次操作")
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

    def until(self, test, timeout, interval=0.55):
        end = time.monotonic() + timeout
        while True:
            self.io.wait(interval)
            result = test(self.see())
            if result:
                return result
            if time.monotonic() >= end:
                return None

    def transition(self, title, locate, done, timeout=4, key=None, guard=None):
        """后台结果不明时，切前台复核。原目标仍存在且下一步没有发生才重试。"""
        io = self.io
        io.report(title)
        sent = False
        missed = False
        while True:
            with io.exclusive():
                view = self.see(front=io.foreground or sent, beforeInput=True)
                if done(view):
                    return True
                if guard and not guard(view):
                    return False
                target = locate(view)
                if not target:
                    if not missed and not sent:
                        missed = True
                        io.report(f"{title}：未找到目标，重新取帧复核")
                        continue
                    raise RouteFailure(f"{title}：未找到目标")
                if key:
                    io.key(key)
                else:
                    io.click(target.point())
                performedInFront = io.foreground or sent
                sent = True
            if self.until(done, timeout):
                return True
            if key or performedInFront:
                # 地图键可能是开关，不能因画面延迟而把刚打开的地图关掉。
                with io.exclusive():
                    if done(self.see(front=True)):
                        return True
                break
        raise RouteFailure(f"{title}：未能确认操作结果")

    def openPanel(self, scene, guard=None):
        def entry(view):
            if view.position()[0] != scene:
                return None
            return view.entry()

        return self.transition("打开寻路面板", entry,
                               lambda v: v.position()[0] == scene and v.panel(), guard=guard)

    def seekMengpo(self, stoppedAt=None):
        """首次出发或停步后重新定位孟婆，不能复用上次点击的坐标。"""
        io = self.io

        def canSeek(view):
            scene, xy = view.position()
            if scene != "地府" or view.dali():
                return False
            return stoppedAt is None or (xy == stoppedAt and not view.travelBlocked())

        if not self.openPanel("地府", guard=canSeek):
            return False
        for attempt in range(2):
            if attempt:
                io.wait(0.5)
            with io.exclusive():
                view = self.see(front=io.foreground or stoppedAt is not None, beforeInput=True)
                if not canSeek(view):
                    return False
                npc = view.npc()
                if npc:
                    io.report("双击孟婆，等待出现前往大理的选项")
                    io.click(npc.point(), double=True)
                    return True
        raise RouteFailure("寻找孟婆：首屏未找到孟婆")

    def leaveHell(self):
        view = self.see()
        if view.position()[0] == "大理":
            return
        if not view.dali():
            self.seekMengpo()
            self.watchTravel(mengpo=True)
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
                raise RouteFailure("无法确认切换场景的弹窗")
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
                raise RouteFailure("切图弹窗仍未关闭")
            if view.position()[0] != scene and view.worldTarget(scene):
                io.key("ESC")

    def navigate(self):
        self.sendDestination()
        self.io.report("等待到达并复核地图和坐标")
        self.verifyArrival()

    def sendDestination(self, stoppedAt=None):
        io = self.io

        def canResume(view):
            return view.position() == (self.scene, stoppedAt) and not view.travelBlocked()

        if not self.openPanel(self.scene, guard=canResume if stoppedAt is not None else None):
            return False
        io.report(f"输入目标坐标 {self.target}")
        with io.exclusive():
            for attempt in range(2):
                view = self.see(front=io.foreground or bool(attempt), beforeInput=True)
                if view.position()[0] != self.scene:
                    raise RouteFailure("输入坐标前无法确认地图")
                if stoppedAt is not None and not canResume(view):
                    return False
                panel = view.panel()
                if not panel:
                    raise RouteFailure("未找到完整坐标栏")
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
                raise RouteFailure("无法核对寻路面板或输入坐标，取消移动")
            if stoppedAt is not None and not canResume(view):
                return False
            io.click(panel.move.point())
            return True

    def changeMount(self, wanted, scene, xy=None):
        """上下马共用一个切换键。只有两次确认当前状态相反，才能发送一次。"""
        io = self.io
        action = "上马" if wanted else "下马"
        key = self.role["actions"]["dismount"]["key"]
        for attempt in range(2):
            # 开战前多留时间等待特效消失。仍需连续两帧明确一致才允许切换。
            samples = 2 if wanted else 5
            for sample in range(samples):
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

    def watchTravel(self, world=False, mengpo=False):
        """孟婆、跨地图和局部寻路共用监测。单次重寻路不重置总超时。"""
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
                if mengpo:
                    raise RouteFailure("寻找孟婆超时，未确认前往大理的选项")
                raise RouteFailure("等待进入目标地图超时" if world else "无法确认实际坐标，已取消全部到点动作")
            if mengpo:
                if scene == "大理" or (scene == "地府" and view.dali()):
                    return
                if scene and scene != "地府":
                    raise RouteFailure("寻找孟婆时已离开地府")
            if world and scene == self.scene:
                return
            arrived = not mengpo and position == (self.scene, self.target)
            arrivals = arrivals+1 if arrived else 0
            if arrivals >= 2:
                return

            mount = None if mengpo else view.mountState()
            if mount is not None and mount == previousMount and mount != self.riding:
                if self.riding is True and not mount:
                    io.report("检测到途中落马，继续监测步行进度")
                else:
                    io.report("途中骑乘已确认" if mount else "途中步行已确认")
                self.riding = mount
            previousMount = mount

            if arrived or not scene or xy is None or (not world and not mengpo and scene != self.scene):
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
                raise RouteFailure("寻找孟婆多次停滞" if mengpo else "多次重新寻路后仍停滞，请检查路线、战斗或遮挡")
            io.report(f"{scene} {xy} 持续停滞，复核后尝试恢复寻路")
            self.travelDeadline = deadline
            try:
                resumed = self.seekMengpo(xy) if mengpo else self.resumeTravel(world, position)
                if resumed:
                    retries += 1
                    io.report(f"已重新寻路 {retries}/{kRecoveryLimit}")
            finally:
                self.travelDeadline = None

    def verifyArrival(self):
        self.watchTravel()

    def battleStatus(self, view):
        state = view.battleState()
        if state in ("冲突", "受限"):
            raise Uncertain(view.battleReason + "，已暂停开战")
        return state

    def battleFrames(self, sent):
        """提示可能很短，按键后先采两帧再做 OCR，以取帧时间计算等待时长。"""
        io = self.io
        start = time.monotonic()
        if sent:
            io.wait(0.1)
            first = io.see()
            firstTime = time.monotonic()
            io.wait(0.2)
            second = io.see()
            secondTime = time.monotonic()
            yield first, firstTime-start
            yield second, secondTime-start
        for index in range(16):
            # 高分辨率或多角色排队时 OCR 可能已耗尽等待时间，仍给延迟反馈一次双帧复核。
            if index >= 2 and time.monotonic() - start >= 6:
                break
            io.wait(0.2)
            yield io.see(), time.monotonic()-start

    def verifyBattle(self, previous):
        """允许开战后追怪移动。只在连续确认关闭时允许一次恢复，未知不能重按开关键。"""
        io = self.io
        seenOn = previous == "已开启"
        for view, elapsed in self.battleFrames(sent=not seenOn):
            io.wait()
            self.checkTrip(view, beforeInput=True)
            scene, _ = view.position()
            if scene and scene != self.scene:
                raise Uncertain("确认自动战斗时地图发生变化")
            state = self.battleStatus(view)
            if scene != self.scene:
                state = "未确认"
            if state == "已开启":
                if view.mountState() is True:
                    raise Uncertain("自动战斗提示与骑乘状态冲突，请检查")
                if previous == state:
                    io.wait()
                    io.report("已连续确认自动战斗开启 · " + view.battleReason)
                    return True
                seenOn = True
            # 面板可能短暂保留按键前的按钮，先给游戏时间响应。
            if state == previous == "已关闭" and not seenOn and elapsed >= 1.5:
                return False
            previous = state
        raise Uncertain("未连续确认自动战斗开启，已暂停，避免重复按键关闭战斗")

    def startBattle(self, key):
        io = self.io
        for attempt in range(2):
            if attempt:
                io.report("连续检测到自动战斗关闭，复核位置与坐骑后重试")
                if not self.changeMount(False, self.scene, self.target):
                    raise Uncertain("重试开战前无法确认步行，已暂停")
            with io.exclusive():
                view = self.see(front=io.foreground, beforeInput=True)
                if view.position() != (self.scene, self.target):
                    raise Uncertain("开战前无法确认目标位置，已暂停")
                if view.mountState() is not False:
                    raise Uncertain("开战前无法确认步行，已暂停")
                state = self.battleStatus(view)
                if state == "已开启":
                    io.report("检测到自动战斗已开启，复核中")
                else:
                    if (attempt or self.restoringBattle) and state != "已关闭":
                        raise Uncertain("无法复核自动战斗已关闭，取消重试")
                    io.report(f"开启自动战斗 · {key} · 第 {attempt+1} 次")
                    io.key(key)
                    state = "未确认"
            if self.verifyBattle(state):
                return
        raise Uncertain("重试后自动战斗仍为关闭，已暂停")

    def finish(self):
        io = self.io
        actions = self.role["actions"]
        if not self.changeMount(False, self.scene, self.target):
            raise Uncertain("无法确认到点下马，已暂停剩余动作")
        summon = actions["summon"]
        if summon["enabled"] and not self.restoringBattle:
            with io.exclusive():
                if self.see(front=io.foreground, beforeInput=True).position() != (self.scene, self.target):
                    raise Uncertain("角色位置有变化，已取消剩余动作")
                io.report("召唤宠物 · " + summon["key"])
                io.key(summon["key"])
            io.wait(0.8)
        self.startBattle(actions["battle"]["key"])
        io.report("已到达目标，回点完成")

    def monitorBattle(self, view, xy):
        """战斗中允许追怪。没有提示不表示已经关闭。"""
        io = self.io
        state = self.battleStatus(view)
        if state != "已关闭" or xy is None:
            io.report(f"监测中 · {view.mapName or self.scene} · 自动战斗{state}")
            return
        io.wait(0.55)
        check = self.see()
        if check.revive():
            self.completed = False
            if self.role["revive"]:
                raise RestartRoute("复核战斗时死亡")
            raise Uncertain("复核战斗时死亡，未开启死亡后立即起身，请手动处理")
        if (check.position() != (self.scene, xy)
                or self.battleStatus(check) != "已关闭"):
            io.report("未连续确认原地关闭自动战斗，继续监测")
            return
        io.report("连续确认自动战斗关闭，重新核对目标位置并恢复战斗")
        self.completed = False
        self.restoringBattle = True

    def revive(self):
        self.completed = self.restoringBattle = False
        self.transition("死亡后起身", lambda v: v.revive(),
                        lambda v: v.position()[0] == "地府" and not v.revive(), 8)

    def recheckRoute(self, scene, xy):
        """等待结束后，如果旧指令已经生效，继续观察行程，避免重复下令。"""
        self.io.wait(0.55)
        fresh = self.see(beforeInput=True)
        here, now = fresh.position()
        if here != scene or (xy is None) != (now is None):
            raise RouteFailure("恢复时地图或坐标尚未稳定，暂不重发寻路")
        if now != xy:
            self.io.report("角色已恢复移动，继续监测原路线")
            if scene == "地府":
                self.watchTravel(mengpo=True)
            else:
                self.watchTravel(world=scene != self.scene)
            return self.see()
        if fresh.travelBlocked() and not (scene == "地府" and fresh.dali()):
            raise RouteFailure("恢复时仍有控制、战斗或弹窗，暂不操作")
        return fresh

    def routeOnce(self, recovering):
        io = self.io
        io.foreground = False
        self.riding = None
        view = self.see()
        if view.revive():
            self.completed = self.restoringBattle = False
            if not self.role["revive"]:
                io.report("未开启死亡后立即起身，等待手动起身")
                return
            self.revive()
            view = self.see()
        scene, xy = view.position()
        if not scene:
            io.report("地图未确认，扩大搜索后重新取帧")
            view = self.see()
            scene, xy = view.position()
            if not scene:
                raise RouteFailure("右上角地图名无法确认，请检查窗口遮挡或界面缩放")
        if self.completed:
            if scene == self.scene:
                self.monitorBattle(view, xy)
                if self.completed:
                    return
            else:
                io.wait(0.55)
                if self.see().position()[0] != scene:
                    io.report("未连续确认换图，继续监测")
                    return
        self.completed = False
        self.leftHell = scene != "地府"
        self.inTrip = True
        if recovering:
            view = self.recheckRoute(scene, xy)
            scene, xy = view.position()
            if not scene:
                raise RouteFailure("恢复移动后无法确认地图")
            self.leftHell = scene != "地府"
        io.report(f"从{view.mapName or scene}回点至{self.scene} {self.target}")
        if scene != self.scene:
            self.restoringBattle = False
            self.goToMap(scene)
            scene, xy = self.see().position()
        if (scene, xy) == (self.scene, self.target):
            io.report("已在目标坐标，复核位置")
            self.verifyArrival()
        else:
            self.navigate()
        self.finish()
        self.completed = True
        self.restoringBattle = False

    def cycle(self):
        """可恢复的行程失败按检查间隔持续重试。等待时不持有输入锁。"""
        io = self.io
        delay = self.role["interval"]
        recovering = False
        while True:
            try:
                self.routeOnce(recovering)
                return
            except (RestartRoute, RouteFailure) as exc:
                reason = str(exc)
                interrupted = isinstance(exc, RestartRoute)
            finally:
                self.inTrip = False
            if interrupted:
                self.restoringBattle = False
                # 已开启立即起身时，先处理出窍，再等待下一次出发。
                if self.role["revive"] and self.see().revive():
                    try:
                        self.revive()
                    except RouteFailure as exc:
                        reason = str(exc)
            io.report(f"{reason} · {delay} 秒后重新定位")
            io.wait(delay)
            recovering = True

    def run(self):
        while True:
            self.io.wait()
            self.cycle()
            self.io.wait(self.role["interval"])
