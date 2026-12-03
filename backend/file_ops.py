"""批量文件操作的公共实现：移入废纸篓、节流进度、协作式取消、操作记录。

所有批量删除都走这里，避免各模块重复实现「unlink / send2trash / 记日志 /
上报进度」四件事，也避免每个文件都写一次 SQLite 导致任务线程被数据库拖慢。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from send2trash import send2trash

from db import log_operation


class Progress:
    """把进度上报节流到固定间隔，终态强制上报一次。

    ``TaskManager.report`` 每次调用都会写 SQLite；大批量文件逐个上报会把
    I/O 密集的删除任务变成 SQLite 密集任务，这里只保留视觉上必要的频率。
    """

    def __init__(self, report=None, interval: float = 0.12, total: int | None = None):
        self.report = report
        self.interval = interval
        self.total = total
        self.done = 0
        self._last = 0.0
        self._lock = threading.Lock()

    def set_total(self, total: int) -> None:
        self.total = int(total)
        if self.report:
            self.report(total=self.total)

    def publish(self, message: str | None = None, force: bool = False) -> None:
        if not self.report:
            return
        now = time.monotonic()
        with self._lock:
            if not force and now - self._last < self.interval:
                return
            self._last = now
            kwargs = {"done": self.done}
            if self.total is not None:
                kwargs["total"] = self.total
            if message:
                kwargs["message"] = message
        self.report(**kwargs)

    def advance(self, message: str | None = None) -> None:
        with self._lock:
            self.done += 1
        self.publish(message)


def _normalize_paths(paths) -> list[Path]:
    seen: set[str] = set()
    result: list[Path] = []
    for item in paths or []:
        path = Path(item)
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return result


def trash_paths(paths, report=None, cancelled=None, total: int | None = None,
                workers: int = 4, task_id=None, label: str = "移到废纸篓",
                before=None) -> dict:
    """把一批路径移入废纸篓，支持进度、取消、并行与操作记录。

    返回 ``{"deleted", "skipped", "errors"}``；``errors`` 是 ``(path, reason)``
    列表，由调用方决定是忽略还是写进任务结果。
    """
    items = _normalize_paths(paths)
    progress = Progress(report, total=total if total is not None else len(items))
    deleted, skipped, errors = 0, 0, []
    trashed_paths: list[str] = []

    if cancelled and cancelled():
        progress.publish(f"{label}已取消", force=True)
        return {"deleted": 0, "skipped": len(items), "errors": []}

    def do_trash(path: Path):
        if cancelled and cancelled():
            return "cancelled", None
        try:
            if not path.exists():
                return "missing", None
            send2trash(str(path))
            return "ok", None
        except Exception as exc:  # noqa: BLE001 单个文件失败不能中断整批
            return "error", str(exc)

    def commit(path: Path, status: str, reason: str | None) -> None:
        nonlocal deleted, skipped
        if status == "ok":
            deleted += 1
            trashed_paths.append(str(path))
        elif status in ("missing", "cancelled"):
            skipped += 1
        else:
            errors.append((str(path), reason or "未知错误"))
        progress.advance(f"{label} {progress.done}/{progress.total}")

    count = max(1, min(int(workers or 1), len(items) or 1))
    if count == 1 or len(items) <= 1:
        for path in items:
            status, reason = do_trash(path)
            commit(path, status, reason)
    else:
        with ThreadPoolExecutor(max_workers=count, thread_name_prefix="trash") as pool:
            futures = {pool.submit(do_trash, path): path for path in items}
            for future in as_completed(futures):
                path = futures[future]
                try:
                    status, reason = future.result()
                except Exception as exc:  # noqa: BLE001
                    status, reason = "error", str(exc)
                commit(path, status, reason)

    if trashed_paths:
        payload = dict(before or {})
        payload.update({
            "strategy": "trash", "count": len(trashed_paths),
            "paths": trashed_paths[:200],
        })
        log_operation("delete", trashed_paths[0], payload, {}, None, task_id)
    progress.publish(f"{label}完成：{deleted} 项", force=True)
    return {"deleted": deleted, "skipped": skipped, "errors": errors,
            "paths": trashed_paths}
