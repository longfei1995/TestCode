"""独立的坐骑学习任务。只有完成两次相反变化才返回可保存的图标。"""
from mount_icon import encodeIcon, kMatch, tileDifference
from return_vision import Uncertain


class MountLearning:
    def __init__(self, role, io):
        self.io = io
        self.key = role["actions"]["dismount"]["key"]
        self.io.frameTimeout = role["frameTimeout"]
        self.position = None
        self.profile = None

    def readBar(self):
        view = self.io.see(front=self.io.foreground)
        scene, xy = view.position()
        if scene == "地府":
            raise Uncertain("地府无法骑乘，请手动前往大理等可骑乘区域后再学习")
        if not scene or xy is None:
            raise Uncertain("学习坐骑需要清晰的地图名与坐标，请检查小地图")
        if self.position is not None and self.position != (scene, xy):
            raise Uncertain("学习期间位置发生变化，请在原地重新学习")
        if view.revive() or view.systemOptions() or view.travelBlocked():
            raise Uncertain("当前无法学习坐骑，请先起身、脱离战斗并关闭弹窗")
        bar = view.statusBar()
        if bar is None:
            raise Uncertain("未能读取完整状态栏，请保持小地图左侧的图标清晰可见")
        if self.profile is not None and self.profile != bar.profile:
            raise Uncertain("学习期间窗口或状态栏位置发生变化，已停止学习")
        self.position = (scene, xy)
        self.profile = bar.profile
        return bar

    def toggle(self, before, step):
        self.io.wait(0.4)
        with self.io.exclusive():
            if not before.sameIcons(self.readBar()):
                raise Uncertain("按键前状态栏发生变化，已停止学习")
            self.io.key(self.key)
            self.io.report(f"学习坐骑 · {step}/2 · 已发送 {self.key}，等待状态栏稳定")

    def waitChange(self, before, expectedIcon=None):
        previous = None
        for _ in range(10):
            self.io.wait(0.85)
            bar = self.readBar()
            if before.sameIcons(bar):
                if previous is not None:
                    raise Uncertain("状态图标变化不稳定，已停止学习")
                continue
            candidate = before.learningCandidate(bar)
            if candidate is None:
                raise Uncertain("无法确定唯一变化的图标，请在其他状态稳定时重新学习")
            if expectedIcon is not None and tileDifference(candidate, expectedIcon) > kMatch:
                raise Uncertain("第二次切换未恢复同一个坐骑图标，未保存")
            if previous is not None:
                if not previous.sameIcons(bar):
                    raise Uncertain("连续两帧的状态图标不一致，已停止学习")
                return bar, candidate
            previous = bar
        raise Uncertain("未确认坐骑切换，请核对上下马键和读条，检查当前骑乘状态后重试")

    def run(self):
        initial = self.readBar()
        self.toggle(initial, 1)
        changed, icon = self.waitChange(initial)
        self.toggle(changed, 2)
        restored, _ = self.waitChange(changed, icon)
        # 从骑乘开始时图标先消失，从步行开始时图标先出现。用日常匹配规则再核对两种画面。
        startedMounted = len(initial.tiles) > len(changed.tiles)
        states = [bar.match(icon)[0] for bar in (initial, changed, restored)]
        if states != [startedMounted, not startedMounted, startedMounted]:
            raise Uncertain("两次切换的图标无法唯一匹配，未保存坐骑图标")
        self.io.report("已恢复学习前的" + ("骑乘状态" if startedMounted else "步行状态"))
        return encodeIcon(icon)
