"""回放本地客户区截图。只读图片，只输出识别结果，不初始化输入设备。"""
import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from return_vision import ReturnVision, Uncertain
from mount_icon import decodeIcon


def recognize(path, mountOnly=False, mountIcon=None):
    image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("无法解码图片")
    view = ReturnVision(image, mountIcon=mountIcon)
    mount = {True: "骑乘", False: "步行", None: "未确认"}[view.mountState()]
    result = dict(坐骑=mount, 坐骑依据=view.mountReason, 尺寸=list(image.shape[1::-1]))
    if bar := view.statusBar():
        result["状态图标数"] = len(bar.tiles)
    if mountOnly:
        return result
    result.update(自动战斗=view.battleState(), 战斗依据=view.battleReason)
    if view.battleTab:
        result["战斗选项卡"] = vars(view.battleTab)
    elif view.battleButton:
        result["战斗开关"] = vars(view.battleButton)
    elif not view.skillVisible and (icon := view.skillIcon()):
        result["技能图标"] = vars(icon)
    _, pos = view.position()
    result.update(地图=view.mapName, 坐标=pos)
    if menu := view.systemOptions():
        result["系统选项"] = vars(menu)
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
        ("世界地图汗血岭", lambda: view.worldTarget("汗血岭")),
    ):
        box = query()
        if box:
            result[name] = vars(box)
    if view.sceneLayout("汗血岭"):
        result["汗血岭场景图"] = True
        button = view.confirm("汗血岭")
        if button:
            result["汗血岭跨图确认"] = vars(button)
        elif ground := view.sceneTarget("汗血岭"):
            result["汗血岭草地"] = vars(ground)
    result["扩大搜索"] = sorted(view.expanded)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", nargs="+", type=Path, help="完整游戏客户区截图或者截图目录")
    parser.add_argument("--mount-only", action="store_true", help="只检查骑乘状态和判断依据")
    parser.add_argument("--roles", type=Path, help="只读的角色档案文件，需同时指定 --role-id")
    parser.add_argument("--role-id", help="从指定档案中读取该角色已学习的图标")
    args = parser.parse_args()
    icon = None
    if args.roles or args.role_id:
        if not args.roles or not args.role_id:
            parser.error("--roles 和 --role-id 需要一起使用")
        rows = yaml.safe_load(args.roles.read_text(encoding="utf-8"))
        icons = [r.get("mountIcon") for r in rows if r["id"] == args.role_id]
        if len(icons) != 1 or not icons[0]:
            parser.error("未找到唯一的已学习角色")
        icon = decodeIcon(icons[0])
    failed = False
    for item in args.images:
        paths = [item]
        if item.is_dir():
            paths = sorted(p for p in item.iterdir() if p.is_file() and p.suffix.lower() in
                           (".png", ".jpg", ".jpeg", ".webp"))
        if not paths:
            parser.error("截图目录中没有 PNG、JPEG 或 WebP 图片")
        for path in paths:
            start = time.monotonic()
            try:
                result = recognize(path, args.mount_only, icon)
            except (OSError, ValueError, Uncertain, cv2.error) as exc:
                result = {"错误": str(exc)}
                failed = True
            result["文件"] = path.name
            result["耗时毫秒"] = round((time.monotonic()-start)*1000)
            print(json.dumps(result, ensure_ascii=False))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
