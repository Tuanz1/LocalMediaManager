"""路径边界校验：整理/刮削产物必须留在数据源目录内。"""
import os
from pathlib import Path


def within(path, root):
    """path 是否等于或位于 root 之内（解析软链与 .. 后判断）。"""
    if not path or not root:
        return False
    try:
        p = Path(os.path.realpath(str(path)))
        r = Path(os.path.realpath(str(root)))
        return p == r or r in p.parents
    except (OSError, ValueError, TypeError):
        return False
