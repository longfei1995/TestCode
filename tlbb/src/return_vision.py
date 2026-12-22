"""一帧内完成定位。所有坐标均为客户区像素，只有实际点击时才转成屏幕坐标。"""
import re
import threading
import unicodedata
from dataclasses import dataclass

import cv2
import numpy as np

kLabels = {
    "地府": ("地府",), "雪原": ("银皑雪原", "雪原"), "苗人洞": ("苗人洞",),
    "大理": ("大理", "大理城"), "孟婆": ("孟婆",), "出窍": ("出窍",),
    "确定": ("确定", "确认"), "世界地图": ("世界地图", "世界地图界面"),
}
kRoutes = {label: scene for scene in ("地府", "大理", "雪原", "苗人洞")
           for label in kLabels[scene]}
kDialog = (0.24, 0.20, 0.76, 0.80)
kWideDialog = (0.15, 0.1, 0.85, 0.9)
kWorld = (0.04, 0.04, 0.96, 0.97)


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    w: int
    h: int

    def point(self, fx=0.5, fy=0.5):
        return round(self.x + self.w * fx), round(self.y + self.h * fy)


class Uncertain(RuntimeError):
    """缺少依据时中止当前角色，避免在错位窗口继续操作。"""


@dataclass(frozen=True)
class Panel:
    xField: Box
    yField: Box
    move: Box

    def names(self):
        # 名称列在坐标栏左上方。按两个输入框的间距缩放，避开标题、简述列和滚动条。
        x, y = self.xField.x, self.xField.y
        unit = (self.yField.x - x) / 32
        return Box(round(x-32*unit), round(y-166*unit), round(81*unit), round(162*unit))


class LocalOcr:
    """跨任务复用一份离线模型，限制并发 CPU 占用。"""
    def __init__(self):
        self.lock = threading.Lock()
        self.model = None

    def __call__(self, image, single=False):
        with self.lock:
            if self.model is None:
                from rapidocr_onnxruntime import RapidOCR
                self.model = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
            items, _ = self.model(image, use_cls=False, use_det=not single)
        return items or []


kOcr = LocalOcr()


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def parseCoords(text):
    text = unicodedata.normalize("NFKC", text).strip()
    m = re.fullmatch(r"(?:坐标:?\s*)?[\[(]?\s*(\d{1,3})(?:\s*[,、:_.]\s*|\s+)(\d{1,3})\s*[\])]?", text)
    return (int(m[1]), int(m[2])) if m else None


def unique(boxes, name):
    if len(boxes) > 1:
        raise Uncertain(f"检测到多个“{name}”，无法确认唯一目标")
    return boxes[0] if boxes else None


