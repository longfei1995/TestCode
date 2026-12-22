"""回放本地客户区截图。只读图片，只输出识别结果，不初始化输入设备。"""
import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from return_vision import ReturnVision, Uncertain


def recognize(path):
    image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("无法解码图片")
    view = ReturnVision(image)
    _, pos = view.position()
    mount = {True: "骑乘", False: "步行", None: "未确认"}[view.mountState()]
    result = dict(地图=view.mapName, 坐标=pos, 坐骑=mount, 尺寸=list(image.shape[1::-1]))
    panel = view.panel()
    if panel:
        result["坐标栏"] = {k: vars(v) for k, v in vars(panel).items()}
    for name, query in (
        ("寻路", view.entry),
        ("孟婆", view.npc),
        ("出窍", view.revive),
        ("大理选项", view.dali),
        ("世界地图雪原", lambda: view.worldTarget("雪原")),
        ("世界地图苗人洞", lambda: view.worldTarget("苗人洞")),
    ):
        box = query()
        if box:
            result[name] = vars(box)
    result["扩大搜索"] = sorted(view.expanded)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", nargs="+", type=Path, help="完整游戏客户区截图或者截图目录")
    failed = False
    for item in parser.parse_args().images:
        paths = sorted(item.glob("*.png")) if item.is_dir() else [item]
        if not paths:
            parser.error("截图目录中没有 PNG 图片")
        for path in paths:
            start = time.monotonic()
            try:
                result = recognize(path)
            except (OSError, ValueError, Uncertain, cv2.error) as exc:
                result = {"错误": str(exc)}
                failed = True
            result["文件"] = path.name
            result["耗时毫秒"] = round((time.monotonic()-start)*1000)
            print(json.dumps(result, ensure_ascii=False))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
