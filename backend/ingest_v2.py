"""下载整理 v2：以人工判断为主的整理引擎。

和 v1 的区别：
- 电影先探测目录里所有视频，给出「同一部多版本 / 系列合集」的判定证据，
  由人点选后再决定主版本与其余版本的去向（保留 / 并入其他版本 / 删除）。
- 节目拆成 认剧 → 对季 → 选源 → 对集 四步：季组、来源、逐集推荐都在这里算，
  用户只需要改他不认可的格子。
- 所有判断结果落在 intake_items.plan_json，关掉页面再进来可以从原步骤继续。

本模块只负责「算」和「执行」；不做分类（沿用 ingest.classify_unit）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from config import VIDEO_EXTENSIONS, is_junk_file_name
from db import connect
from file_ops import Progress, trash_paths
from ingest import (
    _natural_key, _numeric_episode_signals, _register_intake_media, diff_provider,
)
import media_roots
from services import get_settings
from video_scanner import _dir_episode_info, parse_tv_path, parse_video_name, probe_video

SIDECAR_SUFFIXES = (".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup",
                    ".nfo", ".jpg", ".jpeg", ".png", ".webp", ".lrc")
_SUBTITLE_SUFFIXES = (".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup")
# 「外挂字幕 千夏」「Subs」「简繁字幕」这类子目录：字幕单独放一层很常见
_SUB_DIR_HINT = re.compile(r"字幕|subs?|subtitles?|外挂", re.I)
# `字幕.ass` / `subtitle.chs.srt`：单片电影目录里的通用字幕文件名
_GENERIC_SUB_STEM = re.compile(
    r"^(?:字幕|字幕文件|中字|中文|简中|繁中|简体|繁体|chs|cht|sc|tc|zh|chinese|eng|english|"
    r"subtitles?|subs?)(?:[._\-\s].*)?$", re.I)

_RES_SCORE = {"2160p": 40, "1440p": 34, "1080p": 30, "720p": 18, "576p": 12, "480p": 8}
_AUDIO_SCORE = (
    ("truehd", 13), ("atmos", 13), ("dts-hd", 12), ("dts", 10),
    ("eac3", 8), ("ddp", 8), ("ac3", 6), ("flac", 6), ("aac", 5), ("opus", 4),
)
_HDR_SCORE = (("dolby vision", 15), ("dovi", 15), ("hdr10+", 14), ("hdr", 12))

# ffprobe 一个 4K 文件要 1–3 秒，矩阵里同一文件会被重复问很多次，按 mtime 缓存。
_PROBE_CACHE: dict[tuple[str, float], dict] = {}
# 同一个文件在探测 / 组计划 / 删除清单里会被 stat 多次；网盘挂载时每次 stat
# 都是一次远端往返，所以整轮扫描共享一份 (size, mtime)。
_STAT_CACHE: dict[str, tuple[int, float]] = {}
# 字幕/NFO 附带计划原先对每个视频重复 iterdir 同一目录；改为一次 scandir 复用。
_DIR_ENTRIES: dict[str, tuple[tuple[str, bool, str], ...]] = {}


def _stat(path: Path) -> tuple[int, float]:
    key = str(path)
    cached = _STAT_CACHE.get(key)
    if cached is None:
        try:
            st = path.stat()
            cached = (st.st_size, st.st_mtime)
        except OSError:
            cached = (0, 0.0)
        if len(_STAT_CACHE) > 8000:
            _STAT_CACHE.clear()
        _STAT_CACHE[key] = cached
    return cached


def _clear_scan_caches() -> None:
    _DIR_ENTRIES.clear()


def _dir_entries(path: Path) -> tuple[tuple[str, bool, str], ...]:
    key = str(path)
    cached = _DIR_ENTRIES.get(key)
    if cached is None:
        try:
            with os.scandir(path) as it:
                cached = tuple(
                    (entry.name, entry.is_file(), Path(entry.name).suffix.lower())
                    for entry in it if not is_junk_file_name(entry.name)
                )
        except OSError:
            cached = ()
        _DIR_ENTRIES[key] = cached
    return cached


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 探测

def _probe(path: Path) -> dict:
    size, mtime = _stat(path)
    if not mtime:
        return {}
    key = (str(path), mtime)
    if key in _PROBE_CACHE:
        return _PROBE_CACHE[key]
    try:
        data = probe_video(str(path)) or {}
    except Exception:  # noqa: BLE001 探测失败不该让整个页面 500
        data = {}
    _PROBE_CACHE[key] = data
    if len(_PROBE_CACHE) > 4000:
        _PROBE_CACHE.clear()
    return data


def quality_score(probe: dict) -> int:
    """100 制质量分：分辨率 40 + HDR 15 + 码率 20 + 音轨 13 + 位深 6 + 内置字幕 6。"""
    if not probe:
        return 0
    score = _RES_SCORE.get(str(probe.get("resolution") or ""), 4)
    hdr_text = str(probe.get("hdr") or "").lower()
    for token, points in _HDR_SCORE:
        if token in hdr_text:
            score += points
            break
    bitrate = int(probe.get("bitrate") or 0)
    if bitrate >= 30_000_000:
        score += 20
    elif bitrate >= 18_000_000:
        score += 17
    elif bitrate >= 10_000_000:
        score += 14
    elif bitrate >= 6_000_000:
        score += 10
    elif bitrate >= 3_000_000:
        score += 6
    elif bitrate > 0:
        score += 3
    audio = str(probe.get("audio_codec") or "").lower()
    for token, points in _AUDIO_SCORE:
        if token in audio:
            score += points
            break
    if int(probe.get("bit_depth") or 0) >= 10:
        score += 6
    if int(probe.get("stream_subtitle_count") or 0) > 0:
        score += 6
    return min(100, score)


def _video_row(path: Path, root: Path, with_probe: bool = True) -> dict:
    probe = _probe(path) if with_probe else {}
    size, _ = _stat(path)
    try:
        rel = str(path.relative_to(root))
    except ValueError:
        rel = path.name
    return {
        "path": str(path),
        "rel": rel,
        "file": path.name,
        "dir": str(path.parent),
        "size": size,
        "probed": bool(probe),
        "resolution": str(probe.get("resolution") or ""),
        "codec": str(probe.get("codec") or ""),
        "hdr": str(probe.get("hdr") or ""),
        "bitrate": int(probe.get("bitrate") or 0),
        "duration": float(probe.get("duration") or 0),
        "audio_codec": str(probe.get("audio_codec") or ""),
        "audio_channels": str(probe.get("audio_channels") or ""),
        "bit_depth": int(probe.get("bit_depth") or 0),
        "subtitle_count": int(probe.get("stream_subtitle_count") or 0),
        "score": quality_score(probe),
    }


def _enrich_row(row: dict) -> dict:
    """补探测：单季单源时先跳过 ffprobe，等确认这一季确实需要比质量再补。"""
    if row.get("probed"):
        return row
    probe = _probe(Path(row["path"]))
    row.update({
        "probed": bool(probe),
        "resolution": str(probe.get("resolution") or ""),
        "codec": str(probe.get("codec") or ""),
        "hdr": str(probe.get("hdr") or ""),
        "bitrate": int(probe.get("bitrate") or 0),
        "duration": float(probe.get("duration") or 0),
        "audio_codec": str(probe.get("audio_codec") or ""),
        "audio_channels": str(probe.get("audio_channels") or ""),
        "bit_depth": int(probe.get("bit_depth") or 0),
        "subtitle_count": int(probe.get("stream_subtitle_count") or 0),
        "score": quality_score(probe),
    })
    return row


def _walk_videos(root: Path, limit: int = 3000) -> list[Path]:
    if root.is_file():
        return [root] if root.suffix.lower() in VIDEO_EXTENSIONS else []
    found: list[Path] = []
    suffixes = tuple(VIDEO_EXTENSIONS)
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        # 先处理文件再入栈目录，保证达到 limit 时顺序与旧的 os.walk 基本一致。
        for entry in entries:
            if not entry.is_file() or is_junk_file_name(entry.name):
                continue
            if not entry.name.lower().endswith(suffixes):
                continue
            path = Path(entry.path)
            try:
                st = entry.stat()
                _STAT_CACHE[str(path)] = (st.st_size, st.st_mtime)
            except OSError:
                _STAT_CACHE[str(path)] = (0, 0.0)
            found.append(path)
            if len(found) >= limit:
                return found
        for entry in reversed(entries):
            if entry.is_dir() and not is_junk_file_name(entry.name):
                stack.append(Path(entry.path))
    return found


# ---------------------------------------------------------------- 条目

def search_titles(query: str, kind: str = "tv", year: str = "") -> dict:
    """按任意搜索词在 TMDB 找候选（认剧/认片第一步用，不依赖媒体库条目）。"""
    import video_scrape
    from video_providers import active_provider

    settings = get_settings()
    provider = active_provider(settings)
    if not provider:
        raise RuntimeError("没有可用的影视刮削源（请先在设置里配置 TMDB Key）")
    query = str(query or "").strip()
    if not query:
        raise ValueError("请输入要搜索的标题")
    local = {
        "query": query, "clean_title": query, "year": str(year or ""),
        "media_type": kind, "tmdb_language": settings.get("tmdb_language"),
    }
    used = query
    candidates = []
    for variant in video_scrape.search_query_variants(local):
        used = variant
        candidates = provider.search(variant, kind, limit=12)
        if candidates:
            break
    ranked = video_scrape.ranked_candidates(local, candidates)[:8]
    return {
        "query": used,
        "provider": getattr(provider, "name", ""),
        "candidates": [{
            "id": str(c.get("external_id") or c.get("id") or ""),
            "title": c.get("title") or "",
            "year": str(c.get("year") or ""),
            "score": c.get("score") or 0,
            "poster": c.get("poster_url") or c.get("poster_path") or "",
            "overview": (c.get("overview") or "")[:180],
            "seasons": c.get("season_count") or c.get("number_of_seasons") or 0,
        } for c in ranked],
    }


def season_episode_counts(tmdb_id: str) -> dict:
    """TMDB 每季的官方集数，用来判断「本地这一季到底缺不缺集」。

    只有单源的季没有质量可比，唯一需要确认的就是完整性，所以这里单独开个
    轻接口（detail 有缓存，重复调用很快），不把整份 detail 塞给前端。
    """
    from video_providers import active_provider

    tmdb_id = str(tmdb_id or "").strip()
    if not tmdb_id:
        return {"seasons": {}}
    provider = active_provider(get_settings())
    if not provider:
        raise RuntimeError("没有可用的影视刮削源（请先在设置里配置 TMDB Key）")
    # TMDB 提供轻量季集摘要：冷缓存时不必为了一个 episode_count 拉完整详情。
    if hasattr(provider, "season_counts"):
        detail = provider.season_counts(tmdb_id) or {}
    else:
        detail = provider.detail(tmdb_id, "tv") or {}
    seasons = {}
    for season in detail.get("seasons") or []:
        try:
            number = int(season.get("season_number"))
        except (TypeError, ValueError):
            continue
        count = int(season.get("episode_count") or 0) or len(season.get("episodes") or [])
        seasons[number] = {
            "episodes": count,
            "name": str(season.get("name") or ""),
        }
    return {"tmdb_id": tmdb_id, "title": detail.get("title") or "", "seasons": seasons}


def _item(item_id: int) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise ValueError("条目不存在")
    data = dict(row)
    for key in ("candidate_json", "choice_json", "plan_json"):
        try:
            data[key.replace("_json", "")] = json.loads(data.get(key) or ("[]" if key == "candidate_json" else "{}"))
        except ValueError:
            data[key.replace("_json", "")] = [] if key == "candidate_json" else {}
    data.pop("candidate_json", None)
    data.pop("choice_json", None)
    data.pop("plan_json", None)
    return data


_CN_NUM = "零一二三四五六七八九十百千两廿卅"

_HINT_NOISE = re.compile(
    r"("
    rf"全\s*[\d{_CN_NUM}]+\s*[季集部]"          # 全三季 / 全24集 / 全两季
    rf"|\d{{1,4}}\s*周年(?:纪念)?|[{_CN_NUM}]{{1,3}}\s*周年(?:纪念)?"
    r"|(?:完整|典藏|收藏|豪华|特别|纪念)版|合集|全集|季全集|影版|剧版|动画版"
    rf"|\d{{1,3}}\s*[~～\-–—至到]\s*\d{{1,3}}\s*[季集]"   # 1~3季 / 1-3集（范围要整体吃掉）
    rf"|第\s*\d{{1,3}}\s*[~～\-–—至到]\s*第?\s*\d{{1,3}}\s*季"
    r"|S\d{1,2}\s*[-~～]\s*S\d{1,2}"                      # S01-S03
    rf"|第\s*[\d{_CN_NUM}]+\s*季"                        # 第2季 / 第二季
    rf"|\d{{1,2}}\s*季"                                    # 残留的「3季」
    r"|\d{1,3}\s*[-–~]\s*\d{1,3}(?=\s|$)"      # 残留的集数范围：1-10
    r"|(?<=\s)\d{1,3}\s+\d{1,3}(?=\s|$)"        # 清洗掉短横后剩下的：1 10
    r"|内封[^\s]*|简繁[^\s]*|双语|特效字幕|中字"
    r"|\d{3,4}[pP]|[48][kK]|蓝光|原盘|REMUX|Blu-?Ray|WEB-?DL|HEVC|x26[45]"
    r"|(?<![A-Za-z])BOX(?![A-Za-z])|(?<![A-Za-z])TV(?![A-Za-z])|(?<![A-Za-z])SP(?![A-Za-z])"
    r"|特典|特番"
    r")",
    re.I)

_BRACKET_PAIRS = [
    (re.compile(r"[【\[［「『][^】\]］」』]*[】\]］」』]"), " "),
    (re.compile(r"[（(][^）)]*[）)]"), " "),
]
# 落单的半边括号（目录名被截断、或多套括号嵌套失配时会留下）
_LOOSE_BRACKET = re.compile(r"[\[\]【】［］（）()「」『』《》]")
_SEPARATORS = re.compile(r"[.．_]+|[+＋]+|[-—–]{2,}|\s+[-—–]+\s+|\s*[|｜]\s*")
_EDGE_JUNK = " -—–·、,，.．+＋]】］」』)》"
# 「T-凸变英雄X」「H 黑礁」这种前缀字母是下载目录的临时标记，不是片名的一部分
_LEADING_TAG = re.compile(r"^[A-Za-z]{1,2}[\s\-–—_.·]+(?=.)")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def _strip_leading_tag(value: str) -> str:
    match = _LEADING_TAG.match(value)
    if not match:
        return value
    rest = value[match.end():]
    cjk = len(_CJK.findall(rest))
    # 只剩两三个汉字时可能是片名本身（「K 侦探」），保守不动
    if cjk >= 3 or (cjk == 0 and len(rest) >= 4):
        return rest
    return value


@lru_cache(maxsize=8192)
def _clean_hint(text: str) -> str:
    """把目录名清洗成能直接丢给 TMDB 的搜索词。

    目标只是「别把全三季、4K修复、内封中字这类东西塞进搜索框」，
    过度清洗会把片名本身吃掉，所以只做黑名单 + 结构清理，不做分词猜测。
    """
    raw = str(text or "")
    value = raw
    for pattern, repl in _BRACKET_PAIRS:
        value = pattern.sub(repl, value)
    value = _LOOSE_BRACKET.sub(" ", value)
    value = value.replace("／", "/")
    value = _HINT_NOISE.sub(" ", value)
    value = _SEPARATORS.sub(" ", value)
    value = re.sub(r"\s{2,}", " ", value)
    value = value.strip(_EDGE_JUNK)
    value = _strip_leading_tag(value).strip(_EDGE_JUNK)
    # 洗空了（整个目录名都是噪声）就退回原文，让用户自己改，别给他一个空搜索框。
    return value.strip() or raw.strip()


@lru_cache(maxsize=8192)
def _flat(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text or "")).lower()


def _title_matches(title: str, name: str) -> bool:
    """判断一个标题和目录名是不是同一部片（互相包含，或有连续 2 字重叠）。"""
    a, b = _flat(title), _flat(_clean_hint(name) or name)
    if not a or not b:
        return False
    if a in b or b in a:
        return True
    b_bigrams = {b[i:i + 2] for i in range(len(b) - 1)}
    return any(a[i:i + 2] in b_bigrams for i in range(len(a) - 1))


def _pick_hint_title(item: dict) -> str:
    """选一个「能拿去搜 TMDB」的原始标题。

    历史数据里的 clean_title / choice 有可能是上一轮自动匹配写坏的（比如把
    「空之境界」匹配成「变形金刚：起源」），所以人工确认过的直接用，机器猜的
    必须和目录名对得上才采信，否则以目录名为准。
    """
    name = str(item.get("name") or "")
    choice = item.get("choice") or {}
    if choice.get("title") and (choice.get("source") == "manual" or _title_matches(choice["title"], name)):
        return str(choice["title"])
    clean = str(item.get("clean_title") or "").strip()
    if clean and _title_matches(clean, name):
        return clean
    return name or clean or str(item.get("title_guess") or "")


def _tmdb_hint(item: dict) -> dict:
    choice = item.get("choice") or {}
    candidates = item.get("candidates") or []
    best = candidates[0] if candidates else {}
    hint_title = _pick_hint_title(item)
    # 只有「人工确认过」的标题才原样保留（source=manual 由 save_plan 写入）
    manual = str(choice.get("source") or "") == "manual"
    trust_choice = manual or (bool(choice.get("title")) and _title_matches(choice["title"], str(item.get("name") or "")))
    year = str((choice.get("year") if trust_choice else "") or item.get("year") or "")
    if not year:
        # 目录名里的年份（如「七魂龙神丸.2020」）即使标题被洗干净了也该留着做消歧
        found = re.search(r"(?:^|[^\d])((?:19|20)\d{2})(?:[^\d]|$)", str(item.get("name") or ""))
        year = found.group(1) if found else ""
    # 只有信任的 choice 才带 id；注意不能直接 str(None)，会得到 "None" 这种脏字符串
    chosen_id = (choice.get("id") or choice.get("tmdb_id")) if trust_choice else ""
    return {
        "tmdb_id": str(chosen_id or best.get("id") or ""),
        # 已经人工确认过的标题保持原样；机器猜的要先洗掉「全三季」「内封中字」这类噪声。
        "title": hint_title if manual else _clean_hint(hint_title),
        "raw_title": str(item.get("name") or hint_title),
        "year": year,
        # 海报/简介同样只在 choice 可信时才用，否则会挂上一部完全不相干的片子的封面
        "poster": str((choice.get("poster") if trust_choice else "") or best.get("poster") or ""),
        "overview": str((choice.get("overview") if trust_choice else "") or best.get("overview") or ""),
    }


# ---------------------------------------------------------------- 电影

_QUALITY_TAG = re.compile(r"\b(2160p|1080p|720p|480p)\b", re.I)


def _quality_tag(row: dict) -> str:
    res = row.get("resolution") or ""
    if res:
        return res
    match = _QUALITY_TAG.search(row.get("file") or "")
    return match.group(1).lower() if match else ""


# 「S01E02」「第 8 话」「01集」这类标记出现在文件名里，说明这条其实是剧集。
_EP_MARK = re.compile(
    r"(?:[Ss]\d{1,2}[Ee]\d{1,3}|第\s*\d{1,4}\s*[话話集回]|(?<![0-9])\d{1,4}\s*[话話集](?![0-9]))")


def inspect_movie(item_id: int) -> dict:
    """探测电影条目的所有视频，判定「同一部多版本」还是「系列合集」。"""
    item = _item(item_id)
    root = Path(item["path"])
    videos = _walk_videos(root)
    rows = [_video_row(v, root if root.is_dir() else root.parent) for v in videos]
    rows.sort(key=lambda r: r["score"], reverse=True)
    durations = [r["duration"] for r in rows if r["duration"] > 0]
    spread = (max(durations) - min(durations)) / max(durations) if len(durations) > 1 else 0

    # 同一部：时长接近 + 标题主干一致（去掉分辨率/编码等噪声后比较）
    def core(name: str) -> str:
        text = _cached_parse_video_name(name).get("title") or Path(name).stem
        return re.sub(r"[\s._\-]*(2160p|1080p|720p|uhd|bluray|remux|web[-.]?dl|x265|x264|hevc)\b.*", "", text, flags=re.I).strip().lower()

    cores = {core(r["file"]) for r in rows}
    same_movie = len(rows) > 1 and (spread < 0.06 or len(cores) == 1)

    # 明明是一整季剧集（S01E02.mkv 这种），却被判成电影时，
    # 电影工作台里根本没有「按节目整理」的入口，用户就卡住了。
    ep_hits = [r for r in rows if _EP_MARK.search(r["file"])]
    suggest_kind = ""
    suggest_reason = ""
    if len(rows) >= 3 and len(ep_hits) >= max(3, int(len(rows) * 0.6)):
        suggest_kind = "tv"
        suggest_reason = f"{len(ep_hits)}/{len(rows)} 个文件名带集号（如 {ep_hits[0]['file']}）"
    else:
        # 「Fate／Zero 1..25」这种只有尾号不同的名称列表，同样先按节目处理。
        # 门槛放到 5 集，避免「钢铁侠 1-3」这类电影三部曲被误报。
        numeric = _numeric_episode_signals([r["path"] for r in rows])
        if numeric and len(numeric["numbers"]) >= max(5, int(len(rows) * 0.6)):
            suggest_kind = "tv"
            suggest_reason = (f"{len(numeric['numbers'])} 个文件是「{numeric['prefix']} + 集号」"
                              f"连续编号（{numeric['numbers'][0]}-{numeric['numbers'][-1]}）")

    evidence = []
    if len(rows) == 1:
        evidence.append("目录内只有 1 个视频文件")
    else:
        if len(cores) == 1:
            evidence.append(f"{len(rows)} 个文件标题主干相同")
        else:
            shown = sorted(cores)[:2]
            more = f" 等 {len(cores)} 种" if len(cores) > 2 else ""
            evidence.append("标题主干：" + "、".join(c[:18] for c in shown) + more)
        if durations:
            evidence.append(f"时长 {min(durations)/60:.0f}–{max(durations)/60:.0f} 分钟，差异 {spread*100:.1f}%")
        tags = [t for t in (_quality_tag(r) for r in rows) if t]
        if tags:
            evidence.append("画质档位：" + "、".join(dict.fromkeys(tags)))
        if item.get("parent_id"):
            evidence.append("从多视频合集里拆出的单部电影")
    if suggest_kind:
        evidence.append(suggest_reason)

    return {
        "item_id": item_id,
        "kind": "movie",
        "name": item["name"],
        "path": item["path"],
        "size": item["size"],
        "hint": _tmdb_hint(item),
        "videos": rows,
        "mode": "versions" if same_movie else ("collection" if len(rows) > 1 else "single"),
        "confidence": 0.9 if same_movie else (0.55 if len(rows) > 1 else 0.95),
        "evidence": evidence,
        "suggest_kind": suggest_kind,
        "suggest_reason": suggest_reason,
        "duration_spread": round(spread, 4),
        "stage": item.get("stage") or "",
        "plan": item.get("plan") or {},
    }


_LEADING_ORDINAL = re.compile(r"^\s*\d{1,2}\s*(?:[.、,，\-–—_]+\s*|\s+)(?=\S)")


def _clean_folder_title(name: str) -> str:
    """「1 俯瞰风景」「10 未来福音」→ 去掉序号后的片名。"""
    value = re.sub(r"\s+", " ", str(name or "")).strip()
    value = _LEADING_ORDINAL.sub("", value).strip()
    return value if len(value) >= 2 else ""


def collection_rows(item_id: int) -> dict:
    """系列合集拆出来的子条目列表：每部影片一行，带片名/年份/视频数。

    拆分后父条目不再出现在待办里，用户从这份清单逐条改名、刮削、迁移。
    """
    item = _item(item_id)
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM intake_items WHERE parent_id=? ORDER BY id", (item_id,)).fetchall()
    children = []
    for row in rows:
        child = dict(row)
        root = Path(child["path"])
        videos = _walk_videos(root)
        vrows = [_video_row(v, root if root.is_dir() else root.parent, with_probe=False)
                 for v in videos]
        vrows.sort(key=lambda r: r["score"], reverse=True)
        title = child.get("title_guess") or child.get("clean_title") or ""
        year = child.get("year") or ""
        # 合集里「一部片一个子文件夹」时，文件夹名才是干净片名：
        # 旧拆分数据把「劇場版 … 1920x1080 AVC…」整串当片名，年份还取成了 1920。
        if not child.get("manual_title"):
            if root.is_dir():
                folder = _clean_folder_title(root.name)
            else:
                # 单片直接是一个文件：用它在合集里的子文件夹名（不是合集根目录）
                parent = root.parent
                folder = ("" if str(parent) == str(Path(item["path"]))
                          else _clean_folder_title(parent.name))
            if folder:
                title = folder
                year = ""
        children.append({
            "id": child["id"],
            "name": child["name"],
            "path": child["path"],
            "title": title,
            "year": year,
            "status": child.get("status") or "pending",
            "video_count": len(vrows),
            "videos": vrows,
            "hint": _tmdb_hint(child),
            "plan": child.get("plan") or {},
        })
    # 「1 俯瞰风景」……「10 未来福音」按数字顺序，而不是 1,10,2
    children.sort(key=lambda c: _natural_key(c["name"]))
    return {
        "item_id": item_id,
        "name": item["name"],
        "path": item["path"],
        "count": len(children),
        "done": sum(1 for c in children if c["status"] == "moved"),
        "children": children,
    }


# ---------------------------------------------------------------- 节目

_LANG_DIR = re.compile(
    r"^(?:国语|粤语|日语|英语|中配|日配|国配|台配|双语|中文|简繁|繁体|简体|内封|内嵌|外挂)"
    r"(?:版|配音|字幕|音轨|音声)?$")

# 「信蜂」「信蜂 REVERSE」这种目录里没写季号，但两个目录各是一季。
# 只有出现多组且明确带续作标记时才推断为第 2 季，避免误伤普通剧集。
_SEQUEL_MARK = re.compile(
    r"\bREVERSE\b|\bII\b|Ⅱ|第二季|第2季|Season\s*2|\bS2\b|续集|续篇|第二部", re.I)


def _group_season_hint(label: str, fallback: int, multi_group: bool) -> int:
    if multi_group and _SEQUEL_MARK.search(label or "") and fallback in (0, 1):
        return 2
    return fallback or 0


_EP_TITLE_NOISE = re.compile(
    r"^(?:\d{3,4}[pP]\+?|WEB-?DL|Blu-?Ray|BDRip|HEVC|H\.?26[45]|x26[45]|AAC|HDR(?:10)?|10bit|"
    r"高清|超清|蓝光|原盘|REMUX|完整版)$", re.I)

# 中文资源站的文件名常把「_高清 1080P+」拼在标题后面。parse 之后会变成
# 「我出发啦! 高清 +」，如果原样写进新文件名就完全不合 Emby 规范。
# 这里只从**尾部**反复剥掉画质/编码词，不动标题中间的字。
_EP_TAIL_NOISE = re.compile(
    r"(?:[\s._\-—·,，]*(?:[（(]?(?:"
    r"\d{3,4}[pP]\+?|[48][kK]\+?|高清|超清|蓝光|原盘|REMUX|HDR(?:10)?|杜比视界|"
    r"WEB-?DL|WEBRip|Blu-?Ray|BDRip|HEVC|H\.?26[45]|x26[45]|AAC|DDP?|10bit|"
    r"简繁|简体|繁体|中字|双语|内封|内嵌|外挂"
    r")[）)]?[\s+＋]*))+$",
    re.I)


def _clean_ep_title(title) -> str:
    """文件名里「- 2025 - 2160P - 高清+」这类片段不是集标题，别写进新文件名。"""
    value = str(title or "").strip(" -—·_.【】[]")
    if not value:
        return ""
    if re.fullmatch(r"[\d\s.\-_]+", value):
        return ""
    if _EP_TITLE_NOISE.match(value):
        return ""
    value = _EP_TAIL_NOISE.sub("", value)
    # 「第 8 话 可这都是事实吧」→ 集号已经在文件名里了，别再重复一遍
    value = re.sub(r"^第\s*[0-9一二三四五六七八九十百零]+\s*[话話集回]\s*", "", value)
    # 剥完之后可能只剩个连字符/加号，或干脆空了
    value = value.strip(" -—·_.【】[]+＋")
    if not value or re.fullmatch(r"[\d\s.\-_]+", value) or _EP_TITLE_NOISE.match(value):
        return ""
    return value


def _source_label(rel_dir: str, item_root_name: str) -> str:
    """来源名：文件所在目录里最有信息量的一层（发布组/字幕组目录）。"""
    parts = [p for p in Path(rel_dir).parts if p and p != "."]
    if not parts:
        return item_root_name
    cleaned_parts = []
    for part in parts:
        cleaned = re.sub(r"^\[[^\]]*\]\s*|\s*\[[^\]]*\]$", "", part).strip()
        if cleaned and cleaned.lower() not in ("season 1", "season 2", "season 3", "specials", "bdrip", "webrip"):
            cleaned_parts.append(cleaned)
    if not cleaned_parts:
        return parts[-1]
    # 多层目录（比如「T 凸变英雄X/国语版」）全保留，否则两个来源会撞名
    return " / ".join(cleaned_parts)


_VARIANT_TAG = re.compile(
    r"(?:^|[\s._\-\[])(?P<tag>CHS|CHT|CHI|JPN|CH|JP|EN|TC|SC|TW|HK|GB|BIG5|"
    r"国语|粤语|日语|英语|中配|日配|国配|台配|双语|内封|内嵌|外挂)(?=$|[\s._\-\]\d])",
    re.I)

_LANG_LABEL = {
    "CH": "国语 (CH)", "CHI": "中文 (CHI)", "JP": "日语 (JP)", "JPN": "日语 (JPN)",
    "EN": "英语 (EN)", "TW": "台配 (TW)", "HK": "粤语 (HK)", "GB": "国语 (GB)",
    "CHS": "简中字幕 (CHS)", "CHT": "繁中字幕 (CHT)", "SC": "简中字幕 (SC)",
    "TC": "繁中字幕 (TC)", "BIG5": "繁中字幕 (Big5)",
    "国语": "国语", "粤语": "粤语", "日语": "日语", "英语": "英语",
    "中配": "中配", "日配": "日配", "国配": "国配", "台配": "台配", "双语": "双语",
    "内封": "内封字幕", "内嵌": "内嵌字幕", "外挂": "外挂字幕",
}


@lru_cache(maxsize=8192)
def _variant_tag(filename: str) -> str:
    """从文件名尾部认出版本标记（-CH / -JP / 国语 / 简繁…）。"""
    tags = [m.group("tag") for m in _VARIANT_TAG.finditer(Path(filename).stem)]
    return tags[-1] if tags else ""


@lru_cache(maxsize=8192)
def _cached_dir_episode_info(part: str):
    """季目录判定：同一目录会被同季上百个文件反复问，缓存结果。"""
    return _dir_episode_info(part)


@lru_cache(maxsize=16384)
def _cached_parse_video_name(name: str) -> dict:
    """文件名解析：约 40 条正则，批量扫描时按文件名缓存。"""
    return parse_video_name(name)


def _split_variant_sources(group: dict) -> None:
    """同一目录里同一集出现多份时，按语言/字幕标记拆成多个可选来源。

    「EP01…AAC-CH.mp4」和「EP01…AAC-JP.mp4」是同一集的国语、日语两条音轨，
    应该让用户在「选源」里二选一，而不是被压成一个来源后静默丢掉一份。
    """
    out: dict[str, dict] = {}
    for src in group["sources"].values():
        files = src["files"]
        eps = [f["episode"] for f in files if f["episode"]]
        if len(eps) == len(set(eps)):
            out[src["key"]] = src
            continue
        buckets: dict[str, list] = {}
        for row in files:
            tag = _variant_tag(row["file"])
            row["variant"] = tag
            buckets.setdefault(tag, []).append(row)
        if len(buckets) <= 1:
            out[src["key"]] = src
            continue
        for tag, rows in buckets.items():
            key = f"{src['key']}|{tag or 'plain'}"
            out[key] = {
                "key": key,
                "label": _LANG_LABEL.get(tag, tag or "未标注音轨"),
                "dir": src["dir"] or "根目录",
                "files": rows,
                "variant": tag,
            }
    group["sources"] = out


_BARE_SEASON_DIR = re.compile(
    r"^(?:[Ss]\s*\d{1,2}|season[\s._-]*\d{1,2}|\d{1,2})$", re.I)


def _tmdb_season_count(item: dict) -> int | None:
    """从本地缓存读 TMDB 正片季数，不发网络请求。

    只认人工确认过的 tmdb_id（_tmdb_hint 的信任规则），避免拿机器猜的 id
    误判季数。没确认过 / 没缓存时返回 None，合并退回保守规则。
    """
    # 季数只用于分组决策（且仍要求集号首尾相接），用整理时实际落库的 id 即可；
    # _tmdb_hint 的「标题必须匹配」信任规则会把自动匹配但已确认整理的条目也挡掉。
    choice = item.get("choice") or {}
    tmdb_id = str(
        choice.get("external_id") or choice.get("tmdb_id")
        or _tmdb_hint(item).get("tmdb_id") or ""
    )
    if not tmdb_id:
        return None
    try:
        from video_providers.cache import cache_get
        lang = str(get_settings().get("tmdb_language") or "zh-CN")
        detail = cache_get(f"tmdb:tv:{tmdb_id}:{lang}") or {}
        count = sum(
            1 for s in (detail.get("seasons") or [])
            if int(s.get("season_number") or 0) > 0
        )
        return count or None
    except Exception:
        return None


def _merge_continuous_bare_seasons(groups: list, tmdb_seasons: int | None = None) -> list:
    """合并「一季被拆成多个目录 + 集号全局连续」的伪多季。

    有些资源因播出间隔过长，把同一季拆成 S01(1-12)、S02(13-22) 两个目录，
    TMDB 里实际只有一季。季归属以刮削结果为准，而不是只看文件夹叫什么。

    判定分两档：
    * TMDB 正片恰好 1 季（tmdb_seasons=1）：只要各组集号首尾相接、无重叠、
      组数 ≤6 就合并；目录名可以是「第1季」「Season 2」等任意写法，首集也
      不必从 1 开始（例如 S02(26-50) 是 S01(1-25) 的续季）。
    * 无 TMDB 信息或多季（tmdb_seasons != 1）：退回收紧规则——
      每组 key 必须是裸季目录名（S01 / Season 2 / 2），且合并后首集为 1，
      避免误伤真正的多季合集。
    """
    if len(groups) < 2 or len(groups) > 6:
        return groups
    tmdb_single = tmdb_seasons == 1
    if not tmdb_single:
        if not all(_BARE_SEASON_DIR.match(str(g.get("key") or "").strip()) for g in groups):
            return groups
    ordered = sorted(
        groups,
        key=lambda g: (min(g["episode_numbers"]) if g.get("episode_numbers") else 1 << 30),
    )
    if any(not g.get("episode_numbers") for g in ordered):
        return groups
    seen = set()
    # TMDB 只有一季时，首集未必是 1（资源可能缺前几集或首组就是续段），
    # 但各组之间仍须首尾相接、无重叠。
    expected = min(ordered[0]["episode_numbers"]) if tmdb_single else 1
    for group in ordered:
        eps = group["episode_numbers"]
        if any(e in seen for e in eps):
            return groups
        if eps[0] != expected:
            return groups
        seen.update(eps)
        expected = eps[-1] + 1
    if not tmdb_single and ordered[0]["episode_numbers"][0] != 1:
        return groups
    merged = dict(ordered[0])
    all_sources = []
    all_eps = set()
    total_count = 0
    for group in ordered:
        all_sources.extend(group["sources"])
        all_eps.update(group["episode_numbers"])
        total_count += group["count"]
    merged["sources"] = all_sources
    merged["episode_numbers"] = sorted(all_eps)
    merged["count"] = total_count
    merged["label"] = ordered[0]["label"]
    merged["key"] = ordered[0]["key"]
    merged["multi_source"] = True
    merged["merged_from"] = [g["key"] for g in ordered]
    if tmdb_single:
        merged["season_hint"] = 1  # TMDB 只有一季，归到正片第 1 季
    return [merged]


def tv_groups(item_id: int) -> dict:
    """把节目的视频按「季组 → 来源 → 文件」三层聚合。"""
    item = _item(item_id)
    root = Path(item["path"])
    base = root if root.is_dir() else root.parent
    videos = _walk_videos(root)
    # 「Fate／Zero 15.mkv」这类“剧名 + 纯数字”文件名，通用解析器不认集号，
    # 但和 ingest.classify_unit 是同一套兜底：同名编号成组、编号连续才采信。
    numeric = _numeric_episode_signals([str(v) for v in videos])
    numeric_episodes = {Path(stem).name: int(ep)
                        for stem, ep in (numeric["files"] if numeric else {}).items()}
    parsed_rows = []
    for video in videos:
        try:
            rel = str(video.relative_to(base))
        except ValueError:
            rel = video.name
        info = parse_tv_path(rel)
        parsed_rows.append((video, rel, info))

    # 集号连续性：所有集号从 1 开始且无缺号 → 说明是一个整季连号（可能要按季切分）
    numbers = sorted({int(i.get("episode") or 0) for _, _, i in parsed_rows
                      if 0 < int(i.get("episode") or 0) <= 1000})
    continuous = bool(numbers) and numbers[0] <= 1 and numbers[-1] == len(numbers)

    groups: dict[str, dict] = {}
    for video, rel, info in parsed_rows:
        season = int(info.get("season") or 0)
        episode = int(info.get("episode") or 0)
        if not episode:
            episode = numeric_episodes.get(Path(rel).stem, 0)
        # 文件名里的哈希/分辨率偶尔会被当成集号（第21話 …[6C05D2E0] → 6783），
        # 超过 1000 的一律视为未识别，交给前端按顺序补号。
        if episode > 1000:
            episode = 0
        parts = Path(rel).parts[:-1]
        season_dir = ""
        for part in parts:
            dir_season, _ = _cached_dir_episode_info(str(part))
            if dir_season is not None:
                season_dir = part
        top_dir = str(parts[0]) if parts else ""
        # 有季目录按季分组；没有季目录时，条目下的第一层目录各算一组
        # （「信蜂【全25+SP】」「信蜂 REVERSE【全25+SP】」是两个本地季组，
        #  而不是同一季的两个来源）。
        key = season_dir or top_dir or "root"
        # 「国语版」「日语」「简繁」这类目录是同一季的不同音轨/字幕来源，不是新的一季；
        # 与条目同名的多余嵌套层（下载工具解压时常见）也一并压平到 root。
        if top_dir and key == top_dir and (_LANG_DIR.match(top_dir) or _flat(top_dir) == _flat(item["name"])):
            key = "root"
        dir_season, _ = _cached_dir_episode_info(key)
        default_label = key if key != "root" else f"第 {season or 1} 季"
        group = groups.setdefault(key, {
            "key": key,
            "label": default_label,
            "dir": key if key != "root" else item["name"],
            "_season_hint": dir_season if dir_season is not None else season,
            # 目录名明确写了季号（第2季 / Season 3 / 裸目录名 2）时，
            # 前端可以直接锁定这一季，不必再从 1-11 里手选。
            "season_from_folder": dir_season is not None and dir_season > 0,
            "sources": {}, "episodes": set(),
        })
        rel_dir = str(Path(rel).parent)
        source_key = rel_dir or "."
        source = group["sources"].setdefault(source_key, {
            "key": source_key, "label": _source_label(rel_dir, item["name"]), "dir": rel_dir, "files": [],
        })
        row = _video_row(video, base, with_probe=False)
        row["episode"] = episode
        row["episode_title"] = _clean_ep_title(info.get("episode_title"))
        row["season"] = season
        source["files"].append(row)
        if row["episode"]:
            group["episodes"].add(row["episode"])

    out_groups = []
    probed_groups = 0
    multi_group = len(groups) > 1
    for group in groups.values():
        group["season_hint"] = _group_season_hint(
            group["label"], group.pop("_season_hint", 0), multi_group)
        _split_variant_sources(group)
        # 一个季里只有一个来源时，「选源 / 对集」根本没有可比较的对象，
        # 探测每个文件的分辨率/码率纯属浪费（一集一次 ffprobe，几十集就是几十秒）。
        # 这里只对真的有多来源的季补探测，单源季直接靠文件名比对集号。
        need_probe = len(group["sources"]) > 1
        if need_probe:
            probed_groups += 1
            for source in group["sources"].values():
                for row in source["files"]:
                    _enrich_row(row)
        sources = []
        for source in group["sources"].values():
            files = sorted(source["files"], key=lambda f: (f["episode"] or 9999, f["file"]))
            scores = [f["score"] for f in files if f["score"]]
            tags = {(f.get("variant") or _variant_tag(f["file"])) for f in files if f["file"]}
            tag = tags.pop() if len(tags) == 1 else ""
            label = source["label"]
            # 根目录直接放文件时目录名没有信息量，用文件名里的音轨标记当来源名
            if tag and source.get("dir") in (".", "", None):
                label = _LANG_LABEL.get(tag, tag)
            sources.append({
                **source,
                "label": label,
                "variant": source.get("variant") or tag,
                "files": files,
                "count": len(files),
                "episodes": sorted({f["episode"] for f in files if f["episode"]}),
                "avg_score": round(sum(scores) / len(scores), 1) if scores else 0,
                "max_score": max(scores) if scores else 0,
                "size": sum(f["size"] for f in files),
                "bitrate": int(sum(f["bitrate"] for f in files) / len(files)) if files else 0,
            })
        sources.sort(key=lambda s: (-len(s["episodes"]), -s["max_score"]))
        group["sources"] = sources
        group["episode_numbers"] = sorted(group["episodes"])
        group.pop("episodes", None)
        group["count"] = sum(s["count"] for s in sources)
        out_groups.append(group)
    # 一季被拆成多个目录且集号全局连续 → 合并为一个季组。
    # 季归属以刮削到的 TMDB 季数为准：TMDB 只有一季时连「第1季/第2季」
    # 这类非裸目录名、以及首集不是 1 的续季段也一并合并；其余情况收紧规则。
    out_groups = _merge_continuous_bare_seasons(
        out_groups, tmdb_seasons=_tmdb_season_count(item)
    )
    out_groups.sort(key=lambda g: (g["season_hint"] or 99, g["key"]))

    return {
        "item_id": item_id,
        "kind": "tv",
        "name": item["name"],
        "path": item["path"],
        "size": item["size"],
        "hint": _tmdb_hint(item),
        "groups": out_groups,
        "continuous": continuous,
        "episode_range": [numbers[0], numbers[-1]] if numbers else [],
        "multi_source": any(len(g["sources"]) > 1 for g in out_groups),
        # 全库都是单源季 → 前端可以跳过「选源 / 对集」，只看集号完整性；
        # probed=False 也说明这次没有跑 ffprobe，页面打开会快很多。
        "probed": probed_groups > 0,
        "probed_groups": probed_groups,
        "stage": item.get("stage") or "",
        "plan": item.get("plan") or {},
    }


# ---------------------------------------------------------------- 计划

def _safe_name(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]', " ", str(text or "")).strip()
    return re.sub(r"\s+", " ", cleaned)


def _movie_folder_name(title: str, year: str) -> str:
    title = _safe_name(title) or "未命名影片"
    return f"{title} ({year})" if year else title


def _show_folder_name(title: str, year: str) -> str:
    return _movie_folder_name(title, year)


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        if not candidate.exists():
            return candidate
    return path


def normalize_plan(item: dict, payload: dict) -> dict:
    """把前端提交的计划补齐成执行所需的完整结构。"""
    kind = item.get("kind")
    title = _safe_name(payload.get("title") or item.get("title_guess") or item.get("name"))
    year = str(payload.get("year") or item.get("year") or "").strip()
    plan = {
        "kind": kind,
        "title": title,
        "year": year,
        "tmdb_id": str(payload.get("tmdb_id") or ""),
        "poster": str(payload.get("poster") or ""),
        "overview": str(payload.get("overview") or ""),
        "created_at": _now(),
    }
    if kind == "movie":
        videos = payload.get("videos") or []
        primary = str(payload.get("primary") or "")
        if not primary and videos:
            primary = max(videos, key=lambda v: float(v.get("score") or 0))["path"]
        plan.update({
            "primary": primary,
            "others": str(payload.get("others") or "ignore"),
            "videos": [{
                "path": str(v.get("path") or ""), "score": int(v.get("score") or 0),
                "resolution": str(v.get("resolution") or ""), "hdr": str(v.get("hdr") or ""),
                "bitrate": int(v.get("bitrate") or 0), "size": int(v.get("size") or 0),
            } for v in videos],
            "mode": str(payload.get("mode") or "single"),
            # 同一部电影被切成 01/02 两段（总时长对得上）：一起迁移，命名 - part1/- part2
            "parts": [str(p) for p in (payload.get("parts") or []) if str(p or "")],
        })
        return plan

    seasons = []
    for season in payload.get("seasons") or []:
        try:
            target = int(season.get("target"))
        except (TypeError, ValueError):
            target = 1
        if target < 0:
            continue  # -1 表示这一组被忽略
        picks = []
        seen_episodes: dict[int, int] = {}
        for pick in season.get("episodes") or []:
            path = str(pick.get("path") or "")
            if not path:
                continue
            episode = int(pick.get("episode") or 0)
            score = int(pick.get("score") or 0)
            # 同一季同一集只允许一个文件（同一来源里偶发重复，如正片与 NCOP 都解析成 EP01）
            if episode and episode in seen_episodes:
                if score <= seen_episodes[episode]:
                    continue
                picks = [p for p in picks if p["episode"] != episode]
            seen_episodes[episode] = score
            picks.append({
                "path": path,
                "episode": episode,
                "title": _safe_name(pick.get("title") or ""),
            })
        picks.sort(key=lambda p: p["episode"])
        if not picks:
            continue  # 没有任何可选剧集的季组（比如只有 SP 花絮）不进计划
        seasons.append({
            "local_key": str(season.get("local_key") or ""),
            "local_label": str(season.get("local_label") or ""),
            "target": target,
            "sources": [str(s) for s in (season.get("sources") or [])],
            "episodes": picks,
        })
    seasons.sort(key=lambda s: s["target"])
    plan.update({
        "seasons": seasons,
        "unselected": str(payload.get("unselected") or "ignore"),
    })
    return plan


def _target_category(item: dict, kind: str) -> str:
    """迁移目标类目：动漫 / 剧场版动画 按 media_kind 细分，其余按旧 kind。"""
    media_kind = str(item.get("media_kind") or "").strip()
    if kind == "tv" and media_kind == "anime":
        return "anime"
    if kind == "movie" and media_kind == "anime_movie":
        return "anime_movie"
    return kind


def _library_target(item: dict, kind: str) -> tuple[Path, int]:
    """同一块硬盘上的媒体类目目录 + 对应的 library source id。"""
    return media_roots.target_library_root(
        item.get("path") or item.get("download_dir") or "", _target_category(item, kind))


def _tv_target_path(plan: dict, season_number: int, pick: dict, root: Path) -> Path:
    show = _show_folder_name(plan["title"], plan["year"])
    episode = int(pick.get("episode") or 0)
    title = pick.get("title") or ""
    stem = f"{_safe_name(plan['title'])} - S{season_number:02d}E{episode:02d}"
    if title:
        stem += f" - {_safe_name(title)}"
    return root / show / f"Season {season_number:02d}" / f"{stem}{Path(pick['path']).suffix.lower()}"


def build_ops(item: dict, plan: dict) -> dict:
    """把计划翻译成「源 → 目标」操作清单 + 删除清单，用于预览和执行。"""
    _clear_scan_caches()
    ops: list[dict] = []
    deletes: list[dict] = []
    skipped: list[dict] = []

    if plan["kind"] == "movie":
        library_root, source_id = _library_target(item, "movie")
        folder = _movie_folder_name(plan["title"], plan["year"])
        base_dir = library_root / folder
        primary = plan.get("primary") or ""
        parts = [p for p in (plan.get("parts") or []) if p]
        multipart = len(parts) > 1
        if multipart:
            # 一部片被切成 01/02 两段：按 part1/part2 命名，两段都迁走
            for index, part in enumerate(parts, 1):
                src = Path(part)
                dst = base_dir / f"{folder} - part{index}{src.suffix.lower()}"
                ops.append({"src": str(src), "dst": str(dst), "role": "part", "part": index})
            part_set = {str(Path(p)) for p in parts}
            rest = [v for v in (plan.get("videos") or []) if str(Path(v["path"])) not in part_set]
        else:
            rest = plan.get("videos") or []
        for video in rest:
            src = Path(video["path"])
            tag = video.get("resolution") or _quality_tag({"file": src.name})
            if str(src) == primary:
                stem = f"{folder} - {tag}" if tag else folder
                dst = base_dir / f"{stem}{src.suffix.lower()}"
                ops.append({"src": str(src), "dst": str(dst), "role": "primary"})
            elif plan.get("others") == "versions":
                stem = f"{folder} - {tag}" if tag else _safe_name(src.stem)
                dst = base_dir / "其他版本" / f"{stem}{src.suffix.lower()}"
                ops.append({"src": str(src), "dst": str(dst), "role": "version"})
            elif plan.get("others") == "delete":
                deletes.append({"path": str(src), "size": int(video.get("size") or 0),
                                "reason": f"{video.get('resolution') or '未知画质'} 非主版本"})
            else:
                skipped.append({"path": str(src), "reason": "非主版本，保留在下载目录"})
        return {"ops": _attach_sidecars(_dedupe_dst(ops)), "deletes": deletes, "skipped": skipped,
                "target_root": str(base_dir), "library_root": str(library_root),
                "source_id": source_id}

    library_root, source_id = _library_target(item, "tv")
    season_count = len(plan.get("seasons") or [])
    for season in plan.get("seasons") or []:
        for pick in season.get("episodes") or []:
            src = Path(pick["path"])
            dst = _tv_target_path(plan, int(season["target"]), pick, library_root)
            ops.append({"src": str(src), "dst": str(dst), "role": "episode",
                        "season": int(season["target"]), "episode": int(pick["episode"])})
    chosen = {op["src"] for op in ops}
    for video in _walk_videos(Path(item["path"])):
        if str(video) in chosen:
            continue
        if plan.get("unselected") == "delete":
            size, _ = _stat(video)
            deletes.append({"path": str(video), "size": size, "reason": "未采用的来源"})
        else:
            skipped.append({"path": str(video), "reason": "未采用的来源，保留在下载目录"})
    show = _show_folder_name(plan["title"], plan["year"])
    target_root = library_root / show
    ops = _attach_sidecars(_dedupe_dst(ops))
    return {"ops": ops, "deletes": deletes, "skipped": skipped,
            "target_root": str(target_root), "library_root": str(library_root),
            "source_id": source_id, "season_count": season_count}


def _dedupe_dst(ops: list[dict]) -> list[dict]:
    """预览里同名目标（多个 2160p 版本）要提前区分，别等执行时才偷偷加 (1)。"""
    seen: dict[str, int] = {}
    for op in ops:
        dst = op["dst"]
        if dst not in seen:
            seen[dst] = 1
            continue
        path = Path(dst)
        index = seen[dst]
        candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        while str(candidate) in seen:
            index += 1
            candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        seen[dst] = index + 1
        seen[str(candidate)] = 1
        op["dst"] = str(candidate)
    return ops


def preview(item_id: int, payload: dict | None = None) -> dict:
    item = _item(item_id)
    plan = normalize_plan(item, payload or item.get("plan") or {})
    result = build_ops(item, plan)
    total_size = sum(int(v.get("size") or 0) for v in plan.get("videos") or []) if plan["kind"] == "movie" else 0
    return {
        "plan": plan,
        **result,
        "summary": {
            "moves": len(result["ops"]),
            "sidecars": sum(len(op.get("sidecars") or []) for op in result["ops"]),
            "deletes": len(result["deletes"]),
            "delete_bytes": sum(d["size"] for d in result["deletes"]),
            "skipped": len(result["skipped"]),
            "bytes": total_size,
        },
    }


def save_plan(item_id: int, payload: dict) -> dict:
    item = _item(item_id)
    plan = normalize_plan(item, payload or {})
    # 认片阶段用户选定的标题要写回条目：迁移后的媒体登记、NFO、刮削都以它为准。
    choice = {
        "title": plan["title"], "year": plan["year"],
        "external_id": plan.get("tmdb_id") or "", "id": plan.get("tmdb_id") or "",
        "poster": plan.get("poster") or "", "overview": plan.get("overview") or "",
        "source": "manual",
    }
    with connect() as conn:
        conn.execute(
            "UPDATE intake_items SET plan_json=?, stage=?, choice_json=?, title_guess=?, "
            "clean_title=?, year=?, updated_at=? WHERE id=?",
            (json.dumps(plan, ensure_ascii=False), str(payload.get("stage") or "planned"),
             json.dumps(choice, ensure_ascii=False), plan["title"], plan["title"],
             plan["year"], _now(), item_id),
        )
    return {"ok": True, "plan": plan}


def _title_key(text) -> str:
    """只留字母/数字/汉字，用于判断「是不是同一部剧」。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(text or "").lower())


