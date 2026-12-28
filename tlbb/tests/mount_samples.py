"""供模拟行程使用的已学习档案，完全在内存中生成。"""
import numpy as np

from mount_icon import encodeIcon, kIconSize
from role_config import newRole


def learnedRole(name="角色 1"):
    tile = np.full((kIconSize, kIconSize, 3), (40, 80, 200), np.uint8)
    return dict(newRole(name), mountIcon=encodeIcon(tile))
