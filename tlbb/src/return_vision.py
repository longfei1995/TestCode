"""一帧内完成定位。所有坐标均为客户区像素，只有实际点击时才转成屏幕坐标。"""
import re
import threading
import unicodedata
from dataclasses import dataclass

import cv2
import numpy as np

from game_param import kMaps

kLabels = {
    "地府": ("地府",), "雪原": ("银皑雪原", "银雪原", "雪原"), "苗人洞": ("苗人洞",),
    "汗血岭": ("汗血岭",),
    "大理": ("大理", "大理城"), "孟婆": ("孟婆",), "出窍": ("出窍",),
    "确定": ("确定", "确认"), "世界地图": ("世界地图", "世界地图界面"),
}
kRoutes = {label: scene for scene in ("地府", "大理", *kMaps)
           for label in kLabels[scene]}
kDialog = (0.24, 0.20, 0.76, 0.80)
kWideDialog = (0.15, 0.1, 0.85, 0.9)
kWorld = (0.04, 0.04, 0.96, 0.97)
kSkillTitles = ("普通技能", "门派技能", "盟会技能", "生活技能", "自动战斗设置")

# 技能栏金色剑形图标的 16×16 灰度特征，每格只保留平均亮度的高四位。
kSkillLuma = np.array([int(v, 16)*16+8 for v in (
    "0000111113212100" "0112342243774410" "0124463476622510" "1324888886456420"
    "0343897757494221" "01549457e44a6631" "02598258c5a99520" "0239627412338851"
    "023858a7a2228631" "0238798656179631" "02489ee764396321" "0147cef477ba7431"
    "0147ee9679753321" "025aef6a77422110" "025deb9984321100" "0137657331110000"
)], np.uint8).reshape(16, 16)

# 仅匹配完整状态句。单独的“开启自动战斗”是操作按钮，不能用作成功提示。
kBattleOn = re.compile(
    r"(?:自动战斗(?:中|已(?:经)?(?:开启|启动|开始))|正在自动战斗|"
    r"(?:您|你)?已(?:经)?(?:开启|启动|开始|进入)了?自动战斗(?:状态|模式)?)")
kBattleOff = re.compile(
    r"(?:自动战斗(?:已(?:经)?(?:关闭|结束|停止)|未开启)|"
    r"(?:您|你)?已(?:经)?(?:关闭|结束|停止|退出)了?自动战斗(?:状态|模式)?)")

# 状态栏图标去边后分成 4×4 格，每格只记录平均 RGB 的高四位。
# 顺序为黑马、鹿、仙鹤、火焰马。仅作正向证据，未收录的坐骑不能据此判为步行。
kMountColors = np.array([
    [0x145, 0x257, 0x233, 0x234, 0x269, 0x556, 0x323, 0x212,
     0x568, 0x545, 0x423, 0x323, 0x223, 0x368, 0x38b, 0x234],
    [0x100, 0x643, 0x643, 0x432, 0x000, 0x974, 0x642, 0x742,
     0x432, 0xb85, 0x864, 0x332, 0x643, 0x752, 0x962, 0xb83],
    [0x000, 0x000, 0x222, 0xeee, 0x000, 0x521, 0x333, 0x232,
     0x000, 0x421, 0x000, 0x000, 0x542, 0x000, 0x000, 0x000],
    [0xda4, 0x752, 0x321, 0x753, 0xb63, 0x943, 0x532, 0x211,
     0xa63, 0x932, 0x621, 0x111, 0xb31, 0xc62, 0xa41, 0x511],
])
kMountBgr = (((kMountColors[:, :, None] >> [0, 4, 8]) & 15) * 16 + 8).astype(np.float32)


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


@dataclass
class StatusBar:
    """按从左至右、从上至下的顺序保存这一帧的状态格，不保存计时文字。"""
    profile: tuple
    boxes: list
    tiles: list
    mountIndex: int | None

    def sameIcons(self, other):
        return (other is not None and self.profile == other.profile
                and len(self.tiles) == len(other.tiles)
                and all(tileDifference(a, b) <= 8 for a, b in zip(self.tiles, other.tiles)))

    def changedSlot(self, other):
        """只有增减一格且剩下的图标依次一致，才能把变化归到一个位置。"""
        if other is None or self.profile != other.profile or abs(len(self.tiles)-len(other.tiles)) != 1:
            return None
        short, long = (self, other) if len(self.tiles) < len(other.tiles) else (other, self)
        if short.mountIndex is not None:
            return None
        matches = []
        for index in range(len(long.tiles)):
            rest = long.tiles[:index]+long.tiles[index+1:]
            if all(tileDifference(a, b) <= 8 for a, b in zip(short.tiles, rest)):
                matches.append(index)
        if len(matches) == 1 and long.mountIndex in (None, matches[0]):
            return matches[0]
        return None


def tileDifference(a, b):
    return cv2.norm(a, b, cv2.NORM_L1)/a.size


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


def resemblesSnow(text):
    return len(text) == 4 and sum(a == b for a, b in zip(text, "银皑雪原")) >= 3


def parseCoords(text):
    text = unicodedata.normalize("NFKC", text).strip()
    m = re.fullmatch(r"(?:坐标:?\s*)?[\[(]?\s*(\d{1,3})(?:\s*[,、:_.]\s*|\s+)(\d{1,3})\s*[\])]?", text)
    return (int(m[1]), int(m[2])) if m else None