def _sidecar_roots(src: Path) -> list[Path]:
    """视频所在目录，以及它下面的字幕子目录（最多再往下走一层）。

    「外挂字幕 千夏/」「Subs/简繁」这类目录里的字幕和视频不同目录，
    只看 src.parent 会把整季外挂字幕漏掉。
    """
    roots = [src.parent]
    parent = src.parent
    children = [parent / name for name, is_file, _ in _dir_entries(parent) if not is_file]
    for child in children:
        roots.append(child)
        if _SUB_DIR_HINT.search(child.name):
            roots.extend(child / name for name, is_file, _ in _dir_entries(child) if not is_file)
    return roots


@lru_cache(maxsize=8192)
def _lang_extra(name: str) -> str:
    """从 xxx.sc.ass / xxx.zh-Hans.srt 里取出语言后缀，拼回目标文件名。

    与 subtitle_lang 的识别范围保持一致：两字母 ISO 码（.ja/.ko/.en/.zh）也要保留，
    否则关掉「规范字幕名」时 `.ja.ass` 搬过去会丢掉语言标记，Emby 里又变成空语言。
    """
    stem = Path(name).stem
    match = re.search(
        r"[._\-\s](sc|tc|chs|cht|zh-hans|zh-hant|zh-cn|zh-tw|zh-hk|zh-sg|zh|chi|zho|cmn"
        r"|ja|jap|jp|jpn|ko|kor|en|eng)(?=[._\-\s]|$)", stem, re.I)
    return f".{match.group(1).lower()}" if match else ""


