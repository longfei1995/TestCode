"""每个角色一个可序列化配置；窗口句柄和任务进度只留在内存中。"""
import os
import uuid
from pathlib import Path

import yaml

from auto_key import validateAutoKey
from game_param import getWebConfigDir, kMaps
from mount_icon import decodeIcon
from task_control import Stopped, checkStopped

kActions = ("dismount", "summon")
kKeys = [f"F{i}" for i in range(1, 13)] + list("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
kDefaultAutoKey = dict(sequence="", intervalMs=300)
kDefaultFrameTimeout = 30


def newRole(name="角色 1"):
    return {
        "id": uuid.uuid4().hex, "name": name, "scene": "雪原",
        "x": 107, "y": 109, "interval": 20, "frameTimeout": kDefaultFrameTimeout, "revive": False,
        "autoKey": kDefaultAutoKey.copy(), "mountIcon": None,
        "actions": {
            "dismount": {"key": "F10"},
            "summon": {"enabled": False, "key": "F5"},
        },
    }


def validateRole(data):
    if not isinstance(data, dict):
        raise ValueError("角色档案格式错误")
    name = data.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 24:
        raise ValueError("请输入 1 至 24 个字符的角色名")
    try:
        roleId = uuid.UUID(hex=data.get("id")).hex
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("角色编号无效") from exc
    role = {"name": name.strip(), "id": roleId}
    if data.get("scene") not in kMaps or type(data.get("revive")) is not bool:
        raise ValueError("场景或起身选项无效")
    role.update(scene=data["scene"], revive=data["revive"])
    for key, low, high in (("x", 0, 999), ("y", 0, 999), ("interval", 1, 3600)):
        value = data.get(key)
        if type(value) is not int or not low <= value <= high:
            name = "检查间隔" if key == "interval" else key
            raise ValueError(f"{name} 必须是 {low} 到 {high} 之间的整数")
        role[key] = value
    timeout = data.get("frameTimeout", kDefaultFrameTimeout)
    if type(timeout) is not int or not 1 <= timeout <= 60:
        raise ValueError("识别时限必须是 1 到 60 之间的整数（秒）")
    role["frameTimeout"] = timeout
    role["autoKey"] = validateAutoKey(data.get("autoKey", kDefaultAutoKey))
    role["mountIcon"] = data.get("mountIcon")
    if role["mountIcon"] is not None:
        decodeIcon(role["mountIcon"])
    role["actions"] = {}
    actions = data.get("actions")
    if not isinstance(actions, dict):
        raise ValueError("到点动作配置无效")
    for action in kActions:
        item = actions.get(action)
        if not isinstance(item, dict) or item.get("key") not in kKeys:
            raise ValueError("请检查到点按键，仅支持 F1–F12、字母或数字")
        # 仅保留上下马和召宠键位，忽略旧档案中的开战键。
        role["actions"][action] = dict(key=item["key"])
        if action == "summon":
            if type(item.get("enabled")) is not bool:
                raise ValueError("请检查召唤宠物开关")
            role["actions"][action]["enabled"] = item["enabled"]
    return role


class RoleStore:
    def __init__(self, folder=None):
        self.path = Path(folder or getWebConfigDir()) / "roles.yaml"
        self.roles = {}
        if self.path.exists():
            with self.path.open(encoding="utf-8") as f:
                rows = yaml.safe_load(f)
            if not isinstance(rows, list):
                raise ValueError("角色配置文件损坏，已停止加载以保留原文件")
            for row in rows:
                role = validateRole(row)
                if role["id"] in self.roles:
                    raise ValueError("档案中有重复的角色编号")
                self.roles[role["id"]] = role
        if not self.roles:
            role = newRole()
            self.roles[role["id"]] = role

    def save(self, data, stop=None):
        role = validateRole(data)
        self.write({**self.roles, role["id"]: role}, stop)
        return role

    def remove(self, roleId):
        if len(self.roles) <= 1:
            raise ValueError("至少保留一个角色")
        self.write({key: row for key, row in self.roles.items() if key != roleId})

    def write(self, rows, stop=None):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        try:
            temp.write_text(yaml.safe_dump(list(rows.values()), allow_unicode=True, sort_keys=False),
                            encoding="utf-8")
            checkStopped(stop)
            os.replace(temp, self.path)
        except Stopped:
            temp.unlink(missing_ok=True)
            raise
        self.roles = rows