def hasNameDot(mask, scale):
    """文字末尾应有独立的小点，位置靠近字底。冒号的两个点不能合并成句点。"""
    shapes = sorted(cv2.boundingRect(c) for c in cv2.findContours(
        mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0])
    if len(shapes) < 2:
        return False
    x, y, w, h = shapes[-1]
    right = max(a+c for a, _, c, _ in shapes[:-1])
    bottom = max(b+d for _, b, _, d in shapes[:-1])
    return (scale <= min(w, h) and max(w, h) <= 3*scale
            and 2*scale <= x-right <= 9*scale and abs(y+h-bottom) <= 3*scale)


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
        self.mountReason = ""
        self.mountRow = None
        self.mountProfile = None
        self.missingMountName = False
        self.battleReason = ""
        self.battleButton = None
        self.battleTab = None
        self.skillVisible = False
        self.battleVisible = False
        self.blockReason = ""
        self.worldVisible = False
        self.snowCandidates = set()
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
        # 大窗口里，出窍、切图弹窗和世界地图的搜索区高度重叠。
        # 同帧只扫描一次大图，按文字中心取回各自区域，局部放大识别仍走原路径。
        if (zoom is None and self.w > 1920 and
                box in (self.area(kDialog), self.area(kWideDialog))):
            return [(t, b) for t, b in self.words(kWorld)
                    if box.x <= b.point()[0] < box.x+box.w and box.y <= b.point()[1] < box.y+box.h]
        zoom = zoom or (2 if box.w < 900 else 1)
        key = (box, zoom)
        if key not in self.cache:
            crop = self.crop(box)
            if zoom > 1:
                crop = cv2.resize(crop, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
            result = []
            for points, text, score in self.ocr(crop):
                if float(score) < 0.78:
                    # 仅保留世界地图上待核对的书法地名，不能用于切图弹窗或小地图。
                    if (float(score) >= 0.70 and box == self.area(kWorld) and
                            resemblesSnow(normalize(text))):
                        a, b, w, h = cv2.boundingRect(np.asarray(points, np.float32) / zoom)
                        self.snowCandidates.add(Box(box.x+a, box.y+b, w, h))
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

    def coordinatePair(self, x, left, y, right):
        """小地图像素字体偶尔多读一位。只复核同排数字框，不猜测应删掉哪一位。"""
        if len(x) <= 3 and len(y) <= 3:
            return int(x), int(y)
        if len(x) == len(y):
            return None
        values = []
        for raw, box in ((x, left), (y, right)):
            value = self.single(box)
            if not re.fullmatch(r"\d{1,3}", value):
                return None
            # 合法的一侧须保持不变，超长的一侧另加留白复读。
            if len(raw) == 4:
                raw = self.single(Box(box.x-1, box.y-1, box.w+2, box.h+2))
            if value != raw:
                return None
            values.append(int(value))
        return tuple(values)

    def readDigitFields(self, box):
        """按小地图金色数字之间唯一的宽空隙分栏，分别复读。"""
        if box.w < 2.5*box.h or self.clip(box) != box:
            return None
        gold = cv2.inRange(self.crop(box), (0, 155, 200), (190, 255, 255))
        columns = np.flatnonzero(gold.any(axis=0))
        if len(columns) < 4:
            return None
        gaps = np.flatnonzero(np.diff(columns) >= 0.8*box.h)
        if len(gaps) != 1:
            return None
        pad = round(box.h/6)
        fields = []
        for group in np.split(columns, [gaps[0]+1]):
            x = box.x+int(group[0])-pad
            width = int(group[-1]-group[0])+1+2*pad
            field = Box(x, box.y, width, box.h)
            value = self.single(field)
            if not re.fullmatch(r"\d{1,3}", value):
                return None
            fields.append((value, field))
        return fields

    def splitDigits(self, raw, box):
        """两栏被连读时，复读结果须与原串逐位一致。"""
        fields = self.readDigitFields(box)
        if fields:
            (x, _), (y, _) = fields
            if x+y == raw:
                return int(x), int(y)
        return None

    def recoverDigits(self, title, raw, known):
        """只检出一栏时，沿该行重新分栏，原读数须在原位，漏检栏加留白再核对。"""
        if not (title.y+title.h <= known.y < title.y+2*title.h
                and 0.5*title.h <= known.h <= title.h and len(raw) <= 3):
            return None
        center = title.point()[0]
        row = Box(center-3*title.h, known.y, 6*title.h, known.h)
        fields = self.readDigitFields(row)
        if not fields:
            return None
        (x, left), (y, right) = fields
        if (left.x <= row.x or right.x+right.w >= row.x+row.w
                or right.x-left.x-left.w > 3*row.h):
            return None
        anchor = known.point()[0]
        if left.x <= anchor < left.x+left.w and x == raw:
            value, missing = y, right
        elif right.x <= anchor < right.x+right.w and y == raw:
            value, missing = x, left
        else:
            return None
        if self.single(Box(missing.x-1, row.y-1, missing.w+2, row.h+2)) != value:
            return None
        return (int(x), int(y)), Box(left.x, row.y, right.x+right.w-left.x, row.h)

    def header(self, box):
        words = self.words(box, 4 if box.w <= 220 else 3)
        names, pairs, numbers = [], [], []
        for raw, b in words:
            match = re.fullmatch(r"([\u3400-\u9fff·]{2,12})(.*)", raw)
            if match and not raw.startswith("坐标") and (not match[2] or parseCoords(match[2])):
                name, title = match[1], b
                # 右侧问号和折叠按钮可能粘入标题，如“银皓雪原音”。只复读四字区域。
                if (len(name) in (4, 5) and name not in kRoutes and
                        (resemblesSnow(name[:4]) or name.startswith("银雪原"))):
                    width = min(b.w, round(b.h*5.1))
                    candidate = Box(b.x, b.y, width, b.h)
                    verified = self.single(candidate)
                    if verified in kLabels["雪原"]:
                        name, title = verified, candidate
                names.append((name, title))
                raw = match[2]
            pair = parseCoords(raw)
            if not pair and re.fullmatch(r"\d{4,6}", raw):
                pair = self.splitDigits(raw, b)
            # 单个数字框内的像素间隙可能被读成标点（如 133 → 13:3）。
            if pair and not match and b.w < 2.1*b.h and re.fullmatch(r"\d+[.:]\d+", raw):
                continue
            if pair:
                pairs.append((pair, b))
            elif re.fullmatch(r"\d{1,4}", raw):
                numbers.append((raw, b))
        # 两个独立的数字框仅在同一行且间距合理时才能合并。
        for x, left in numbers:
            for y, right in numbers:
                gap = right.x - (left.x+left.w)
                if (-2 <= gap <= 3*left.h and right.x > left.x and
                        abs(left.point()[1]-right.point()[1]) < left.h*0.45):
                    xy = self.coordinatePair(x, left, y, right)
                    if xy:
                        pairs.append((xy, Box(left.x, left.y, right.x+right.w-left.x, left.h)))
        def alignedWith(title, digits):
            if title == digits:
                return True
            if (0 < digits.y-title.y < 3.2*title.h and
                    abs(digits.point()[0]-title.point()[0]) <= 2*title.h):
                return True
            # 横排小地图将坐标放在地图名右侧，要求两者在同一行。
            gap = digits.x - title.x - title.w
            return (0 <= gap <= 3*title.h and
                    abs(digits.point()[1]-title.point()[1]) < 0.45*title.h)

        aligned = [(name, title, xy, digits) for name, title in names for xy, digits in pairs
                   if alignedWith(title, digits)]
        if len(aligned) == 1:
            return aligned[0]
        if len(names) == 1 and not pairs:
            if len(numbers) == 1:
                recovered = self.recoverDigits(names[0][1], *numbers[0])
                if recovered:
                    return (*names[0], *recovered)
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

    def mountScale(self):
        """按同起点的红蓝条区分两种头像布局。缺少蓝条时保留原有红条判断。"""
        corner = self.image[:120, :500]

        def bars(low, high):
            mask = cv2.inRange(corner, low, high)
            contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
            return [(x, y, w, h) for x, y, w, h in map(cv2.boundingRect, contours)
                    if w > 6*h and w >= 24]

        blue = bars((140, 0, 0), (255, 155, 125))
        for x, y, w, h in sorted(bars((0, 0, 142), (125, 120, 255)), key=lambda b: -b[3]):
            if not (36 <= x <= 205 and 1.8*y <= x <= 2.7*y):
                continue
            for bx, by, bw, _ in blue:
                if abs(x-bx) > x/30 or not 0.05*x <= by-y <= 0.2*x:
                    continue
                # 旧布局的状态条更靠左；满条与起点比例可排除窄头像布局。
                classic = x < 2.25*y or max(w, bw) > 1.85*x
                unit = x / (66 if classic else 82)
                if max(w, bw) <= 160*unit:
                    # 头像边缘可能有几像素裁剪，优先采用邻近的常用缩放。
                    standard = min((0.8, 1, 1.25, 1.5, 1.75, 2), key=lambda s: abs(unit-s))
                    return (standard if abs(unit-standard) <= 0.06*unit else unit), True
        return self.healthScale(), False

    def mountIcon(self, scale):
        """只搜索小地图左侧的状态栏，要求边框和内部颜色分布同时匹配。"""
        area = self.clip(Box(self.w-round(525*scale), round(48*scale),
                             round(365*scale), round(60*scale)))
        if area.w < 28*scale or area.h < 28*scale:
            return None
        strip = cv2.resize(self.crop(area), None, fx=1/scale, fy=1/scale)
        # 归一化后图标为 28×28。每格 6×6，跳过边缘两像素，压缩后金边可能断开。
        grid = cv2.blur(strip, (6, 6), anchor=(0, 0)).astype(np.float32)
        height, width = strip.shape[0]-27, strip.shape[1]-27

        def hasBorder(side):
            b, g, r = cv2.split(side.astype(np.int16))
            return np.mean((g-b > 6) & (r >= g-8) & (r > 85) & (b > 25)) >= 0.2

        matches = []
        for reference in kMountBgr:
            error = np.zeros((height, width), np.float32)
            for i, color in enumerate(reference):
                y, x = 2+6*(i//4), 2+6*(i%4)
                diff = grid[y:y+height, x:x+width] - color
                error += np.einsum("ijk,ijk->ij", diff, diff)
            score, _, (x, y), _ = cv2.minMaxLoc(error)
            if score > reference.size * 16**2:
                continue
            tile = strip[y:y+28, x:x+28]
            sides = (tile[:2], tile[-2:], tile[:, :2], tile[:, -2:])
            if sum(map(hasBorder, sides)) >= 3:
                icon = Box(area.x+round(x*scale), area.y+round(y*scale), round(28*scale), round(28*scale))
                # 同一图标相邻几个像素都可能命中，分开的第二个候选不能用于遮挡判断。
                ys, xs = np.where(error <= reference.size * 16**2)
                uniqueHit = np.ptp(xs) < 8 and np.ptp(ys) < 8
                matches.append((icon, uniqueHit and score <= reference.size * 10**2))
        if not matches:
            return None
        icon, strong = matches[0]
        if self.mountProfile and len(matches) == 1 and strong:
            left = self.statusTile(icon, -1, scale)
            right = self.statusTile(icon, 1, scale)
            if left is not None and right is not None and tileDifference(left, right) > 20:
                self.mountRow = (icon, left, right)
        return icon

    def statusTile(self, icon, offset, scale):
        """状态栏图标宽 28、间隔 3 个界面单位。先核实四边，再取内部颜色。"""
        x = icon.x + round(31*offset*scale)
        box = Box(x, icon.y, icon.w, icon.h)
        if self.clip(box) != box:
            return None
        tile = self.crop(box)
        border = cv2.inRange(tile, (40, 80, 100), (165, 200, 225))
        # 奇数宽窗口归一化时可能有一个像素偏移。
        pad = max(2, round(1.5*scale))
        sides = (border[:pad], border[-pad:], border[:, :pad].T, border[:, -pad:].T)
        if any(side.max(axis=0).mean() < 0.85*255 for side in sides):
            return None
        return cv2.resize(tile[pad:-pad, pad:-pad], (8, 8), interpolation=cv2.INTER_AREA)

    def statusBar(self):
        """从小地图左侧第一格的金边对齐六列，逐行读到空行，缺格时放弃比较。"""
        self.mountState()
        if not self.mountProfile:
            return None
        scale, name = self.mountProfile
        size = round(28*scale)
        area = self.search("状态栏起点", Box(self.w-round(474*scale), round(52*scale),
                                          round(56*scale), round(56*scale)))
        if min(area.w, area.h) < size:
            return None
        mask = cv2.inRange(self.crop(area), (40, 80, 100), (165, 200, 225))
        rim = np.ones((size, size), np.float32)
        width = max(1, round(scale))
        rim[width:-width, width:-width] = 0
        scores = cv2.matchTemplate(mask.astype(np.float32)/255, rim, cv2.TM_CCORR)
        _, score, _, (dx, dy) = cv2.minMaxLoc(scores)
        if score < 0.6*rim.sum():
            return None
        x, y = area.x+dx, area.y+dy
        boxes, tiles = [], []
        gap = False
        row = 0
        while y+round(42*row*scale)+size <= self.h:
            start = Box(x, y+round(42*row*scale), size, size)
            count = len(tiles)
            for column in range(6):
                tile = self.statusTile(start, column, scale)
                if tile is None:
                    gap = True
                    continue
                if gap:
                    return None
                boxes.append(Box(x+round(31*column*scale), start.y, size, size))
                tiles.append(tile)
            if len(tiles) == count:
                break
            row += 1
        if not tiles or not gap:
            return None
        mountIndex = None
        if icon := self.hits.get("坐骑状态"):
            a, b = icon.point()
            for i, box in enumerate(boxes):
                if box.x <= a < box.x+size and box.y <= b < box.y+size:
                    mountIndex = i
                    break
            if mountIndex is None:
                return None
        return StatusBar((self.w, self.h, scale, name, x, y), boxes, tiles, mountIndex)

    def stableMountIcon(self, before):
        """同一角色、同一格连续命中后，取不含边缘背景的区域供发键前复核。"""
        if not self.mountRow or not before.mountRow or self.mountProfile != before.mountProfile:
            return None
        icon, left, right = self.mountRow
        old, oldLeft, oldRight = before.mountRow
        if (icon != old or tileDifference(left, oldLeft) > 8
                or tileDifference(right, oldRight) > 8):
            return None
        pad = round(icon.w/14)
        return Box(icon.x+pad, icon.y+pad, icon.w-2*pad, icon.h-2*pad)

    def confirmsDismount(self, before):
        """只在发送下马键后使用。左邻不动、右邻补位才证明原坐骑状态已移除。"""
        if (not self.missingMountName or not before.mountRow or not self.mountProfile
                or self.mountProfile != before.mountProfile or "坐骑状态" in self.hits
                or (self.w, self.h) != (before.w, before.h)):
            return False
        icon, left, right = before.mountRow
        scale, _ = self.mountProfile
        for offset, expected in ((-1, left), (0, right)):
            tile = self.statusTile(icon, offset, scale)
            if tile is None or tileDifference(tile, expected) > 8:
                return False
        return True

    def matchNames(self, purple, area, scale, portrait, name):
        cx = self.w//2
        # 连接同一行的蓝紫色文字，要求与头像名称一致，避免把邻近玩家当作自己。
        mask = cv2.dilate(purple, np.ones((2*round(scale)+1, 2*round(4*scale)+1), np.uint8))
        found = []
        for c in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, w, h = cv2.boundingRect(c)
            box = Box(x+area.x, y+area.y, w, h)
            if not (8*scale <= h <= 21*scale and h < w <= 215*scale and
                    abs(box.point()[0]-cx) <= 18*scale):
                continue
            # 不同描边需要不同留白。仍要求完整名称一致，不能用近似字替代。
            for pad in (1, 0, max(2, round(3*scale)), max(3, round(4*scale))):
                text = self.single(Box(box.x-pad, box.y-pad, w+2*pad, h+2*pad))
                if text.replace('”', '"') == name.replace('”', '"'):
                    found.append(box)
                    break
                # 头像可能漏读尾点，头顶描边可能将它读成冒号。两处都有点才接受。
                if (text in (name+".", name+":", name+"。") and
                        hasNameDot(purple[y:y+h, x:x+w], scale)):
                    gold = cv2.inRange(cv2.cvtColor(self.crop(portrait), cv2.COLOR_BGR2HSV),
                                       (13, 60, 185), (40, 255, 255))
                    if hasNameDot(gold, scale):
                        found.append(box)
                        break
        return found

    def detectMount(self):
        scale, paired = self.mountScale()
        if not scale:
            self.mountReason = "无法定位头像状态条"
            return None
        left, top, right, bottom = (round(n*scale) for n in (90, 12, 203, 31))
        portrait = Box(left, top, right-left, bottom-top)
        name = self.single(portrait)
        if len(name) < 2:
            self.mountReason = "头像名称不清晰"
            return None
        cx, cy = self.w//2, self.h//2
        half = round(150*scale)
        # 近景下头顶名字可能高出数百像素。先核实本人，再判断状态图标和高度。
        top = max(0, cy-round(390*scale))
        area = self.clip(Box(cx-half, top, 2*half, cy-top))
        hsv = cv2.cvtColor(self.crop(area), cv2.COLOR_BGR2HSV)
        purple = cv2.inRange(hsv, (105, 95, 155), (150, 255, 255))
        found = []
        if scale >= 1.5:
            # 大字号下，附近玩家的蓝字和特效容易与本人亮紫字粘连。
            # 分色后分别核对全名，仍须在两组候选中唯一。
            violet = cv2.inRange(hsv, (124, 95, 235), (131, 255, 255))
            _, labels, stats, _ = cv2.connectedComponentsWithStats(violet)
            keep = stats[:, cv2.CC_STAT_AREA] > 3*scale**2
            keep[0] = False
            violet[~keep[labels]] = 0
            purple = cv2.subtract(purple, violet)
            found.extend(self.matchNames(violet, area, scale, portrait, name))
        outlines = self.matchNames(purple, area, scale, portrait, name)
        # 大字号的字心与描边有时都能读出全名。仅合并一对近乎重合的框，
        # 保留不受描边和特效影响的字心高度。不同位置的同名目标仍拒绝操作。
        if len(found) == len(outlines) == 1:
            a, b = found[0], outlines[0]
            if (abs(a.y-b.y) <= scale and abs(a.x-b.x) <= 2*scale and
                    a.h <= b.h <= a.h*1.25 and a.w <= b.w <= a.w*1.2):
                # 描边可能包含末尾的小点，按完整名称计算水平中心。
                found[0] = Box(b.x, a.y, b.w, a.h)
                outlines.clear()
        found.extend(outlines)
        if len(found) > 1:
            self.mountReason = "出现多个同名目标"
            return None
        if paired:
            self.mountProfile = (scale, name)
        icon = self.mountIcon(scale)
        if icon:
            self.hits["坐骑状态"] = icon
        if not found:
            self.missingMountName = True
            if self.mountRow:
                self.mountReason = "头顶名称被遮挡，头像双条、坐骑图标与相邻状态格吻合"
                return True
            self.mountReason = "未匹配到本人头顶名称"
            return None
        box = found[0]
        self.hits["人物名"] = box
        lift = cy-box.y-box.h/2
        centered = paired and abs(box.point()[0]-cx) <= 6*scale
        if icon:
            # 大字号远景下骑乘名牌仍可能落在常规步行区间。须同时确认图标、双条和本人中轴。
            # 转身时名牌随坐骑横移，仍须位于 matchNames 限定的中轴附近。
            distant = scale >= 1.5 and paired and lift/scale >= 46 and lift/box.h >= 3.1
            if distant or (lift/scale >= 75 and lift/box.h >= 5.4):
                self.mountReason = "状态图标与本人名称高度一致"
                return True
            self.mountReason = "状态图标与人物高度不一致"
            return None
        # 较高的步行名字只在红蓝条相互印证、名字紧靠中轴且字高吻合时接受。
        maxLift, maxRatio = (70, 4.6) if centered else (56, 4.2)
        # 大字号描边和尾点可使步行名字框高达 15 个界面单位。
        minRatio = 2.1 if centered and scale >= 1.5 and box.h <= 15*scale else 2.4
        # 下马后人物朝向可能使名牌稍偏离中轴。仅在低位、双条匹配且白色描边清晰时接受。
        if (paired and scale >= 1.5 and abs(box.point()[0]-cx) <= 10*scale and
                32 <= lift/scale <= 36 and box.h <= 15*scale and 2.1 <= lift/box.h < 2.4):
            outline = cv2.inRange(self.crop(box), (205, 205, 205), (255, 255, 255))
            if np.mean(outline > 0) >= 0.1:
                minRatio = 2.1
        if 32 <= lift/scale <= maxLift and minRatio <= lift/box.h <= maxRatio:
            self.mountReason = "本人名称处于步行高度"
            return False
        if 75 <= lift/scale <= 118 and 5.4 <= lift/box.h <= 8.8:
            self.mountReason = "本人名称处于骑乘高度"
            return True
        self.mountReason = "人物高度不在可靠范围内"
        return None

    def skillIcon(self):
        """只在底部工具栏匹配剑形和金棕色，合并同一图标的不同缩放命中。"""
        area = self.search("技能图标", Box(0, max(0, self.h-100), self.w, 100))
        gray = cv2.cvtColor(self.crop(area), cv2.COLOR_BGR2GRAY)
        found = []
        for size in (26, 32, 40, 48, 56, 64, 72, 80):
            if size > min(gray.shape):
                continue
            pattern = cv2.resize(kSkillLuma, (size, size))
            scores = cv2.matchTemplate(gray, pattern, cv2.TM_CCOEFF_NORMED)
            peaks = (scores >= 0.79) & (scores == cv2.dilate(scores, np.ones((5, 5), np.uint8)))
            for y, x in zip(*np.where(peaks)):
                box = Box(int(x), area.y+int(y), size, size)
                b, g, r, _ = cv2.mean(self.crop(box))
                if r-g > 15 and g-b > 20:
                    found.append((float(scores[y, x]), box))
        if found:
            best = max(found, key=lambda item: item[0])[1]
            x, y = best.point()
            for _, box in found:
                a, b = box.point()
                if abs(a-x)+abs(b-y) > best.w/3:
                    raise Uncertain("检测到多个技能图标，无法确认唯一目标")
            self.hits["技能图标"] = best
            return best
        return None

    def skillWords(self):
        """技能窗口可贴着左上角。沿金色标题栏定位，再按标题宽度找底部控件。"""
        gold = cv2.inRange(self.image, (0, 95, 150), (150, 255, 255))
        lines = cv2.morphologyEx(gold, cv2.MORPH_OPEN, np.ones((1, 101), np.uint8))
        for contour in cv2.findContours(lines, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, w, h = cv2.boundingRect(contour)
            # 两种标题栏的长宽比约为 42 和 77，滤掉按钮边线、头像边框等。
            if not (3 <= h <= 14 and 28 <= w/h <= 112 and 15 < y < self.h-220):
                continue
            bar = Box(x, y+h-52, w, 55)
            for raw, title in self.words(bar):
                name = normalize(raw)
                if name not in kSkillTitles:
                    continue
                yield name, title
                cx, cy = title.point()
                if name == "自动战斗设置":
                    # 按钮中心在标题中心右下方，截图中的偏移约为 (100, 873)。
                    scale = title.w/230
                    row = Box(cx-round(25*scale), cy+round(790*scale),
                              round(255*scale), round(160*scale))
                else:
                    scale = title.w/156
                    row = Box(cx-round(155*scale), cy+round(570*scale),
                              round(300*scale), round(155*scale))
                yield from self.words(self.search("技能面板", row))

    def battleState(self):
        """中央提示可供巡检。只有同一面板内的完整按钮才提供点击位置。"""
        if "battle" not in self.cache:
            self.cache["battle"] = self.detectBattle()
        return self.cache["battle"]

    def detectBattle(self):
        region = self.search("自动战斗", kWideDialog if self.h >= 600 else (0, 0, 1, 1))
        words = list(self.words(region))
        # 两个搜索区可能读到同一行，不把相邻的两个不同控件合并。
        for raw, box in self.skillWords():
            x, y = box.point()
            if not any(normalize(t) == normalize(raw) and abs(b.point()[0]-x) < box.w/2
                       and abs(b.point()[1]-y) < box.h/2 for t, b in words):
                words.append((raw, box))
        titles, buttons, signals, tabs, life = [], [], [], [], []
        for raw, box in words:
            text = normalize(raw)
            if text in kSkillTitles:
                titles.append((text, box))
            elif text == "战斗":
                tabs.append(box)
            elif text == "生活":
                life.append(box)
            elif text in ("开启自动战斗", "关闭自动战斗"):
                buttons.append((text, box))
            elif re.search(r"(?:该|当前)场景中?(?:无法|不能)(?:使用|开启)自动战斗", text):
                signals.append(("受限", text, box))
            elif (abs(box.point()[0]-self.w/2) <= self.w*0.08 and
                  self.h*0.1 <= box.point()[1] <= self.h*0.65):
                text = text.rstrip("!。.")
                if kBattleOn.fullmatch(text):
                    signals.append(("已开启", text, box))
                elif kBattleOff.fullmatch(text):
                    signals.append(("已关闭", text, box))

        if len(buttons) > 1 or len(titles) > 1:
            self.battleReason = "自动战斗设置或开关按钮不唯一"
            return "冲突"
        self.skillVisible = bool(titles or buttons)
        self.battleVisible = bool(buttons) or bool(titles and titles[0][0] == "自动战斗设置")
        if titles:
            name, title = titles[0]
            self.hits["技能标题"] = title
        if titles and name == "自动战斗设置" and buttons:
            text, button = buttons[0]
            if (-0.25*button.w <= button.point()[0]-title.point()[0] <= button.w*0.9 and
                    3.8*button.w <= button.y-title.y <= 6.2*button.w):
                state = "已开启" if text == "关闭自动战斗" else "已关闭"
                signals.insert(0, (state, "设置面板显示“" + text + "”", button))
                self.battleButton = button
        elif titles and not self.battleVisible:
            # 必须与“生活”同排，避免点到说明文字中的“战斗”。
            for tab in tabs:
                x, y = tab.point()
                if (abs(x-title.point()[0]) < title.w and 3.2*title.w < y-title.y < 5*title.w
                        and any(tab.w < x-b.point()[0] < 2.2*tab.w
                                and abs(y-b.point()[1]) < tab.h/2 for b in life)):
                    if self.battleTab:
                        self.battleReason = "战斗选项卡不唯一"
                        return "冲突"
                    self.battleTab = self.hits["战斗选项卡"] = tab
        states = {state for state, _, _ in signals}
        if len(states) > 1:
            self.battleButton = None
            self.battleReason = "自动战斗提示与开关状态冲突"
            return "冲突"
        if signals:
            state, self.battleReason, self.hits["战斗提示"] = signals[0]
            if self.battleButton and state == "已关闭":
                self.hits["开启自动战斗"] = self.battleButton
            return state
        if self.battleVisible:
            self.battleReason = "自动战斗设置标题与开关按钮未能同时确认"
        elif self.battleTab:
            self.battleReason = "已找到战斗选项卡"
        else:
            self.battleReason = "未识别到战斗开关提示，可打开自动战斗设置后再预览"
        return "未确认"

    def travelBlocked(self):
        """在切换骑乘、恢复寻路前检查过场、战斗控制和遮挡操作的弹窗。"""
        self.blockReason = ""
        hints = ("正在传送", "切换场景", "加载中", "眩晕", "定身", "封穴", "麻痹",
                 "僵直", "恐惧", "昏睡", "不能移动", "无法移动", "战斗中", "无法骑乘")
        for raw, _ in self.words(kDialog):
            text = normalize(raw)
            hint = next((hint for hint in hints if hint in text), None)
            if hint or text in ("确定", "确认", "取消", "确定取消", "确认取消") or "开启跨场景自动寻路" in text:
                self.blockReason = f"画面出现“{hint or text}”"
                return True
        return False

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
        digits = self.hits.get("坐标")
        if digits and digits.x >= title.x + title.w and abs(digits.point()[1]-title.point()[1]) < title.h/2:
            # 横排地图下方是整行按钮，按标题字高缩放，并复核按钮内的金色文字。
            unit = title.h / 15
            area = self.search("寻路入口", Box(self.w-round(165*unit), title.y+round(135*unit),
                                               round(165*unit), round(90*unit)))
            button = unique([b for t, b in self.words(area, 4) if normalize(t) == "自动寻路"], "自动寻路")
            if button and 2 < button.w/button.h < 5:
                gold = cv2.inRange(self.crop(button), (0, 85, 145), (145, 255, 255))
                if gold.mean() > 6:
                    self.hits["寻路入口"] = button
                    return button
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
                        panels.append(Panel(left, right, move))
        return panels

    def panel(self):
        if "panel" not in self.cache:
            candidates = []
            for wide, width in enumerate((230, 460)):
                region = Box(self.w-width, self.h//5, width, self.h)
                area = self.search("坐标栏", region, bool(wide))
                # 即使窄区域已有命中，也检查外侧和另一亮度阈值，排除第二组控件。
                for threshold in (60, 40):
                    for panel in self.findPanels(area, threshold):
                        left = panel.xField
                        if not any(abs(p.xField.x-left.x) < left.w/3 and
                                   abs(p.xField.y-left.y) < left.h/2 for p in candidates):
                            candidates.append(panel)
            panel = unique(candidates, "坐标栏")
            if panel:
                self.hits.update(X=panel.xField, Y=panel.yField, 移动=panel.move)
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
        # NPC 对话框和系统选项都有深色正文区。只在其上沿附近找标题、内部找选项。
        gray = cv2.cvtColor(self.crop(box), cv2.COLOR_BGR2GRAY)
        contours, _ = cv2.findContours(cv2.inRange(gray, 0, 65), cv2.RETR_LIST,
                                      cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if (w >= 120 and 0.65*w < h < 1.8*w and y > 0.08*w and
                    cv2.contourArea(contour) > 0.8*w*h):
                yield Box(box.x+x, box.y+y, w, h)

    def systemOptions(self):
        """先筛选居中的竖长菜单，再核对标题和上下两组按钮，避免每帧都做 OCR。"""
        cx, cy = self.w//2, self.h//2
        area = self.clip(Box(cx-300, cy-400, 600, 800))
        bodies = [b for b in self.dialogBodies(area)
                  if 1.3*b.w <= b.h <= 1.5*b.w
                  and abs(b.point()[0]-cx) < 0.08*b.w and abs(b.point()[1]-cy) < 0.1*b.w]
        if not bodies:
            return None
        # 同一块面板的内外边框可能各产生一个轮廓，取内框，排除外侧装饰。
        body = min(bodies, key=lambda b: b.w)
        margin = round(0.16*body.w)
        menu = self.clip(Box(body.x, body.y-margin, body.w, body.h+margin))
        words = [(normalize(t), b) for t, b in self.words(menu)]
        labels = [(t, (b.point()[1]-body.y)/body.h) for t, b in words
                  if abs(b.point()[0]-body.point()[0]) < 0.12*body.w]
        titles = [t for t, y in labels if t == "系统选项" and -0.12 < y < 0]
        upper = any(t in ("显示设置", "声音设置", "游戏性设置") and 0.1 < y < 0.46
                    for t, y in labels)
        lower = any(t in ("返回登录界面", "退出游戏", "返回游戏") and 0.54 < y < 0.96
                    for t, y in labels)
        if not titles and not (upper and lower):
            return None
        self.focus = menu
        if (len(titles) != 1 or not upper or not lower
                or any(t in ("确定", "确认", "取消", "确定取消", "确认取消") for t, _ in words)):
            raise Uncertain("系统选项菜单不完整或有其他弹窗，已暂停操作")
        self.hits["系统选项"] = menu
        return menu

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
                if any(any(t in normalize(word) for t in hints) and abs(b.point()[0]-x) < self.w*0.25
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
        self.hits.pop("确定", None)
        for region in (kDialog, kWideDialog):
            area = self.search("切图弹窗", region, region == kWideDialog)
            words = [(normalize(t), b) for t, b in self.words(area)]
            # 地图上的地名可能与其他弹窗重叠。要求文字表明前往目标，而非离开目标。
            hints = [b for t, b in words if any(
                re.search(r"(?:前往|传送至|传送到|进入|去往|移动到|到达|前去)[：:【「“(\[]*" + label, t)
                for label in kLabels[scene])]
            # 跨场景警告只问是否开启寻路。目的地须由同一帧的场景图标题和专用控件确认。
            prompts = [b for t, b in words if re.fullmatch(r"[你您]确认要开启跨场景自动寻路吗\??", t)]
            if not hints and prompts and self.sceneLayout(scene):
                prompt = unique(prompts, "跨场景寻路提示")
                # 小窗口中两个相邻按钮可能连读。放大复读，仍须定位两份独立文字。
                joined = unique([b for t, b in words if t in ("确定取消", "确认取消")], "跨图按钮")
                if joined:
                    pad = joined.h
                    row = Box(joined.x-pad, joined.y-pad, joined.w+2*pad, joined.h+2*pad)
                    words.extend((normalize(t), b) for t, b in self.words(row, 3)
                                 if normalize(t) in ("确定", "确认", "取消"))
                cancel = unique([b for t, b in words if t == "取消"], "取消")
                button = unique([b for t, b in words if t in kLabels["确定"]], "确定")
                if (button and cancel and 0 < cancel.x-button.x < 3*button.w and
                        abs(cancel.y-button.y) < button.h/2 and
                        0 < button.y-prompt.y < 6*prompt.h):
                    hints = [prompt]
            if not hints:
                continue
            button = unique([b for t, b in words if t in kLabels["确定"]], "确定")
            if button:
                x, y = button.point()
                def nearby(b):
                    return abs(x-b.point()[0]) < 0.2*self.w and 0 < y-b.point()[1] < 0.26*self.h

                if any(nearby(b) and any(other in t for other in kMaps if other != scene)
                       for t, b in words):
                    return None
                if any(nearby(b) for b in hints):
                    self.hits["确定"] = button
                    return button
        return None

    def sceneLayout(self, scene):
        """场景图可能被跨图弹窗遮住，标题、缩放说明和底部操作提示须同时可见。"""
        if scene not in kMaps:
            return None
        words = [(normalize(t), b) for t, b in self.words(kWorld)]
        footer = unique([b for t, b in words if "左键点击地图" in t and "跨场景寻路" in t], "跨场景寻路")
        if not footer:
            return None

        def findTitle(items):
            return unique([b for t, b in items if normalize(t) in kLabels[scene] and
                           abs(b.point()[0]-footer.point()[0]) < footer.w*0.1 and
                           footer.y-b.y > self.h*0.4], scene + "场景图标题")

        title = findTitle(words)
        if not title and scene == "汗血岭":
            # 小窗口中的金色标题容易漏读，沿底部提示的中轴放大复核。
            title = findTitle(self.words(Box(footer.x, 0, footer.w, self.h//4), 3))
        if not title or not any("缩放地图" in t and b.x > title.x+title.w and
                                0 < b.y-title.y < title.h*4 for t, b in words):
            return None
        return title, footer

    def sceneTarget(self, scene):
        """只发起跨图，到图后再填目标坐标。"""
        layout = self.sceneLayout(scene)
        if not layout:
            return None
        title, footer = layout
        x, y = title.point()[0], (title.point()[1]+footer.point()[1])//2
        r = max(4, title.h//2)
        if scene in ("苗人洞", "汗血岭"):
            if scene == "汗血岭":
                # 地图左中部有开阔草地，避开右下角的大宛出口、河道和山石。
                if self.travelBlocked():
                    return None
                offsets = ((-1.55, 0.22), (-1.7, 0), (-1.35, -0.1), (-1, 0), (0, 0))
            else:
                # 苗人洞中心有桥和暗沟，优先选右侧暖棕色岩地。
                offsets = ((1, 0.3), (1, 0), (-1, 0), (0, 0), (-0.6, -0.6))
            for fx, fy in offsets:
                cx, cy = x+round(fx*title.w), y+round(fy*title.w)
                ground = Box(cx-r, cy-r, 2*r, 2*r)
                if self.clip(ground) != ground:
                    continue
                tile = self.crop(ground).astype(np.int16)
                blue, green, red = (tile[:, :, i] for i in range(3))
                if scene == "汗血岭":
                    earth = ((green >= 48) & (green <= 125) & (green-blue >= 30) &
                             (green-red >= 3) & (red-blue >= 15))
                else:
                    earth = ((red >= 48) & (red <= 160) & (red-green >= 18) &
                             (green-blue >= 5) & (green-blue <= 48))
                if earth.mean() >= 0.85 and tile.std(axis=(0, 1)).max() < 20:
                    self.hits["场景图标题"] = title
                    self.hits["跨场景寻路"] = ground
                    return ground
            return None
        center = Box(x-r, y-r, 2*r, 2*r)
        tile = self.crop(center)
        # 雪原空地为蓝色。中心被弹窗、文字或建筑覆盖时不下令。
        blue, green, red = cv2.mean(tile)[:3]
        if not (blue > green+20 and green > red+30 and tile.std(axis=(0, 1)).max() < 24):
            return None
        self.hits["场景图标题"] = title
        self.hits["跨场景寻路"] = center
        return center

    def snowIcon(self, label):
        """雪原的可点击雪山在地名下方。依地名宽度搜索浅色轮廓，不直接偏移点击。"""
        x, y = label.point()
        w = label.w
        area = self.clip(Box(x-w, label.y+label.h, 2*w, round(w*0.6)))
        if not area.w or not area.h:
            return None
        snow = cv2.inRange(self.crop(area), (130, 130, 130), (255, 255, 255))
        size = 2*round(w/56)+1
        snow = cv2.morphologyEx(snow, cv2.MORPH_CLOSE, np.ones((size, size), np.uint8))
        icons = []
        for contour in cv2.findContours(snow, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            a, b, width, height = cv2.boundingRect(contour)
            icon = Box(area.x+a, area.y+b, width, height)
            cx, cy = icon.point()
            if (0.75*w < width < 1.5*w and 0.24*w < height < 0.55*w and
                    abs(cx-x) < 0.2*w and 0.2*w < cy-y < 0.65*w and
                    cv2.contourArea(contour) > 0.35*width*height):
                icons.append(icon)
        return unique(icons, "雪原图标")

    def caveIcon(self, label, scene):
        """苗人洞入口在地名下，汗血岭入口在地名右上。两者都要排除右侧圆圈。"""
        x, _ = label.point()
        w = label.w
        ridge = scene == "汗血岭"
        edge = label.y if ridge else label.y + label.h
        if ridge:
            x += round(w*0.23)
        reach = round(w*0.55)
        top = edge-round(w*(0.46 if ridge else 0.035))
        area = self.clip(Box(x-reach, top, 2*reach, round(w*0.57)))
        if area.w < 4 or area.h < 4:
            return None
        gray = cv2.cvtColor(self.crop(area), cv2.COLOR_BGR2GRAY)
        dark = cv2.inRange(gray, 0, 105)
        icons = []
        for contour in cv2.findContours(dark, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            a, b, width, height = cv2.boundingRect(contour)
            icon = Box(area.x+a, area.y+b, width, height)
            cx, cy = icon.point()
            offset = edge-cy if ridge else cy-edge
            if (0.27*w <= width <= 0.50*w and 0.15*w <= height <= 0.34*w and
                    1.35 <= width/height <= 2.6 and abs(cx-x) < 0.21*w and
                    (0 if ridge else 0.05*w) < offset < 0.36*w and
                    cv2.contourArea(contour) > 0.38*width*height):
                icons.append(icon)
        return unique(icons, scene + "图标")

    def worldTarget(self, scene, requireIcon=True):
        # 雪原可能贴近上沿，直接搜索完整地图并在整个范围内检查唯一性。
        # 汗血岭贴近左边框，常规范围会裁掉地名和入口。
        area = self.search("世界地图", (0, *kWorld[1:]) if scene == "汗血岭" else kWorld)
        words = [(normalize(t), b) for t, b in self.words(area)]
        names = {t for t, _ in words}
        cities = {"大理", "苏州", "洛阳", "束河古镇", "楼兰", "洱海", "无量山"}
        self.worldVisible = bool(names.intersection(kLabels["世界地图"])) or len(names & cities) >= 2
        if not self.worldVisible:
            return None
        targets = []
        for text, box in words:
            # 仅在世界地图拆分连读的相邻地名，保留左侧三字供入口轮廓复核。
            if scene == "汗血岭" and text == "汗血岭大宛":
                targets.append(Box(box.x, box.y, round(box.w*3/5), box.h))
                continue
            if scene == "雪原" and text not in kLabels[scene] and resemblesSnow(text):
                self.snowCandidates.add(box)
                continue
            if text not in kLabels[scene]:
                continue
            # 书法字“皑”可能漏读。只在世界地图内交叉核对辽西和雪狼湖的相对位置。
            if text == "银雪原":
                x, y = box.point()
                nearby = {t for t, b in words if y < b.point()[1] < y+2*box.w
                          and x-box.w < b.point()[0] < x+3*box.w}
                if not {"辽西", "雪狼湖"} <= nearby:
                    continue
            targets.append(box)
        if scene == "雪原":
            # “皑”误读时，按地名宽度核对三处相邻地名，不能仅凭后缀或固定位置点击。
            for box in self.snowCandidates:
                x, y = box.point()
                def neighbor(name, left, top, right, bottom):
                    return any(t == name and left < (b.point()[0]-x)/box.w < right
                               and top < (b.point()[1]-y)/box.w < bottom for t, b in words)

                normal = (neighbor("先王坟", 0.4, 0.5, 1.3, 1.4) and
                          neighbor("雪狼湖", 1.4, 0.3, 2.6, 1.1) and
                          neighbor("黄龙府", 1.5, 1.2, 2.8, 2.1))
                # 鼠标悬停后怪物说明遮住右侧地名，改核对下方两地和紧邻雪山的提示。
                hovered = (neighbor("辽西", -0.5, 0.8, 0.5, 1.6) and
                           neighbor("水晶湖", -0.4, 1.4, 0.7, 2.2) and
                           any("雪原狼" in t and 0.5*box.w < b.x-x < 1.5*box.w and
                               1.2*box.w < b.y-y < 2.4*box.w for t, b in words))
                if normal or hovered:
                    targets.append(box)
        hit = unique(targets, scene)
        if hit and scene in kMaps:
            self.hits[scene + "地名"] = hit
            icon = self.snowIcon(hit) if scene == "雪原" else self.caveIcon(hit, scene)
            hit = icon if icon or requireIcon else hit
        if hit:
            self.hits[scene] = hit
        return hit