def _normalized_subtitle_extra(side: Path) -> str:
    """Emby/Jellyfin 标准外挂字幕后缀：.zh-Hans.forced.ass 这种形式。"""
    from subtitle_lang import detect, language_tag, subtitle_flags

    ext = side.suffix.lower()
    label = detect(side)
    tag = language_tag(label)
    flags = subtitle_flags(side.name)
    if tag:
        return f".{tag}{flags}{ext}"
    return f"{flags}{ext}" if flags else ext


def _sidecar_plan(src: Path, final: Path, episode: int = 0,
                  subtitles_only: bool = False) -> list[tuple[Path, Path]]:
    """算出要跟着这个视频一起搬的字幕/NFO/图片，以及各自的新文件名。

    优先按文件名前缀精确匹配（xxx.mkv → xxx.sc.ass）；这套一套字幕都没有时，
    再按集号匹配子目录里的外挂字幕（字幕组不同、文件名完全不同也能带上）。
    """
    stem = src.stem
    info = _cached_parse_video_name(src.name)
    src_show = _title_key(info.get("show_hint") or info.get("title") or "")
    prefix_hits: list[tuple[Path, str]] = []
    episode_hits: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for root in _sidecar_roots(src):
        for name, is_file, suffix in _dir_entries(root):
            side = root / name
            if not is_file or side == src:
                continue
            if suffix not in SIDECAR_SUFFIXES:
                continue
            if subtitles_only and suffix not in _SUBTITLE_SUFFIXES:
                continue
            key = str(side)
            if key in seen:
                continue
            # 同名字幕/NFO/图片：保留语言与版本后缀（.zh / .sc / -chs）
            if side.name.startswith(stem):
                seen.add(key)
                prefix_hits.append((side, side.name[len(stem):]))
                continue
            if not episode or suffix not in _SUBTITLE_SUFFIXES:
                continue
            ep_info = _cached_parse_video_name(side.name)
            if int(ep_info.get("episode") or 0) != episode:
                continue
            show = _title_key(ep_info.get("show_hint") or ep_info.get("title") or "")
            if not show or not src_show:
                continue
            if not (src_show.startswith(show) or show.startswith(src_show)):
                continue
            seen.add(key)
            episode_hits.append((side, _lang_extra(side.name)))

    # 电影文件夹里只有一个视频时，`字幕.ass` / `subtitle.srt` 这种通用名肯定是它的字幕；
    # 多视频目录不猜，避免把别人的字幕搬走。
    if episode == 0 and not subtitles_only:
        siblings = [src.parent / name for name, is_file, _ in _dir_entries(src.parent) if is_file]
        videos_here = [p for p in siblings if p.suffix.lower() in VIDEO_EXTENSIONS]
        if len(videos_here) == 1:
            for side in siblings:
                suffix = side.suffix.lower()
                if suffix not in _SUBTITLE_SUFFIXES or str(side) in seen:
                    continue
                if not _GENERIC_SUB_STEM.match(Path(side.name).stem):
                    continue
                seen.add(str(side))
                episode_hits.append((side, _lang_extra(side.name)))

    hits = prefix_hits
    if not any(side.suffix.lower() in _SUBTITLE_SUFFIXES for side, _ in prefix_hits):
        hits = prefix_hits + episode_hits

    plans: list[tuple[Path, Path]] = []
    used: set[str] = set()
    normalize_subs = str(get_settings().get("normalize_subtitle_names", "1")) != "0"
    for side, extra in hits:
        if side.suffix.lower() in _SUBTITLE_SUFFIXES and normalize_subs:
            extra = _normalized_subtitle_extra(side)
        # 后缀必须保住：.ass 文件不能搬成没有扩展名的文件
        if not extra.lower().endswith(side.suffix.lower()):
            extra += side.suffix.lower()
        target = final.with_name(final.stem + extra)
        candidate = target
        index = 1
        while str(candidate) in used or candidate.exists():
            candidate = target.with_name(f"{target.stem} ({index}){target.suffix}")
            index += 1
        used.add(str(candidate))
        plans.append((side, candidate))
    return plans


