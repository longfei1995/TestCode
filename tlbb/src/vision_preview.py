"""仅给本地 Web 界面生成标注图，不激活窗口、不保存图片文件。"""
import base64
from datetime import datetime

import cv2

from return_vision import Box, ReturnVision, Uncertain


def render(view, failure=False):
    image = view.image.copy()
    red = (55, 60, 240)
    for name, box, wide in view.searches:
        color = (0, 200, 255) if wide else (255, 155, 45)
        cv2.rectangle(image, box.point(0, 0), box.point(1, 1), color, 1)
    for name, box in view.hits.items():
        cv2.rectangle(image, box.point(0, 0), box.point(1, 1), (98, 244, 92), 2)
        if name not in ("地图", "坐标", "对话标题", "坐骑状态", "技能标题", "战斗提示", "系统选项"):
            cv2.circle(image, box.point(), 3, red, -1)
    if failure and view.focus:
        box = view.focus
        cv2.rectangle(image, box.point(0, 0), box.point(1, 1), red, 2)
        pad = 30
        crop = view.clip(Box(box.x-pad, box.y-pad, box.w+2*pad, box.h+2*pad))
        image = image[crop.y:crop.y+crop.h, crop.x:crop.x+crop.w]
    return image


def encodePreview(image, text, detail):
    h, w = image.shape[:2]
    scale = min(1, 1450/w, 1000/h)
    if scale < 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ok, jpg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 93])
    if not ok:
        raise ValueError("无法生成预览")
    return dict(src="data:image/jpeg;base64," + base64.b64encode(jpg).decode(),
                text=text, detail=detail)


def previewShot(shot, mountIcon=None):
    view = ReturnVision(shot.image, mountIcon=mountIcon)
    scene, pos = view.position()
    if scene == "地府":
        mount = "地府不可骑乘"
        view.mountReason = "地府跳过坐骑识别"
    else:
        mount = {True: "骑乘", False: "步行", None: "坐骑未确认"}[view.mountState()]
        if mountIcon is None:
            mount = "坐骑未学习"
        if bar := view.statusBar():
            mount += f" · {len(bar.tiles)} 个状态图标"
    battle = view.battleState()
    text = f"{view.mapName or '地图未确认'} · {pos or '坐标未确认'} · {mount} · 自动战斗{battle}"
    try:
        if not view.skillVisible and battle not in ("受限", "冲突"):
            text += " · " + ("找到技能图标" if view.skillIcon() else "技能图标未确认")
        if view.systemOptions():
            text += " · 系统选项已打开"
        panel = view.panel()
        if panel:
            info = "寻路已展开 · X、Y 输入框与移动按钮已确认"
            if scene == "地府":
                info += " · " + ("找到孟婆" if view.npc() else "首屏未找到孟婆")
        elif view.entry():
            info = "找到寻路入口 · 未见完整坐标栏"
        else:
            info = "寻路入口与坐标栏未确认"
    except Uncertain as exc:
        info = str(exc)
    detail = f"{shot.source} · {view.w}×{view.h} · {view.mountReason} · {view.battleReason} · {info}"
    return encodePreview(render(view), text, detail)


def failurePreview(io, step, reason):
    view = io.view
    if not view or not view.focus or not view.focus.w or not view.focus.h:
        return None
    when = datetime.now().strftime("%H:%M:%S")
    expanded = " · 已扩大搜索" if view.expanded else ""
    return encodePreview(render(view, True), f"{when} · {step}",
                         f"{io.shot.source}{expanded} · {reason}")
