"""用本机文件管理器打开媒体目录。

媒体路径只来自本地数据库（扫描入库的节目/电影目录），不接收用户任意输入；
仍校验目录存在且位于已登记的资源目录内，避免误打开无关路径。
"""
import os
import platform
import shutil
import subprocess
from pathlib import Path


class OpenFailed(RuntimeError):
    pass


def _within(path: Path, roots) -> bool:
    try:
        resolved = path.resolve()
        for raw in roots or []:
            root = Path(raw).resolve()
            if resolved == root or root in resolved.parents:
                return True
    except (OSError, ValueError):
        pass
    return False


def open_in_file_manager(folder, allowed_roots=None):
    """在 Finder / 资源管理器 / 文件管理器中打开 folder。"""
    path = Path(folder)
    if not path.is_dir():
        raise OpenFailed(f"目录不存在：{path}")
    if allowed_roots is not None and not _within(path, allowed_roots):
        raise OpenFailed("目录不在已登记的资源目录内")

    system = platform.system()
    try:
        if system == "Darwin":
            if not shutil.which("open"):
                raise OpenFailed("未找到 open 命令")
            proc = subprocess.run(["open", str(path)], capture_output=True, text=True, timeout=15)
        elif system == "Windows":
            os_startfile = getattr(os, "startfile", None)
            if os_startfile:
                os_startfile(str(path))
                return
            exe = shutil.which("explorer.exe") or shutil.which("explorer")
            if not exe:
                raise OpenFailed("未找到资源管理器")
            proc = subprocess.run([exe, str(path)], capture_output=True, text=True, timeout=15)
        elif system == "Linux":
            exe = shutil.which("xdg-open") or shutil.which("gio")
            if not exe:
                raise OpenFailed("未找到 xdg-open / gio")
            args = [exe, "open", str(path)] if exe.endswith("gio") else [exe, str(path)]
            proc = subprocess.run(args, capture_output=True, text=True, timeout=15)
        else:
            raise OpenFailed(f"暂不支持的系统：{system}")
    except subprocess.TimeoutExpired as exc:
        raise OpenFailed("打开文件管理器超时") from exc
    except OSError as exc:
        raise OpenFailed(f"启动文件管理器失败：{exc}") from exc

    if proc.returncode != 0:
        raise OpenFailed((proc.stderr or "").strip() or f"文件管理器退出码 {proc.returncode}")