def _attach_sidecars(ops: list[dict]) -> list[dict]:
    """把每个迁移操作附带的字幕算进计划，预览里能看到完整「源 → 目标」。"""
    for op in ops:
        try:
            plans = _sidecar_plan(Path(op["src"]), Path(op["dst"]),
                                  int(op.get("episode") or 0),
                                  subtitles_only=op.get("role") == "part")
        except Exception:  # noqa: BLE001 字幕算不出来不该让整个预览失败
            plans = []
        if plans:
            op["sidecars"] = [{"src": str(a), "dst": str(b)} for a, b in plans]
    return ops


def _move_with_sidecars(src: Path, dst: Path, episode: int = 0,
                        subtitles_only: bool = False) -> list[str]:
    """把视频和同名字幕/NFO/海报一起搬到目标位置。返回搬过的额外文件。"""
    notes = []
    dst.parent.mkdir(parents=True, exist_ok=True)
    final = _unique_path(dst)
    shutil.move(str(src), str(final))
    for side, target in _sidecar_plan(src, final, episode, subtitles_only):
        if target.exists():
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(side), str(target))
            if target.suffix.lower() in _SUBTITLE_SUFFIXES:
                from subtitle_lang import ensure_utf8
                if ensure_utf8(target):
                    notes.append(f"{side.name}（已转 UTF-8）")
                else:
                    notes.append(side.name)
            else:
                notes.append(side.name)
        except OSError:
            continue
    return notes


