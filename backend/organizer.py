"""Filename template rendering and file move planning."""
import os
import re
from pathlib import Path

TOKEN = re.compile(r"\{(\w+)(?::([^{}]+))?\}")
ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _clean(value):
    return ILLEGAL.sub("_", str(value or "")).strip().strip(".")


def _variables(track):
    def number(value):
        match = re.match(r"^(\d+)", str(value or ""))
        return int(match.group(1)) if match else 0

    return {
        "artist": _clean(track.get("artist") or track.get("album_artist") or "未知艺术家"),
        "album_artist": _clean(track.get("album_artist") or track.get("artist") or "未知艺术家"),
        "album": _clean(track.get("album") or "未知专辑"),
        "year": _clean(track.get("year") or "未知年份"),
        "genre": _clean(track.get("genre") or "未知流派"),
        "title": _clean(track.get("title") or Path(track.get("path", "")).stem),
        "track": number(track.get("track")),
        "disc": number(track.get("disc")) or 1,
        "ext": Path(track.get("path", "")).suffix.lower().lstrip("."),
        "format": _clean(track.get("format") or ""),
    }


def render(template, track):
    variables = _variables(track)

    def replace(match):
        key, spec = match.group(1), match.group(2)
        value = variables.get(key, "")
        if spec:
            try:
                return format(value, spec)
            except (ValueError, TypeError):
                return str(value)
        return str(value)

    result = TOKEN.sub(replace, template).strip("/")
    parts = [_clean(part) or "未命名" for part in result.split("/")]
    return "/".join(parts)


def empty_dirs(root, exclude=None, include_tree=True):
    """Find truly empty directories under root (bottom-up, deepest first).

    A directory is considered empty only if it contains no files and no
    non-empty subdirectories. Protected paths (root itself, and any path under
    `exclude`) are never returned. This keeps cover art, nfo files or any other
    user data safe — only空 folders are candidates for cleanup.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        return []
    excluded = [Path(e).resolve() for e in (exclude or []) if e]

    def is_protected(path):
        # 永不删除 root 本身；exclude 路径及其子目录也受保护
        if path == root:
            return True
        return any(path.is_relative_to(e) for e in excluded)

    removed = set()
    candidates = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        current = Path(dirpath).resolve()
        if is_protected(current):
            continue
        # os.walk 已把该目录下所有文件（含隐藏文件）列入 filenames；
        # 已被判定为空的子目录会从待删集合移除，于是父目录可继续向上判定。
        remaining_dirs = [d for d in dirnames if (current / d).resolve() not in removed]
        if not filenames and not remaining_dirs:
            candidates.append(str(current))
            removed.add(current)
    return candidates


def plan(tracks, template, target_root, collision_policy="skip"):
    root = Path(target_root).resolve()
    plans = []
    used = set()
    for track in tracks:
        source = Path(track["path"])
        if not source.exists():
            continue
        relative = render(template, track)
        if not relative:
            continue
        target = (root / (relative + source.suffix.lower())).resolve()
        if root not in target.parents and target != root:
            continue
        identical = target == source.resolve()
        target_key = str(target).lower()
        action = "move"
        reason = ""
        if identical:
            action = "unchanged"
            reason = "已在目标位置"
        elif target.exists() or target_key in used:
            if collision_policy == "overwrite":
                action = "overwrite"
                reason = "目标已存在，将覆盖"
            elif collision_policy == "rename":
                stem, suffix = target.stem, target.suffix
                counter = 1
                while target.exists() or str(target).lower() in used:
                    target = target.with_name(f"{stem} ({counter}){suffix}")
                    counter += 1
                reason = "目标已存在，自动改名为 " + target.name
            else:
                action = "skip"
                reason = "目标已存在，跳过"
        used.add(str(target).lower())
        plans.append({
            "track_id": track["id"],
            "source": str(source),
            "target": str(target),
            "action": action,
            "reason": reason,
            "title": track.get("title", ""),
            "artist": track.get("artist", ""),
        })
    return plans
