"""各地图共用回点步骤。任务只使用本角色的配置和绑定窗口。"""
import time
from contextlib import nullcontext
from datetime import datetime

from game_io import FocusLost, FrameExpired
from mount_icon import decodeIcon
from return_vision import Observe, Uncertain

kStallSeconds = 12
kRecoveryLimit = 2


def positionText(scene, xy):
    return f"{scene or '地图未识别'} {xy if xy is not None else '坐标未识别'}"


def blockReason(view):
    return getattr(view, "blockReason", "") or "检测到控制、传送或弹窗"


class RestartRoute(Exception):
    """已死亡或意外返回地府，退出当前步骤，释放输入锁后从头回点。"""


class RouteFailure(Uncertain):
    """可重新定位的行程失败。窗口校验、目标冲突和输入异常不在此范围内。"""


class ReturnTask:
    def __init__(self, role, io):
        self.role = role
        self.io = io
        self.io.frameTimeout = role["frameTimeout"]
        if not role.get("mountIcon"):
            raise ValueError("请先学习该角色的坐骑图标，再开始回点")
        self.io.mountIcon = decodeIcon(role["mountIcon"])
        self.scene = role["scene"]
        self.target = (role["x"], role["y"])
        self.inTrip = False
        self.completed = False
        self.leftHell = False
        self.riding = None
        self.nextDeathCheck = 0
        self.travelDeadline = None
        self.lastMonitor = None
        self.checkBattleClose = False
        self.waitingRevive = False
        self.resetArrival()

    def setPhase(self, phase, battleState=None, step=None):
        progress = getattr(self.io, "progress", None)
        if progress is not None:
            values = dict(phase=phase, battleState=battleState)
            if step is not None:
                values["step"] = step
            if battleState is not None:
                values["lastCheck"] = datetime.now().strftime("%H:%M:%S")
            elif phase in ("observing", "retrying", "returning"):
                values["lastCheck"] = None
            progress(**values)

    def see(self, front=False, beforeInput=False):
        view = self.io.see(front=front)
        # 只在回点过程中处理遮挡，持续监测时不关闭玩家手动打开的菜单。
        if not self.completed and view.systemOptions():
            view = self.closeSystemOptions()
        self.checkTrip(view, beforeInput)
        return view

    def closeSystemOptions(self):
        """在输入锁内重新确认菜单，直接采集复核帧，避免递归发送 ESC。"""
        io = self.io
        with io.exclusive():
            view = io.see(front=io.foreground)
            if view.systemOptions():
                self.checkTrip(view, beforeInput=True)
                io.key("ESC")
                io.report("检测到系统选项菜单，已发送 ESC，等待菜单关闭")
                closed = 0
            else:
                # 等待输入锁期间可能已手动关闭，仍须再取一帧排除漏检。
                closed = 1

        for _ in range(6):
            io.wait(0.3)
            view = io.see()
            closed = 0 if view.systemOptions() else closed+1
            if closed >= 2:
                io.report("已连续确认系统选项菜单关闭")
                return view
        raise Observe("系统选项菜单仍未确认关闭，请手动关闭")

    def checkTrip(self, view, beforeInput):
        if self.travelDeadline is not None and time.monotonic() >= self.travelDeadline:
            raise RouteFailure("恢复寻路时已超过行程时限，取消本次操作")
        if self.inTrip:
            # 监测时按红条与间隔复核，实际操作前不能沿用上次的存活判断。
            if beforeInput or not view.healthScale() or time.monotonic() >= self.nextDeathCheck:
                if view.revive():
                    if not self.role["revive"]:
                        raise Observe("途中死亡，未开启死亡后立即起身，请手动起身")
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
        """鼠标操作在前台重新采集定位；没有画面响应时不重复点击旧点。"""
        io = self.io
        io.report(title)
        missed = False
        refreshed = False
        while True:
            with io.exclusive():
                view = self.see(front=io.foreground or key is None, beforeInput=True)
                if done(view):
                    if key:
                        io.report(f"已识别世界地图和{self.scene}，无需发送 {key}")
                    return True
                if guard and not guard(view):
                    io.report(f"{title}前状态已变化，取消本次操作")
                    return False
                target = locate(view)
                if not target:
                    if not missed:
                        missed = True
                        io.report(f"{title}：未找到目标，重新取帧复核")
                        continue
                    raise RouteFailure(f"{title}：未找到目标")
                if key:
                    try:
                        age = io.key(key)
                    except FrameExpired as exc:
                        # 仅按键前被拦截时补采一次。已发出的地图开关键绝不补发。
                        if refreshed:
                            raise
                        refreshed = True
                        io.report(f"{exc}。未发送 {key}，重新采集并核对地图")
                        continue
                    timing = f" · 从截图到发键 {age:.1f} 秒" if age is not None else ""
                    io.report(f"已发送 {key}{timing}，等待识别世界地图和{self.scene}")
                else:
                    io.click(target.point())
                    io.report(f"{title} · 已发送前台点击至客户区 {target.point()}，等待游戏响应")
            if self.until(done, timeout):
                if not key:
                    io.report(f"{title} · 已识别到预期画面")
                return True
            # 地图键可能是开关。点击也可能已经生效，只做补采，不重发输入。
            with io.exclusive():
                view = self.see(front=True)
                if done(view):
                    return True
                if key:
                    if getattr(view, "worldVisible", False):
                        raise RouteFailure(f"世界地图已打开，未定位到{self.scene}，未点击目的地")
                    raise RouteFailure(f"已发送 {key}，前台复核仍未识别到世界地图，请检查游戏键位和窗口焦点")
            break
        raise RouteFailure(f"{title}已点击，前台复核仍未能确认操作结果")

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
                view = self.see(front=True, beforeInput=True)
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
        if origin and not self.changeMount(True, origin):
            self.io.report("未确认骑乘，继续尝试跨图寻路")
        self.worldRoute(origin)
        self.io.report("等待进入" + self.scene)
        self.watchTravel(world=True)

    def worldRoute(self, origin, stoppedAt=None):
        io = self.io
        scene = self.scene

        def canOpen(view):
            if not origin:
                raise RouteFailure("世界地图状态已变化，取消本次操作")
            if getattr(view, "worldVisible", False):
                raise RouteFailure(f"世界地图已打开，未定位到{scene}，不重复按 M")
            here, xy = view.position()
            if here != origin or (stoppedAt is not None and xy != stoppedAt):
                io.report(f"开图前位置与预期不符，读到{positionText(here, xy)}，未发送 M")
                return False
            return True

        self.transition("打开世界地图 · 核对起点和当前画面", canOpen,
                        lambda v: v.worldTarget(scene) or v.sceneLayout(scene) or v.confirm(scene), key="M")
        io.report(f"已定位到{scene}，核对场景图或切图弹窗")
        def ready(view):
            return view.confirm(scene) or view.position()[0] == scene

        if not self.transition("选择" + scene, lambda v: v.worldTarget(scene),
                               lambda v: ready(v) or v.sceneLayout(scene),
                               guard=lambda v: not v.travelBlocked()):
            raise RouteFailure("世界地图有阻挡，取消选择目的地")
        def landing(view):
            point = view.sceneTarget(scene)
            if point is None and view.sceneLayout(scene):
                raise Observe(f"已打开{scene}场景图，但未确认可点击地面，不重复点击世界地图",
                              lambda v: v.sceneTarget(scene) or v.confirm(scene) or v.position()[0] == scene)
            return point

        if not self.transition("点击场景图跨图寻路", landing, ready,
                               guard=lambda v: not v.travelBlocked()):
            raise RouteFailure("场景图有阻挡，取消跨图寻路")
        io.report("确认前往" + scene)
        with io.exclusive():
            view = self.see(front=True, beforeInput=True)
            if view.position()[0] == scene:
                return
            confirm = view.confirm(scene)
            if not confirm:
                raise RouteFailure(f"未识别到前往{scene}的唯一确认按钮，未发送跨图指令")
            io.click(confirm.point())
            io.report(f"已点击前往{scene}的确认按钮，等待弹窗关闭")
        io.wait(2)
        with io.exclusive():
            view = self.see(front=io.foreground, beforeInput=True)
            if view.confirm(scene):
                raise RouteFailure("切图弹窗仍未关闭")
            if view.position()[0] != scene and (view.worldTarget(scene) or view.sceneTarget(scene)):
                io.key("ESC")
                io.report("跨图确认弹窗已关闭，已发送 ESC 收起世界地图")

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
                view = self.see(front=True, beforeInput=True)
                if view.position()[0] != self.scene:
                    raise RouteFailure("输入坐标前无法确认地图")
                if stoppedAt is not None and not canResume(view):
                    return False
                panel = view.panel()
                if not panel:
                    raise RouteFailure("未找到完整坐标栏")
                if view.verifyFields(panel, self.target):
                    break
                if attempt:
                    io.report("首次输入后坐标未通过核对，切到前台重新填写")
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
                io.report("输入后位置或状态已变化，取消点击移动")
                return False
            io.click(panel.move.point())
            io.report(f"已核对目标 {self.target}，已前台点击“移动” {panel.move.point()}，等待坐标变化")
            return True

    def changeMount(self, wanted, scene, xy=None):
        """切换前后均须连续确认本角色的图标，不确定时不发送切换键。"""
        if not scene or scene == "地府":
            return False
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
                    io.report(f"{blockReason(view)}，暂不{action}")
                    return False
                io.key(key)
                if not wanted:
                    self.pending = "dismount"
                io.report(f"{action} · 已发送 {key} · 第 {attempt+1} 次，等待连续两帧确认")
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
            status = ("骑乘" if previous else "步行") if previous is not None else (
                getattr(check, "mountReason", "") or "坐骑状态未确认")
            io.report(f"{action}后未连续确认，最后一帧为{status}")
            if previous is None or previous == wanted:
                break
        io.report(f"无法确认{action}成功")
        return False

    def resumeTravel(self, world, position):
        """仅恢复当前任务，过图、移动中或目标不明确时不重发。"""
        scene, xy = position
        view = self.see()
        if not self.stillStopped(view, position):
            return False
        if view.mountState() is not True:
            self.changeMount(True, scene, xy)
        # 上马读条或等待输入锁期间，可能已解除控制并自行继续寻路。
        view = self.see()
        if not self.stillStopped(view, position):
            return False
        if world:
            self.worldRoute(scene, xy)
            return True
        return self.sendDestination(xy)

    def stillStopped(self, view, position):
        current = view.position()
        if current != position:
            self.io.report(f"复核读到{positionText(*current)}，无法确认仍在原地，暂不重发")
            return False
        if view.travelBlocked():
            self.io.report(f"{blockReason(view)}，暂不重发寻路")
            return False
        return True

    def watchTravel(self, world=False, mengpo=False):
        """孟婆、跨地图和局部寻路共用监测。单次重寻路不重置总超时。"""
        io = self.io
        started = time.monotonic()
        deadline = started + (300 if world else 100)
        last = None
        lastReport = None
        moving = False
        previousMount = None
        since = 0
        samples = arrivals = retries = 0
        while True:
            io.wait(2 if world else 1)
            view = self.see()
            position = view.position()
            scene, xy = position
            now = time.monotonic()
            location = positionText(scene, xy)
            if now >= deadline:
                io.report(f"已等待 {now-started:.0f} 秒，最后读到{location}")
                if mengpo:
                    raise RouteFailure("寻找孟婆超时，未确认前往大理的选项")
                raise RouteFailure("等待进入目标地图超时" if world else "无法确认实际坐标，已取消全部到点动作")
            if mengpo:
                if scene == "大理" or (scene == "地府" and view.dali()):
                    return
                if scene and scene != "地府":
                    raise RouteFailure("寻找孟婆时已离开地府")
            if world and scene == self.scene:
                io.report(f"已进入{location}，核对目标坐标 {self.target}")
                return
            arrived = not mengpo and position == (self.scene, self.target)
            arrivals = arrivals+1 if arrived else 0
            if arrivals >= 2:
                io.report(f"连续两帧确认到达{location}")
                return

            mount = None if mengpo or scene == "地府" else view.mountState()
            if mount is not None and mount == previousMount and mount != self.riding:
                if self.riding is True and not mount:
                    io.report("检测到途中落马，继续监测步行进度")
                else:
                    io.report("途中骑乘已确认" if mount else "途中步行已确认")
                self.riding = mount
            previousMount = mount

            if arrived:
                io.report(f"已读到目标坐标 {xy}，等待下一帧确认")
                last = None
                continue
            if not scene or xy is None or (not world and not mengpo and scene != self.scene):
                if last is not None or lastReport is None or now-lastReport >= 10:
                    reason = "无法判断是否移动" if not scene or xy is None else f"与目标地图{self.scene}不符"
                    io.report(f"读到{location}，{reason}，继续采集")
                    lastReport = now
                last = None
                moving = False
                continue
            if last != position:
                if last is None:
                    io.report(f"当前{location}，开始观察坐标变化")
                    lastReport = now
                elif not moving or scene != last[0] or now-lastReport >= 10:
                    io.report(f"位置有变化 · {positionText(*last)} → {location}")
                    lastReport = now
                    moving = True
                last, since, samples = position, now, 1
                continue
            samples += 1
            if samples < 4 or now-since < kStallSeconds:
                if now-since >= 4 and lastReport <= since:
                    io.report(f"{location} 已有 {now-since:.0f} 秒未变，继续复核")
                    lastReport = now
                    moving = False
                continue
            last = None
            moving = False
            io.report(f"{location} 连续 {samples} 次读数相同，已停留 {now-since:.0f} 秒")
            if view.travelBlocked():
                io.report(f"{blockReason(view)}，等待恢复，暂不重发寻路")
                continue
            if retries >= kRecoveryLimit:
                raise RouteFailure("寻找孟婆多次停滞" if mengpo else "多次重新寻路后仍停滞，请检查路线、战斗或遮挡")
            io.report(f"未发现明确阻挡，复核后尝试重新寻路（第 {retries+1}/{kRecoveryLimit} 次）")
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
            raise Observe(view.battleReason, lambda v: v.battleState() not in ("冲突", "受限"))
        return state if view.battleButton else "未确认"

    def buttonReady(self, view):
        return self.battleStatus(view) in ("已开启", "已关闭")

    def tabReady(self, view):
        return self.buttonReady(view) or view.battleTab

    def skillReady(self, view):
        return self.tabReady(view) or (not view.skillVisible and view.skillIcon())

    def openBattle(self, retry=False):
        """每一步都在前台重新定位。按钮未确认时不回退到上一步，也不重复点击图标。"""
        io = self.io
        selected = retry or self.pending == "button"
        opened = selected or self.pending == "tab"
        previous = None
        for sample in range(8):
            if sample:
                io.wait(0.35)
            with io.exclusive():
                view = self.see(front=True, beforeInput=True)
                if view.position() != (self.scene, self.target):
                    raise Observe("开战前无法确认目标位置")
                if view.mountState() is True:
                    raise Observe("开战前检测到重新骑乘")
                if view.panel():
                    raise Observe("开战前自动寻路面板仍打开，请收起面板", lambda v: not v.panel())
                state = self.battleStatus(view)
                if view.battleButton:
                    selected = True
                    if state == "已开启":
                        self.sawBattleOn = True
                        self.pending = "verify"
                        io.report("已显示“关闭自动战斗”，保持当前状态并复核")
                        return False
                    # OCR 框的边缘可能抖动，要求两帧的中心落在同一按钮内。
                    x, y = view.battleButton.point()
                    if (state == "已关闭" and previous
                            and abs(previous.point()[0]-x) < previous.w/4
                            and abs(previous.point()[1]-y) < previous.h/2):
                        if not io.unchanged(view.battleButton):
                            io.report("开战按钮画面已变化，取消本次点击，重新识别")
                            previous = None
                            continue
                        io.click(view.battleButton.point())
                        self.battleClicks += 1
                        self.pending = "verify"
                        io.report("已点击“开启自动战斗”，等待按钮变为“关闭自动战斗”")
                        return True
                    previous = view.battleButton if state == "已关闭" else None
                    continue
                previous = None
                if selected or view.battleVisible:
                    selected = True
                elif view.battleTab:
                    io.click(view.battleTab.point())
                    self.pending = "button"
                    io.report("已点击技能面板的“战斗”选项卡")
                    selected = True
                elif view.skillVisible:
                    opened = True
                elif not opened:
                    icon = view.skillIcon()
                    if icon:
                        io.click(icon.point())
                        self.pending = "tab"
                        io.report("已点击技能图标，等待技能面板")
                        opened = True
                    elif sample:
                        raise Observe("未找到底部技能图标，请检查工具栏是否被遮挡", self.skillReady)
        if selected:
            raise Observe("无法复核自动战斗设置和开关按钮，请保持战斗页可见", self.buttonReady)
        raise Observe("未确认技能面板的“战斗”选项卡，请保持技能面板可见", self.tabReady)

    def closeBattlePanel(self, view):
        """仅在开战复核的最后一帧、持有输入锁时收起设置。下次巡检只检查，不补发。"""
        io = self.io
        if (view.systemOptions() or view.panel() or view.travelBlocked()
                or not io.unchanged(view.battleButton)):
            io.report("设置面板变化或有其他遮挡，跳过 ESC，继续监测")
            return
        io.key("ESC")
        self.checkBattleClose = True
        io.report("已发送 ESC 收起自动战斗设置")

    def verifyBattle(self, clicked):
        """同图追怪允许移动。只用设置面板的按钮确认结果，避免把短暂提示当作开关。"""
        io = self.io
        start = time.monotonic()
        previous = None if clicked else "已开启"
        self.sawBattleOn = self.sawBattleOn or not clicked
        for index in range(12):
            if index >= 3 and time.monotonic()-start >= 6:
                break
            io.wait(0.3)
            # 第二帧可能发送 ESC，先获取输入锁再取帧。直接采集，避免误关玩家打开的系统菜单。
            confirming = previous == "已开启"
            with io.exclusive() if confirming else nullcontext():
                view = io.see(front=confirming and io.foreground)
                self.checkTrip(view, beforeInput=True)
                elapsed = time.monotonic()-start
                scene, _ = view.position()
                if scene and scene != self.scene:
                    raise Observe("确认自动战斗时地图发生变化")
                state = self.battleStatus(view)
                if scene != self.scene:
                    state = "未确认"
                if state == "已开启":
                    self.sawBattleOn = True
                    if view.mountState() is True:
                        raise Observe("自动战斗与骑乘状态冲突，请检查")
                    if confirming:
                        io.wait()
                        io.report("已连续确认自动战斗开启 · " + view.battleReason)
                        self.closeBattlePanel(view)
                        return True
            # 点击后给游戏留出响应时间。出现过“关闭自动战斗”后绝不补点。
            if state == previous == "已关闭" and not self.sawBattleOn and elapsed >= 1.5:
                return False
            previous = state
        raise Observe("未连续确认“关闭自动战斗”按钮，请保持战斗页可见")

    def startBattle(self):
        if self.verifyBattle(self.openBattle(retry=self.battleClicks > 0)):
            return
        if self.battleClicks >= 2:
            raise Observe("重试后自动战斗仍为关闭，请手动开启并保持战斗页可见")
        self.pending = "button"
        self.io.report("连续检测到自动战斗关闭，复核位置与坐骑后重试")
        if not self.changeMount(False, self.scene, self.target):
            raise Observe("重试开战前无法确认步行")
        if not self.verifyBattle(self.openBattle(retry=True)):
            raise Observe("重试后自动战斗仍为关闭，请手动开启并保持战斗页可见")

    def closeArrivalPanel(self):
        """到点下马后再收起寻路面板，不在行走中发送 ESC。"""
        io = self.io
        expected = (self.scene, self.target)
        with io.exclusive():
            view = self.see(front=io.foreground, beforeInput=True)
            if view.position() != expected:
                raise Observe("收起寻路面板前无法确认目标位置")
            if not view.panel():
                return
            if view.travelBlocked():
                raise Observe(f"{blockReason(view)}，暂不关闭寻路面板")
            io.key("ESC")
            self.pending = "panel"
            io.report("已发送 ESC 收起自动寻路面板，等待复核")

        closed = 0
        for _ in range(6):
            io.wait(0.3)
            view = self.see()
            if view.position() != expected:
                raise Observe("复核寻路面板时目标位置已变化或未确认")
            closed = 0 if view.panel() else closed + 1
            if closed >= 2:
                self.pending = None
                io.report("已连续确认自动寻路面板关闭")
                return
        raise Observe("自动寻路面板仍未确认关闭，请手动收起，未执行开战操作")

    def finish(self):
        io = self.io
        self.arriving = True
        actions = self.role["actions"]
        if not self.changeMount(False, self.scene, self.target):
            hint = "请确认已步行" if self.pending == "dismount" else "等待坐骑图标稳定"
            raise Observe(f"无法确认到点下马，{hint}")
        if self.pending == "dismount":
            self.pending = None
        self.closeArrivalPanel()
        summon = actions["summon"]
        if summon["enabled"] and not self.restoringBattle:
            with io.exclusive():
                if self.see(front=io.foreground, beforeInput=True).position() != (self.scene, self.target):
                    raise Observe("召宠前角色位置有变化")
                io.report("召唤宠物 · " + summon["key"])
                io.key(summon["key"])
                self.restoringBattle = True
            io.wait(0.8)
        self.checkBattleClose = False
        self.startBattle()
        self.resetArrival()
        io.report("已到达目标，回点完成，继续监测")
        self.lastMonitor = None
        self.updateMonitor(self.scene, "已开启")

    def updateMonitor(self, scene, state, hidden=False):
        """每次巡检都更新时间，日志仅记录本轮首次结果及状态变化。"""
        # 面板隐藏时只展示上次的确认结果，不把它当作新证据或重新打开面板。
        if hidden and state == "未确认" and self.lastMonitor == (scene, "已开启"):
            self.setPhase("monitoring", "已开启（上次确认）", f"监测中 · {scene} · 上次确认自动战斗已开启")
            return
        step = f"监测中 · {scene} · 自动战斗{state}"
        self.setPhase("monitoring", state, step)
        if self.lastMonitor != (scene, state):
            self.io.report(step)
            self.lastMonitor = (scene, state)

    def monitorBattle(self, view, xy):
        """战斗中允许追怪。未看到设置面板按钮时不触发回点。"""
        io = self.io
        state = self.battleStatus(view)
        scene = view.mapName or self.scene
        if self.checkBattleClose:
            self.checkBattleClose = False
            if view.battleVisible:
                io.report("仍可见自动战斗设置，不重复发送 ESC")
        self.updateMonitor(scene, state, hidden=not view.battleVisible)
        if state != "已关闭" or xy is None:
            return
        io.wait(0.55)
        check = self.see()
        if check.revive():
            self.completed = False
            if self.role["revive"]:
                raise RestartRoute("复核战斗时死亡")
            raise Observe("复核战斗时死亡，未开启死亡后立即起身，请手动起身")
        if (check.position() != (self.scene, xy)
                or self.battleStatus(check) != "已关闭"):
            io.report("未连续确认原地关闭自动战斗，继续监测")
            return
        io.report("连续确认自动战斗关闭，重新核对目标位置并恢复战斗")
        self.setPhase("returning")
        self.completed = False
        self.restoringBattle = True

    def revive(self):
        self.resetArrival()
        self.completed = False
        self.setPhase("reviving")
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
        if (fresh.travelBlocked() and not (scene == "地府" and fresh.dali())
                and not (scene not in ("地府", self.scene) and fresh.confirm(self.scene))):
            raise RouteFailure("恢复时仍有控制、战斗或弹窗，暂不操作")
        return fresh

    def routeOnce(self, recovering):
        io = self.io
        io.foreground = False
        self.riding = None
        view = self.see()
        if view.revive():
            self.completed = False
            self.resetArrival()
            if not self.role["revive"]:
                self.waitingRevive = True
                self.setPhase("waitingRevive")
                io.report("未开启死亡后立即起身，等待手动起身")
                return
            self.revive()
            view = self.see()
        scene, xy = view.position()
        if not scene:
            io.report("地图未确认，扩大搜索后重新取帧")
            view = self.see()
            scene, xy = view.position()
            if not scene and not (view.worldTarget(self.scene) or view.sceneLayout(self.scene)
                                  or view.confirm(self.scene)):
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
        self.setPhase("returning")
        self.leftHell = scene != "地府"
        self.inTrip = True
        if recovering and scene:
            view = self.recheckRoute(scene, xy)
            scene, xy = view.position()
            if not scene:
                raise RouteFailure("恢复移动后无法确认地图")
            self.leftHell = scene != "地府"
        if scene:
            io.report(f"从{positionText(view.mapName or scene, xy)}回点至{self.scene} {self.target}")
        else:
            io.report(f"世界地图已展开，复核后继续前往{self.scene} {self.target}")
        if scene != self.scene:
            self.resetArrival()
            self.goToMap(scene)
            scene, xy = self.see().position()
        if (scene, xy) == (self.scene, self.target):
            io.report("已在目标坐标，复核位置")
            self.verifyArrival()
        else:
            self.navigate()
        self.finish()
        self.completed = True

    def resetArrival(self):
        self.arriving = False
        self.pending = None
        self.restoringBattle = False
        self.battleClicks = 0
        self.sawBattleOn = False

    def recoverySample(self, view, issue):
        """只读判断恢复条件。返回可比较的证据，不保存任何可供点击的旧位置。"""
        if isinstance(issue, FocusLost) and not issue.ready(view):
            return None
        if view.systemOptions():
            raise Observe("请手动关闭系统选项菜单")
        if view.revive():
            if not self.role["revive"]:
                self.waitingRevive = True
                raise Observe("角色已死亡，未开启死亡后立即起身，请手动起身")
            return ("死亡",)
        scene, xy = view.position()
        if self.waitingRevive:
            return ("已起身", scene) if scene else None
        if not scene:
            if not self.arriving and (view.confirm(self.scene) or view.sceneLayout(self.scene)
                                      or view.worldTarget(self.scene)):
                return ("地图面板",) if not issue.ready or issue.ready(view) else None
            return None
        if (self.arriving or self.completed) and scene != self.scene:
            return ("换图", scene)
        if issue.ready and not isinstance(issue, FocusLost) and not issue.ready(view):
            return None
        if not self.arriving:
            return ("重新定位", scene)

        # 到点操作中断时，已发出的输入必须先看到结果。追怪可以移动，不能据此重复寻路。
        mounted = view.mountState()
        if mounted is None:
            raise Observe(getattr(view, "mountReason", "") or "无法确认到点下马，等待坐骑图标稳定")
        if self.pending == "dismount" and mounted:
            return None
        if self.pending == "panel" and view.panel():
            return None
        if self.pending == "verify":
            state = self.battleStatus(view)
            if state == "已开启":
                self.sawBattleOn = True
                return None if mounted else ("已开战", scene)
            if state == "已关闭" and (self.sawBattleOn or self.battleClicks >= 2):
                raise Observe("开战结果不稳定或已重试，请手动开启战斗并保持战斗页可见")
            if state != "已关闭" or xy != self.target or mounted or view.travelBlocked():
                return None
            return ("复核开战", scene)
        if self.pending == "tab" and not self.tabReady(view):
            return None
        if self.pending == "button" and not self.buttonReady(view):
            return None
        if xy is None or view.travelBlocked():
            return None
        return ("重新定位", scene, xy, mounted)

    def observe(self, issue):
        """等待时不占输入锁，不调用会关闭菜单的 see，也不切换前台。"""
        io = self.io
        reason = str(issue)
        io.report(f"暂停输入，持续观察 · {reason}")
        phase = "waitingRevive" if self.waitingRevive else "observing"
        self.setPhase(phase, step=reason)
        previous = None
        while True:
            io.wait(self.role["interval"])
            detail = reason
            try:
                view = io.see(passive=True)
                try:
                    sample = self.recoverySample(view, issue)
                except Observe as exc:
                    sample = None
                    detail = str(exc)
                # 即使识别仍有歧义，也要检查窗口是否失效、画面是否过期。
                io.check()
                evidence = (sample, io.shot.bounds) if sample else None
            except Observe as exc:
                evidence = None
                detail = str(exc)
            if evidence and evidence == previous:
                io.wait()
                self.waitingRevive = False
                if sample[0] in ("死亡", "已起身", "换图", "已开战"):
                    self.resetArrival()
                    self.completed = sample[0] == "已开战"
                elif sample[0] == "复核开战":
                    self.pending = "button"
                elif self.pending in ("panel", "dismount"):
                    self.pending = None
                io.report("连续两帧复核通过，恢复任务 · " + sample[0])
                if sample[0] == "已开战":
                    self.updateMonitor(self.scene, "已开启")
                else:
                    self.setPhase("returning")
                return
            previous = evidence
            phase = "waitingRevive" if self.waitingRevive else "observing"
            io.progress(phase=phase, step=detail, lastCheck=datetime.now().strftime("%H:%M:%S"))

    def cycle(self, recovering=False):
        """可恢复的行程失败按检查间隔持续重试。等待时不持有输入锁。"""
        io = self.io
        delay = self.role["interval"]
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
                self.resetArrival()
                # 已开启立即起身时，先处理出窍，再等待下一次出发。
                if self.role["revive"] and self.see().revive():
                    try:
                        self.revive()
                    except RouteFailure as exc:
                        reason = str(exc)
            self.setPhase("retrying", step=reason)
            io.report(f"{reason} · {delay} 秒后重新定位")
            io.wait(delay)
            self.setPhase("returning", step="重新定位，复核当前画面")
            recovering = True

    def run(self):
        self.io.report(f"识别时限 {self.io.frameTimeout} 秒 · 检查间隔 {self.role['interval']} 秒")
        recovering = False
        while True:
            self.io.wait()
            try:
                self.cycle(recovering)
                if self.waitingRevive:
                    raise Observe("未开启死亡后立即起身，请手动起身")
            except Observe as issue:
                self.observe(issue)
                recovering = True
                continue
            recovering = False
            self.io.wait(self.role["interval"])