def _scrape_after_apply(plan: dict, media_id: int) -> tuple[bool, str]:
    """迁移完成后按用户已选中的 TMDB 条目就地刮削，避免再去媒体库重复一次。

    只写元数据 / NFO / 剧照，不改名不搬文件：`video_write.apply_scrape`
    本身不会触发整理，目标路径已经在 build_ops 里定好了。
    """
    tmdb_id = str(plan.get("tmdb_id") or "").strip()
    if not media_id or not tmdb_id or tmdb_id.lower() in ("none", "0"):
        return False, ""
    try:
        from video_providers import active_provider
        import video_scrape
        import video_write

        settings = get_settings()
        provider = active_provider(settings)
        if not provider:
            return False, "刮削跳过：未配置可用的影视刮削源"
        diff = video_scrape.media_detail_diff(
            media_id, diff_provider(settings, provider), tmdb_id)
        result = video_write.apply_scrape(media_id, diff["incoming"], diff["detail"], {
            "provider": diff.get("provider") or "tmdb",
            "external_id": tmdb_id,
            "selected_fields": None,
            "images": {},
            "force_fields": diff.get("locked_fields") or [],
            "query": str(plan.get("title") or ""),
            "score": 100,
            "download_images": True,
            "generate_nfo": True,
        })
        bits = []
        if result.get("seasons_updated"):
            bits.append(f"{result['seasons_updated']} 季")
        if result.get("episodes_updated"):
            bits.append(f"{result['episodes_updated']} 集")
        if result.get("nfo"):
            bits.append("NFO")
        if (result.get("artwork") or {}).get("written"):
            bits.append("海报/剧照")
        return True, "刮削已写入" + ("：" + "、".join(bits) if bits else "")
    except Exception as exc:  # noqa: BLE001 刮削失败不影响已经搬好的文件
        return False, f"刮削失败：{str(exc)[:120]}"


