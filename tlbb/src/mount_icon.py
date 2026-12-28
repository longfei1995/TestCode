"""角色只保存去边、归一化后的单格图标。整帧和其他状态格仅在内存中比较。"""
import base64
from dataclasses import dataclass

import cv2
import numpy as np

kIconSize = 16
kMatch = 8
kUncertain = 15


def encodeIcon(tile):
    ok, data = cv2.imencode(".png", tile)
    if not ok:
        raise ValueError("坐骑图标编码失败")
    return base64.b64encode(data).decode("ascii")


def decodeIcon(encoded):
    if not isinstance(encoded, str) or len(encoded) > 2048:
        raise ValueError("坐骑图标格式错误")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError("坐骑图标编码错误") from exc
    # 只接受本程序生成的固定尺寸 RGB PNG，解码前限制宽高。
    header = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + kIconSize.to_bytes(4, "big") * 2 + b"\x08\x02"
    if not data.startswith(header):
        raise ValueError("坐骑图标尺寸或格式错误")
    tile = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if tile is None or tile.shape != (kIconSize, kIconSize, 3):
        raise ValueError("坐骑图标损坏")
    return tile


def tileDifference(a, b):
    # 同一图标换格时可能有亚像素偏移，按小块均值比较，保留原图用于预览。
    left, right = (cv2.resize(tile, (8, 8), interpolation=cv2.INTER_AREA) for tile in (a, b))
    return cv2.norm(left, right, cv2.NORM_L1)/left.size


@dataclass
class StatusBar:
    profile: tuple
    boxes: list
    tiles: list

    def match(self, icon):
        """只有唯一明确匹配才算骑乘，近似候选和重复图标均不作判断。"""
        scores = [tileDifference(tile, icon) for tile in self.tiles]
        candidates = [i for i, score in enumerate(scores) if score <= kUncertain]
        if not candidates:
            return False, None
        if len(candidates) == 1 and scores[candidates[0]] <= kMatch:
            return True, self.boxes[candidates[0]]
        return None, None

    def sameIcons(self, other):
        return (other is not None and self.profile == other.profile
                and len(self.tiles) == len(other.tiles)
                and all(tileDifference(a, b) <= kMatch for a, b in zip(self.tiles, other.tiles)))

    def learningCandidate(self, other):
        """仅供学习使用。唯一新增或移除的一格之外，其余图标须依次相同。"""
        if self.profile != other.profile or abs(len(self.tiles)-len(other.tiles)) != 1:
            return None
        short, long = sorted((self, other), key=lambda bar: len(bar.tiles))
        matches = []
        for i, tile in enumerate(long.tiles):
            rest = long.tiles[:i]+long.tiles[i+1:]
            if all(tileDifference(a, b) <= kMatch for a, b in zip(short.tiles, rest)):
                matches.append(tile)
        if len(matches) == 1 and short.match(matches[0])[0] is False:
            return matches[0]
        return None
