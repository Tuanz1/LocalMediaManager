"""下载目录条目自动初步分类。

扫描阶段只做「目录结构遍历」（文件名、扩展名计数、体积、季目录、命名特征），
零 Provider 请求。本模块的 ``classify`` 是纯函数：输入一个已收集好的单元字典
（``unit``），输出 ``{media_kind, confidence, reason, children}``，不访问网络、
不写库。

``unit`` 结构（由 ``ingest._build_unit`` 组装）：
    {
        "name": str,             # 顶层条目名
        "video": int,            # 视频文件数
        "audio": int,            # 音频文件数
        "season_dirs": [str],    # 季目录名
        "videos": [str],         # 视频文件绝对路径
        "episodes": int,         # 带 SxxExx 集号的文件数
        "numeric": dict | None,  # _numeric_episode_signals 结果
        "parsed": [(path, info)],  # parse_video_name 结果
        "sizes": {path: int},    # 文件体积
        "durations": {path: float},  # 可选，扫描时为空
    }

media_kind 取值：music / movie / movie_series / tv / mixed / unknown。
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

_MUSIC = "music"
_MOVIE = "movie"
_MOVIE_SERIES = "movie_series"
_TV = "tv"
_MIXED = "mixed"
_UNKNOWN = "unknown"

_LARGE_FILE_BYTES = 1024 * 1024 * 1024  # 1 GB，作为「大文件」的体积代理
_MOVIE_MIN_SECONDS = 60 * 60            # 60 分钟

_YEAR_RE = re.compile(r"(19\d{2}|20\d{2})")
_SERIES_TOKEN_RE = re.compile(r"\b(part|cd|disc)\b", re.I)
_ROMAN_RE = re.compile(r"[ⅠⅡⅢⅣⅤ]")
_TAIL_PART_RE = re.compile(r"(上|下|前篇|后篇|完结篇|终章)$")


def _music(confidence, reason):
    return {"media_kind": _MUSIC, "confidence": confidence, "reason": reason}


def _unknown(confidence, reason):
    return {"media_kind": _UNKNOWN, "confidence": confidence, "reason": reason}


def _has_year(name: str) -> bool:
    return bool(_YEAR_RE.search(Path(name).stem))


def _series_features(parsed):
    """规则 4 的序列特征：part/CD/Disc、上|下、罗马数字、同名不同年份、尾部序号递增。"""
    stems = [Path(path).stem for path, _ in parsed]
    for stem in stems:
        if _SERIES_TOKEN_RE.search(stem) or _ROMAN_RE.search(stem) or _TAIL_PART_RE.search(stem):
            return True
    if _same_title_diff_years(parsed):
        return True
    if _tail_numbers_increasing(stems):
        return True
    return False


def _same_title_diff_years(parsed):
    by_title: dict[str, set] = {}
    for _, info in parsed:
        title = str(info.get("title") or "").strip()
        year = str(info.get("year") or "").strip()
        if not title or not year:
            continue
        by_title.setdefault(title, set()).add(year)
    return any(len(years) >= 2 for years in by_title.values())


def _tail_numbers_increasing(stems):
    nums = []
    for stem in stems:
        m = re.search(r"(\d{1,3})\s*$", stem)
        if m:
            nums.append(int(m.group(1)))
    return len(nums) >= 2 and all(b > a for a, b in zip(nums, nums[1:]))


def _in_season_dir(path: str, season_dirs: set) -> bool:
    return bool(season_dirs & {p.name for p in Path(path).parents})


def _is_standalone_movie(path, info, unit):
    """独立的电影文件：无集号、不在季目录，且带年份或属于大文件。"""
    if int(info.get("episode") or 0) > 0:
        return False
    if _in_season_dir(path, set(unit.get("season_dirs") or [])):
        return False
    name = Path(path).name
    if _has_year(name):
        return True
    if (unit.get("sizes") or {}).get(path, 0) >= _LARGE_FILE_BYTES:
        return True
    if (unit.get("durations") or {}).get(path, 0) >= _MOVIE_MIN_SECONDS:
        return True
    return False


def _mixed_parts(unit, parsed):
    """规则 7：同时存在「季目录/集号」与「带年份的独立大文件」→ 拆分 tv / movie 两部分。"""
    season_dirs = set(unit.get("season_dirs") or [])
    tv, movie = [], []
    for path, info in parsed:
        ep = int(info.get("episode") or 0)
        if ep > 0 or _in_season_dir(path, season_dirs):
            tv.append(path)
        elif _is_standalone_movie(path, info, unit):
            movie.append(path)
    if tv and movie:
        return {"tv": tv, "movie": movie}
    return None


def _common_main_title(parsed):
    titles = [str(i.get("title") or "").strip() for _, i in parsed]
    titles = [t for t in titles if t]
    if not titles:
        return False
    most, count = Counter(titles).most_common(1)[0]
    return count / len(titles) >= 0.7


def _close_durations(unit, parsed):
    durations = unit.get("durations") or {}
    values = [durations.get(path, 0) for path, _ in parsed if durations.get(path, 0) > 0]
    if len(values) < max(2, len(parsed) // 2):
        return False  # 时长数据不足时不猜，交给人工
    values.sort()
    median = values[len(values) // 2]
    if median <= 0:
        return False
    return all(abs(v - median) / median <= 0.25 for v in values)


def classify(unit):
    """按顺序命中即返回。mixed 例外：需在 tv 之前判定，否则「季目录 + 独立电影」的
    混合目录会被 tv 规则提前截胡。"""
    video = int(unit.get("video") or 0)
    audio = int(unit.get("audio") or 0)
    name = str(unit.get("name") or "")
    parsed = list(unit.get("parsed") or [])
    season_dirs = list(unit.get("season_dirs") or [])
    episodes = int(unit.get("episodes") or 0)
    numeric = unit.get("numeric")

    # 规则 1：纯音乐
    if video == 0 and audio > 0:
        return _music(0.95, f"目录内只有音频文件（{audio} 个）")
    if video == 0 and audio == 0:
        return _unknown(0.0, "没有可识别的音视频文件")

    # 音视频混装：按占比分流
    if video > 0 and audio > 0:
        total = video + audio
        if audio / total >= 0.8:
            return _music(0.9, f"音频占比 {audio / total:.0%}，按音乐处理")
        if video / total < 0.8:
            return {"media_kind": _MIXED, "confidence": 0.6,
                    "reason": "音视频混装且比例接近，需人工拆分",
                    "children": [{"media_kind": _TV, "count": video},
                                 {"media_kind": _MUSIC, "count": audio}]}
        # 视频占比 ≥ 80%：继续走视频规则

    # 规则 7（提前）：季目录/集号 + 独立大文件 → 混合内容
    mixed = _mixed_parts(unit, parsed)
    if mixed:
        return {
            "media_kind": _MIXED, "confidence": 0.85,
            "reason": "同时存在剧集与独立电影文件，需拆分处理",
            "children": [
                {"media_kind": _TV, "count": len(mixed["tv"])},
                {"media_kind": _MOVIE, "count": len(mixed["movie"])},
            ],
        }

    # 规则 2：季目录 或 SxxExx ≥ 2
    if season_dirs or episodes >= 2:
        return {"media_kind": _TV, "confidence": 0.95,
                "reason": f"存在季目录（{', '.join(season_dirs[:3])}）" if season_dirs
                else f"{episodes} 个文件带连续集号"}

    # 规则 3：纯数字编号组 ≥ 2
    if numeric and len(numeric.get("numbers") or []) >= 2:
        return {"media_kind": _TV, "confidence": 0.9,
                "reason": f"文件名「{numeric.get('prefix')}」有 "
                          f"{len(numeric['numbers'])} 个连续编号"}

    # 规则 4：视频数 ≤ 6 且命名有序列特征 → 系列电影
    if video <= 6 and _series_features(parsed):
        return {"media_kind": _MOVIE_SERIES, "confidence": 0.8,
                "reason": f"{video} 个视频带系列命名特征，视为系列电影"}

    # 规则 5：视频数 ≥ 12 且无集号
    if video >= 12:
        if _common_main_title(parsed) and _close_durations(unit, parsed):
            return {"media_kind": _TV, "confidence": 0.7,
                    "reason": f"{video} 个视频共享主标题且时长接近，视为节目"}
        return _unknown(0.4, "疑似合集，需人工")

    # 规则 6：7–11 个视频且无集号
    if 7 <= video <= 11:
        return _unknown(0.5, f"{video} 个视频无集号结构，交给人工标记")

    # 单视频：无集号视为电影；文件名带季标记按节目处理
    if video == 1:
        info = parsed[0][1] if parsed else {}
        if int(info.get("season") or 0) > 0:
            return {"media_kind": _TV, "confidence": 0.75,
                    "reason": "文件名带季集标记"}
        return {"media_kind": _MOVIE, "confidence": 0.9,
                "reason": "单个视频且无集号，视为电影"}

    # 规则 8：其余
    return _unknown(0.35, f"{video} 个视频但无集号结构，可能是影片合集，需人工确认")