def apply_plan(item_id: int, report=None, cancelled=None, precomputed: dict | None = None) -> dict:
    """执行整理计划。

    ``report`` 上报 ``(done, total, message)``；``cancelled`` 是协作式取消回调；
    ``precomputed`` 可复用前端已经看过的预览结果，避免再次全量扫描目录。
    """
    item = _item(item_id)
    plan = item.get("plan") or {}
    if not plan:
        raise ValueError("还没有可执行的计划，请先完成整理步骤")
    # 目标条目已锁定则拒绝整理，避免破坏已整理好的资源。
    if item.get("media_id"):
        with connect() as conn:
            locked = conn.execute(
                "SELECT locked FROM media_titles WHERE id=?", (item["media_id"],)
            ).fetchone()
        if locked and locked["locked"]:
            raise ValueError("目标条目已锁定，请先解锁再整理")
    result = precomputed or build_ops(item, plan)
    ops = result.get("ops") or []
    deletes = result.get("deletes") or []
    move_total, delete_total = len(ops), len(deletes)
    total = max(1, move_total + delete_total + 1)
    moved, deleted, errors = 0, 0, []
    notes: list[str] = []

    def phase(done: int, message: str) -> None:
        if report:
            report(done=min(done, total), total=total, message=message)

    phase(0, "准备迁移…")
    for index, op in enumerate(ops, 1):
        if cancelled and cancelled():
            errors.append("任务已取消")
            break
        src = Path(op["src"])
        if not src.exists():
            errors.append(f"{src.name}：源文件已不存在")
            continue
        try:
            moved_side = _move_with_sidecars(
                src, Path(op["dst"]), int(op.get("episode") or 0),
                subtitles_only=op.get("role") == "part")
            if moved_side:
                notes.append(f"{src.name} 附带 {len(moved_side)} 个字幕/图片")
            moved += 1
        except OSError as exc:
            errors.append(f"{src.name}：{exc}")
        if index % 5 == 0 or index == move_total:
            phase(moved, f"迁移文件 {moved}/{move_total}…")

    if not (cancelled and cancelled()):
        def delete_report(done=None, total=None, message=None):
            phase(move_total + int(done or 0), f"移到废纸篓 {done}/{delete_total}…")

        # 网盘/网络挂载并发 trash 容易触发远端风控，显式标为云盘的源退化为串行。
        workers = 1 if int(item.get("is_cloud") or 0) else 4
        trashed = trash_paths(
            [entry["path"] for entry in deletes],
            report=delete_report if delete_total else None,
            cancelled=cancelled,
            total=delete_total,
            workers=workers,
            label="移到废纸篓",
            before={"item_id": item_id, "kind": plan.get("kind") or ""},
        )
        deleted = trashed["deleted"]
        errors.extend(f"{Path(p).name}：{reason}" for p, reason in trashed["errors"])

    phase(move_total + delete_total, "登记媒体…")
    media_id = 0
    scrape_note = ""
    # 用工作台里用户确认过的 TMDB 标题登记，别回退到下载目录的原始名。
    choice_json = json.dumps({
        "title": str(plan.get("title") or ""),
        "year": str(plan.get("year") or ""),
        "external_id": str(plan.get("tmdb_id") or ""),
        "score": 100,
    }, ensure_ascii=False)
    target_root = Path(result["target_root"])
    library_root = Path(result.get("library_root") or target_root.parent)
    source_id = int(result.get("source_id") or 0)
    if moved and target_root.exists():
        try:
            if not source_id:
                # 旧预览结果没有带上 library source：按同盘类目重新定位一次
                library_root, source_id = _library_target(item, plan["kind"])
            reg_item = dict(item)
            reg_item["choice_json"] = choice_json
            media_id = _register_intake_media(
                reg_item, str(target_root), source_id, str(library_root),
                media_id=item.get("media_id") or None, replace=bool(item.get("media_id")),
            ) or 0
            _, scrape_note = _scrape_after_apply(plan, media_id)
        except Exception as exc:  # noqa: BLE001 文件已搬好，登记失败只记录
            errors.append(f"媒体登记失败：{str(exc)[:120]}")

    status = "moved" if moved and not errors else ("moved" if moved else "failed")
    with connect() as conn:
        conn.execute(
            "UPDATE intake_items SET status=?, media_id=?, target_name=?, choice_json=?, "
            "error=?, stage='done', updated_at=? WHERE id=?",
            (status, media_id or (item.get("media_id") or 0), str(target_root),
             choice_json, "；".join(errors)[:400], _now(), item_id),
        )
    summary = (f"已迁移 {moved} 个文件" + (f"，{deleted} 个未采用来源已移入废纸篓" if deleted else "")
               + (f"；{scrape_note}" if scrape_note else ""))
    phase(total, summary)
    return {
        "ok": not errors or moved > 0,
        "moved": moved,
        "deleted": deleted,
        "errors": errors,
        "notes": notes[:20],
        "target_root": str(target_root),
        "media_id": media_id,
        "scrape": scrape_note,
        "summary": summary,
    }
