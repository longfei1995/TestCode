"""一帧内完成定位。所有坐标均为客户区像素，只有实际点击时才转成屏幕坐标。"""
import re
import threading
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np

from game_param import ImagePath

kPictures = ImagePath.auto_return
kLabels = {
    "地府": ("地府",), "雪原": ("银皑雪原", "雪原"), "苗人洞": ("苗人洞",),
    "大理": ("大理", "大理城"), "孟婆": ("孟婆",), "出窍": ("出窍",),
    "寻路": ("自动寻路", "寻路"), "确定": ("确定", "确认"),
    "移动": ("移动",), "世界地图": ("世界地图", "世界地图界面"),
}
kTemplates = {
    "地府": kPictures.di_fu, "雪原": kPictures.xue_yuan, "苗人洞": kPictures.miao_ren_dong,
    "大理选项": kPictures.da_li, "孟婆": kPictures.meng_po, "出窍": kPictures.chu_qiao,
    "确定": kPictures.move_scene_confirm, "坐标栏": kPictures.auto_find,
}
kHeader = (0.60, 0, 1, 0.26)
kDialog = (0.18, 0.12, 0.82, 0.89)
kWorld = (0.04, 0.04, 0.96, 0.97)
kWhole = (0, 0, 1, 1)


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


@lru_cache(maxsize=16)
def template(path):
    image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise Uncertain(f"无法读取模板 {path}")
    return image


def matches(image, source, threshold=0.88):
    """跨尺度合并同一个控件的重复响应，保留不同位置以便拒绝歧义。"""
    found = []
    for scale in (1, 1.25, 1.5, 0.8, 1.1, 1.75, 2, 0.9, 1.33):
        target = cv2.resize(source, None, fx=scale, fy=scale,
                            interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        h, w = target.shape[:2]
        if h > image.shape[0] or w > image.shape[1]:
            continue
        score = cv2.matchTemplate(image, target, cv2.TM_CCOEFF_NORMED)
        for _ in range(2):
            _, value, _, (x, y) = cv2.minMaxLoc(score)
            if value < threshold:
                break
            found.append((value, Box(x, y, w, h)))
            score[max(0, y-h//2):y+h//2+1, max(0, x-w//2):x+w//2+1] = -1
    result = []
    for _, box in sorted(found, key=lambda v: -v[0]):
        if not any(abs(box.point()[0]-other.point()[0]) < other.w/2 and
                   abs(box.point()[1]-other.point()[1]) < other.h/2 for other in result):
            result.append(box)
    return result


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
    m = re.fullmatch(r"(?:坐标:?)?[\[(]?(\d{1,3})[,、:](\d{1,3})[\])]?", normalize(text))
    return (int(m[1]), int(m[2])) if m else None


class ReturnVision:
    def __init__(self, image, ocr=kOcr):
        self.image = image
        self.ocr = ocr
        self.cache = {}

    def rect(self, region):
        h, w = self.image.shape[:2]
        return tuple(int(factor * size) for factor, size in zip(region, (w, h, w, h)))

    def words(self, region):
        if region not in self.cache:
            x, y, right, bottom = self.rect(region)
            crop = self.image[y:bottom, x:right]
            zoom = 2 if crop.shape[1] < 900 else 1
            if zoom > 1:
                crop = cv2.resize(crop, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
            result = []
            for points, text, score in self.ocr(crop):
                if float(score) < 0.78:
                    continue
                a, b, w, h = cv2.boundingRect(np.asarray(points, np.float32) / zoom)
                result.append((normalize(text), Box(x+a, y+b, w, h)))
            self.cache[region] = result
        return self.cache[region]

    def locate(self, name, region, alias=None):
        labels = kLabels.get(alias or name, (name,))
        boxes = [box for word, box in self.words(region) if word in labels]
        if not boxes and name in kTemplates:
            x, y, right, bottom = self.rect(region)
            boxes = [Box(x+b.x, y+b.y, b.w, b.h)
                     for b in matches(self.image[y:bottom, x:right], template(kTemplates[name]))]
        if len(boxes) > 1:
            raise Uncertain(f"检测到多个“{name}”，请关闭多余窗口或弹窗")
        return boxes[0] if boxes else None

    def position(self):
        words = self.words(kHeader)
        scenes = set()
        coords = set()
        for text, _ in words:
            for name in ("地府", "大理", "雪原", "苗人洞"):
                for label in kLabels[name]:
                    if text.startswith(label) and (text == label or parseCoords(text[len(label):])):
                        scenes.add(name)
                        text = text[len(label):]
                        break
            coord = parseCoords(text)
            if coord is not None:
                coords.add(coord)
        if not scenes:
            for name in ("地府", "雪原", "苗人洞"):
                if self.locate(name, kHeader):
                    scenes.add(name)
        return (next(iter(scenes)) if len(scenes) == 1 else None,
                next(iter(coords)) if len(coords) == 1 else None)

    def panel(self):
        # 用移动按钮及左侧“坐标”双重定位，输入框内容变化不影响定位。
        source = template(kTemplates["坐标栏"])
        x, y, r, b = self.rect((0.32, 0.05, 1, 0.97))
        buttons = matches(self.image[y:b, x:r], source[:, 94:], 0.84)
        panels = []
        for button in buttons:
            scale = button.w / 42
            left, top = x + button.x - round(94*scale), y + button.y
            label = cv2.resize(source[:, :29], (round(29*scale), button.h))
            if left < 2:
                continue
            area = self.image[top:top+button.h, left-2:left+label.shape[1]+2]
            if cv2.matchTemplate(area, label, cv2.TM_CCOEFF_NORMED).max() >= 0.76:
                panels.append(Box(left, top, round(136*scale), button.h))
        if len(panels) > 1:
            raise Uncertain("识别到多个寻路面板")
        return panels[0] if panels else None

    def verifyFields(self, panel, target):
        for start, value in zip((31, 63), target):
            x, y = panel.point(start/136, 0.15)
            r, b = panel.point((start+27)/136, 0.86)
            crop = cv2.resize(self.image[y:b, x:r], None, fx=4, fy=4)
            text = self.ocr(crop, single=True)
            if not text or float(text[0][1]) < 0.8 or normalize(text[0][0]) != str(value):
                return False
        return True

    def confirm(self, scene):
        words = self.words(kDialog)
        hints = [box for word, box in words
                 if any(t in word for t in (*kLabels[scene], "切换场景", "前往", "移动到", "传送"))]
        if not hints:
            return None
        button = self.locate("确定", kDialog)
        if button:
            x, y = button.point()
            h, w = self.image.shape[:2]
            if any(abs(x-box.point()[0]) < 0.2*w and 0 < y-box.point()[1] < 0.26*h
                   for box in hints):
                return button
        return None

    def worldTarget(self, scene):
        # 排除频道消息、任务说明或当前地图名被错当成世界地图中的目的地。
        words = {word for word, _ in self.words(kWorld)}
        if not words.intersection(kLabels["世界地图"]) and len(
            words.intersection({"大理", "苏州", "洛阳", "束河古镇", "楼兰", "洱海", "无量山"})
        ) < 2:
            return None
        return self.locate(scene, kWorld)
