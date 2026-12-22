"""回放本地客户区截图。只读图片，只输出识别结果，不初始化输入设备。"""
import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from return_vision import ReturnVision, kDialog, kWhole, Uncertain


def recognize(path):
    image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("无法解码图片")
    view = ReturnVision(image)
    scene, pos = view.position()
    result = dict(地图=scene, 坐标=pos, 尺寸=list(image.shape[1::-1]))
    for name, query in (
        ("坐标栏", view.panel),
        ("寻路", lambda: view.locate("寻路", (0.55, 0, 1, 0.58))),
        ("孟婆", lambda: view.locate("孟婆", kWhole)),
        ("出窍", lambda: view.locate("出窍", kDialog)),
        ("大理选项", lambda: view.locate("大理选项", kDialog, "大理")),
        ("世界地图雪原", lambda: view.worldTarget("雪原")),
        ("世界地图苗人洞", lambda: view.worldTarget("苗人洞")),
    ):
        box = query()
        if box:
            result[name] = vars(box)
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