class ReturnVision:
    """只解释当前帧。搜索范围、候选框和点击点同时供预览及故障排查使用。"""
    def __init__(self, image, ocr=kOcr):
        self.image = image
        self.h, self.w = image.shape[:2]
        self.ocr = ocr
        self.cache = {}
        self.searches = []
        self.hits = {}
        self.focus = None
        self.mapName = None
        self.expanded = set()

    def clip(self, box):
        x, y = max(0, box.x), max(0, box.y)
        return Box(x, y, max(0, min(self.w, box.x+box.w)-x),
                   max(0, min(self.h, box.y+box.h)-y))

    def area(self, region):
        if isinstance(region, Box):
            return self.clip(region)
        x, y, right, bottom = (round(f*s) for f, s in zip(region, (self.w, self.h)*2))
        return Box(x, y, right-x, bottom-y)

    def crop(self, box):
        return self.image[box.y:box.y+box.h, box.x:box.x+box.w]

    def search(self, name, region, wide=False):
        box = self.area(region)
        self.focus = box
        if wide:
            self.expanded.add(name)
        entry = (name, box, wide)
        if entry not in self.searches:
            self.searches.append(entry)
        return box

    def words(self, region, zoom=None):
        box = self.area(region)
        if box.w < 4 or box.h < 4:
            return []
        zoom = zoom or (2 if box.w < 900 else 1)
        key = (box, zoom)
        if key not in self.cache:
            crop = self.crop(box)
            if zoom > 1:
                crop = cv2.resize(crop, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
            result = []
            for points, text, score in self.ocr(crop):
                if float(score) < 0.78:
                    continue
                a, b, w, h = cv2.boundingRect(np.asarray(points, np.float32) / zoom)
                result.append((unicodedata.normalize("NFKC", text).strip(),
                               Box(box.x+a, box.y+b, w, h)))
            self.cache[key] = result
        return self.cache[key]

    def single(self, box):
        box = self.clip(box)
        if box.w < 4 or box.h < 4:
            return ""
        if box not in self.cache:
            crop = cv2.resize(self.crop(box), None, fx=4, fy=4)
            items = self.ocr(crop, single=True)
            self.cache[box] = normalize(items[0][0]) if items and items[0][1] >= 0.8 else ""
        return self.cache[box]

    def locate(self, name, region, wide=False):
        labels = kLabels.get(name, (name,))
        box = self.search(name, region, wide)
        result = unique([b for word, b in self.words(box) if normalize(word) in labels], name)
        if result:
            self.hits[name] = result
        return result

    def header(self, box):
        words = self.words(box, 4 if box.w <= 220 else 3)
        names, pairs, numbers = [], [], []
        for raw, b in words:
            match = re.fullmatch(r"([\u3400-\u9fff·]{2,12})(.*)", raw)
            if match and not raw.startswith("坐标") and (not match[2] or parseCoords(match[2])):
                names.append((match[1], b))
                raw = match[2]
            pair = parseCoords(raw)
            if pair:
                pairs.append((pair, b))
            elif re.fullmatch(r"\d{1,3}", raw):
                numbers.append((int(raw), b))
        # 两个独立的数字框仅在同一行且间距合理时才能合并。
        for x, left in numbers:
            for y, right in numbers:
                gap = right.x - (left.x+left.w)
                if (-2 <= gap <= 3*left.h and right.x > left.x and
                        abs(left.point()[1]-right.point()[1]) < left.h*0.45):
                    pairs.append(((x, y), Box(left.x, left.y, right.x+right.w-left.x, left.h)))
        aligned = [(name, title, xy, digits) for name, title in names for xy, digits in pairs
                   if title == digits or (
                       0 < digits.y-title.y < 3.2*title.h and
                       abs(digits.point()[0]-title.point()[0]) <= 2*title.h)]
        if len(aligned) == 1:
            return aligned[0]
        if len(names) == 1 and not pairs:
            return (*names[0], None, None)
        return None

    def position(self):
        if "position" not in self.cache:
            best = None
            for wide, width, height in ((False, 205, 74), (True, 410, 148)):
                area = self.search("地图", Box(self.w-width, 0, width, height), wide)
                result = self.header(area)
                if result:
                    best = result
                    if best[2] is not None:
                        break
            if best:
                self.mapName, self.hits["地图"], coords, digits = best
                if digits:
                    self.hits["坐标"] = digits
            else:
                coords = None
            self.cache["position"] = kRoutes.get(self.mapName, self.mapName), coords
        return self.cache["position"]

    def healthScale(self):
        """用左上主角红条起点估算 UI 缩放，残血或遮挡导致红条过短时返回未知。"""
        corner = self.image[:110, :470]
        red = cv2.inRange(corner, (0, 0, 142), (125, 120, 255))
        bars = [cv2.boundingRect(c) for c in cv2.findContours(
            red, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]]
        for x, y, w, h in sorted(bars):
            if not (42 <= x <= 205 and 2.1*y < x < 2.7*y and w >= 0.28*x and w > 8*h):
                continue
            return x/82
        return None

    def mountState(self):
        """True 骑乘、False 步行、None 证据不足。只使用当前帧，不沿用上次状态。"""
        if "mount" not in self.cache:
            self.cache["mount"] = self.detectMount()
        return self.cache["mount"]

    def detectMount(self):
        scale = self.healthScale()
        if not scale:
            return None
        left, top, right, bottom = (round(n*scale) for n in (90, 12, 203, 31))
        name = self.single(Box(left, top, right-left, bottom-top))
        if not name:
            return None
        cx, cy = self.w//2, self.h//2
        half = round(150*scale)
        area = self.clip(Box(cx-half, cy-half, 2*half, half))
        hsv = cv2.cvtColor(self.crop(area), cv2.COLOR_BGR2HSV)
        purple = cv2.inRange(hsv, (105, 95, 155), (150, 255, 255))
        # 连接同一行的蓝紫色文字，要求与头像名称一致，避免把邻近玩家当作自己。
        mask = cv2.dilate(purple, np.ones((3, 9), np.uint8))
        found = []
        for c in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, w, h = cv2.boundingRect(c)
            box = Box(x+area.x, y+area.y, w, h)
            if not (8*scale <= h <= 21*scale and w > h and
                    abs(box.point()[0]-cx) <= 18*scale):
                continue
            if self.single(Box(box.x-1, box.y-1, w+2, h+2)) == name:
                found.append(box)
        if len(found) != 1:
            return None
        box = found[0]
        self.hits["人物名"] = box
        # 用两张已标注实图的高度区间保守判断。字高和 UI 比例应同时吻合。
        lift = cy-box.y-box.h/2
        if 32 <= lift/scale <= 56 and 2.4 <= lift/box.h <= 4.2:
            return False
        if 75 <= lift/scale <= 118 and 5.4 <= lift/box.h <= 8.8:
            return True
        return None

    def travelBlocked(self):
        """在切换骑乘、恢复寻路前检查过场、战斗控制和遮挡操作的弹窗。"""
        hints = ("正在传送", "切换场景", "加载中", "眩晕", "定身", "封穴", "麻痹",
                 "僵直", "恐惧", "昏睡", "不能移动", "无法移动", "战斗中", "无法骑乘")
        return any(any(hint in text for hint in hints) or text in ("确定", "确认", "取消")
                   for text, _ in self.words(kDialog))

    def entry(self):
        # 弧形入口从右向左排字。先用地图名到右边缘的距离估算 UI 缩放。
        if self.panel():
            return None
        self.position()
        title = self.hits.get("地图")
        if not title:
            return None
        scale = (self.w-title.point()[0])/110
        if not 0.55 <= scale <= 2.5:
            return None
        # 坐标栏被遮挡时，不能把已展开的面板再关闭。
        titleArea = self.search("面板标题", Box(self.w-round(176*scale), round(246*scale),
                                             round(176*scale), round(60*scale)))
        if any("自动寻路" in normalize(t) for t, _ in self.words(titleArea, 3)):
            return None
        # 按弧线上的字序逐字读，避免整行 OCR 混入下方的水平面板标题。
        # 只接受至少三个字及颜色同时吻合的同一组，搜索扩大时微调 UI 比例。
        for wide, factors in enumerate(((1,), (1.01, 0.99, 1.015, 0.985, 1.03, 0.97))):
            reach = 120 if wide else 100
            region = Box(self.w-round(reach*scale), round((175 if wide else 190)*scale),
                         round(reach*scale), round((85 if wide else 55)*scale))
            self.search("寻路入口", region, bool(wide))
            for factor in factors:
                u = scale*factor
                radius = round(8*u)
                hits = []
                for char, dx, dy in (("路", 82, 228), ("寻", 65, 225), ("动", 49, 217), ("自", 34, 208)):
                    x, y = self.w-round(dx*u), round(dy*u)
                    glyph = Box(x-radius, y-radius, 2*radius, 2*radius)
                    if self.clip(glyph) != glyph:
                        continue
                    gold = cv2.inRange(self.crop(glyph), (0, 85, 145), (145, 255, 255))
                    if gold.mean() > 6 and self.single(glyph) == char:
                        hits.append(glyph)
                if len(hits) >= 3:
                    target = hits[1]
                    self.hits["寻路入口"] = target
                    return target
        return None

    def fieldBoxes(self, area, threshold):
        # 暗底矩形的外轮廓在填入白色数字后仍然存在。
        mask = cv2.inRange(self.crop(area), (0, 0, 0), (threshold,)*3)
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        boxes = []
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if (9 <= h <= 50 and 1.4 <= w/h <= 2.6 and
                    cv2.contourArea(contour) > 0.77*w*h):
                boxes.append(Box(x+area.x, y+area.y, w, h))
        return boxes

    def findPanels(self, area, threshold=60):
        boxes = self.fieldBoxes(area, threshold)
        panels = []
        for left in sorted(boxes, key=lambda b: b.h):
            for right in boxes:
                dx = right.x-left.x
                if not (0.96*left.w <= dx <= 1.35*left.w and
                        abs(left.w-right.w) <= left.w*0.11 and
                        abs(left.y-right.y)+abs(left.h-right.h) <= left.h*0.22):
                    continue
                unit = dx/32
                label = Box(left.x-dx, left.y-round(2*unit), dx, left.h+round(4*unit))
                if label.x < area.x or self.single(label) != "坐标":
                    continue
                for move in boxes:
                    if (0.9*dx <= move.x-right.x <= 1.26*dx and
                            1.08*left.w <= move.w <= 1.65*left.w and
                            abs(move.point()[1]-left.point()[1]) <= left.h*0.25 and
                            self.single(move) == "移动"):
                        if not any(abs(p.xField.x-left.x) < left.w/3 and
                                   abs(p.xField.y-left.y) < left.h/2 for p in panels):
                            panels.append(Panel(left, right, move))
        return panels

    def panel(self):
        if "panel" not in self.cache:
            for wide, width in enumerate((230, 460)):
                area = self.search("坐标栏", Box(self.w-width, self.h//5, width, self.h), bool(wide))
                panels = self.findPanels(area)
                if not panels:
                    panels = self.findPanels(area, 40)
                panel = unique(panels, "坐标栏")
                if panel:
                    self.hits.update(X=panel.xField, Y=panel.yField, 移动=panel.move)
                    break
            self.cache["panel"] = panel
        return self.cache["panel"]

    def verifyFields(self, panel, target):
        self.focus = Box(panel.xField.x, panel.xField.y,
                         panel.move.x+panel.move.w-panel.xField.x, panel.xField.h)
        return all(self.single(field) == str(number)
                   for field, number in zip((panel.xField, panel.yField), target))

    def npc(self):
        panel = self.panel()
        if not panel:
            return None
        names = panel.names()
        for wide, margin in enumerate((0, max(2, names.w//16))):
            area = self.search("名称列", Box(names.x-margin, names.y-margin,
                                             names.w+2*margin, names.h+margin), bool(wide))
            hit = unique([b for t, b in self.words(area, 3) if normalize(t) == "孟婆"], "孟婆")
            if hit:
                self.hits["孟婆"] = hit
                return hit
        return None

    def dialogBodies(self, box):
        # 左侧 NPC 对话框有一块深色正文区。只在其上沿附近找标题、内部找选项。
        gray = cv2.cvtColor(self.crop(box), cv2.COLOR_BGR2GRAY)
        contours, _ = cv2.findContours(cv2.inRange(gray, 0, 65), cv2.RETR_LIST,
                                      cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if (w >= 120 and 0.65*w < h < 1.8*w and y > 0.08*w and
                    cv2.contourArea(contour) > 0.8*w*h):
                yield Box(box.x+x, box.y+y, w, h)

    def dali(self):
        for wide, width in enumerate((320, 620)):
            box = self.search("孟婆对话", Box(0, 0, min(width, self.w), self.h), bool(wide))
            bodies = list(self.dialogBodies(box))
            if not bodies:
                continue
            top = max(0, min(body.y-round(body.w*0.18) for body in bodies))
            bottom = max(body.y+body.h for body in bodies)
            self.focus = Box(0, top, box.w, bottom-top)
            words = self.words(self.focus)
            titles = [b for text, b in words if normalize(text) == "孟婆"]
            options = [b for text, b in words if normalize(text) in kLabels["大理"]]
            pairs = [(t, b) for t in titles for b in options if any(
                0 < body.y-t.point()[1] < 0.16*body.w and
                abs(body.point()[0]-t.point()[0]) < body.w*0.25 and
                body.x < b.point()[0] < body.x+body.w and body.y < b.y < body.y+body.h
                for body in bodies)]
            pair = unique(pairs, "孟婆对话中的大理选项")
            if pair:
                self.hits["对话标题"], self.hits["大理选项"] = pair
                return pair[1]
        return None

    def revive(self):
        for region in (kDialog, kWideDialog):
            button = self.locate("出窍", region, wide=region == kWideDialog)
            if button:
                x, y = button.point()
                hints = ("死亡", "重伤", "复活", "倒计时", "虚弱", "救援", "倒地")
                if any(any(t in word for t in hints) and abs(b.point()[0]-x) < self.w*0.25
                       and abs(b.point()[1]-y) < self.h*0.25 for word, b in self.words(region)):
                    return button
                # 有些版本只显示按钮，必须能在字外找到完整按钮边框。
                r = button.h
                area = self.clip(Box(x-5*r, y-2*r, 10*r, 4*r))
                edges = cv2.Canny(self.crop(area), 45, 130)
                for contour in cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
                    a, b, w, h = cv2.boundingRect(contour)
                    if (w > button.w and r < h < 3*r and w > h and
                            abs(area.x+a+w/2-x) < r and abs(area.y+b+h/2-y) < r/2 and
                            cv2.contourArea(contour) > 0.7*w*h):
                        return button
                self.hits.pop("出窍", None)
        return None

    def confirm(self, scene):
        for region in (kDialog, kWideDialog):
            area = self.search("切图弹窗", region, region == kWideDialog)
            words = self.words(area)
            hints = [b for t, b in words if any(label in normalize(t) for label in kLabels[scene])]
            if not hints:
                continue
            button = self.locate("确定", region, wide=region == kWideDialog)
            if button:
                x, y = button.point()
                def nearby(b):
                    return abs(x-b.point()[0]) < 0.2*self.w and 0 < y-b.point()[1] < 0.26*self.h

                other = "苗人洞" if scene == "雪原" else "雪原"
                if any(nearby(b) and other in normalize(t) for t, b in words):
                    return None
                if any(nearby(b) for b in hints):
                    return button
        return None

    def worldTarget(self, scene):
        for wide, region in enumerate(((0.1, 0.1, 0.9, 0.9), kWorld)):
            area = self.search("世界地图", region, bool(wide))
            words = {normalize(t) for t, _ in self.words(area)}
            if words.intersection(kLabels["世界地图"]) or len(
                words.intersection({"大理", "苏州", "洛阳", "束河古镇", "楼兰", "洱海", "无量山"})
            ) >= 2:
                hit = self.locate(scene, region, wide=bool(wide))
                if hit:
                    return hit
        return None
