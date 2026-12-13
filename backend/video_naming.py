"""Emby 命名规则检查与按规则重命名（影视）。

规则（Emby 官方推荐结构，见 TV-Naming / Movie-Naming 文档）：
- 电影：``电影名 (年份)/电影名 (年份).mkv``；多版本追加 `` - 1080p`` 等区分后缀。
  电影文件名保留年份（文档示例：``Avatar (2009)/Avatar (2009).mkv``）。
- 剧集：``剧名 (年份)/Season 01/剧名 - S01E01 - 分集标题.mkv``；
  文档示例 ``Glee (2009)/Season 1/Glee S01E01.mp4``——**年份只出现在剧集目录上，
  不出现在分集文件名里**；分集标题缺失时省略 `` - 分集标题``。
  **单季也放进 Season 01**（Emby 允许扁平，但统一分层便于后续加季/特别篇）。
- 分集剧照：``{视频文件名}-thumb.jpg``（同目录），即必须带上剧集名与 SxxExx。
- 季图片：``seasonNN-poster.jpg`` 放剧集根目录；特别篇季写作
  ``season-specials-poster.jpg``（Emby **不识别** ``season00-poster.jpg``）；
  分集剧照必须与同目录视频同名，没有视频的剧照会被判为无效文件。
- 特别篇季目录为 ``Specials``；季目录名统一 ``Season 01`` / ``Season 02`` 这种两位数字写法。
"""

import glob
import os
import re
from pathlib import Path

from config import (
    JUNK_FILE_NAMES as JUNK_NAMES,
    JUNK_FILE_SUFFIXES as JUNK_SUFFIX,
    VIDEO_EXTENSIONS,
    is_junk_file_name,
    is_system_junk_file_name,
)
from db import connect, get_settings, row_to_dict
from file_ops import trash_paths
from path_guard import within
from subtitle_lang import detect as detect_subtitle_language, language_tag, subtitle_flags
from video_scanner import is_disc_extras_dir

INVALID_CHARS = re.compile(r'[\\/:*?"<>|]')
SEASON_DIR_RE = re.compile(r"^(?:season|s)[\s._-]*0*(\d{1,2})$", re.I)
SPECIAL_DIR_RE = re.compile(r"^(?:specials?|sp|sps|特别篇|特典|ova)$", re.I)
# 合集/系列层目录名：刮削系列电影时会多建一层，命名规范要求拍平
COLLECTION_DIR_RE = re.compile(
    r"(系列|合集|套装|全集|collection|boxset|box\s*set|franchise|trilogy|anthology)",
    re.I,
)
YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
# 字幕后缀里的标记段：语言码（zh-Hans / zh-CN / eng / sc）与常见版本标记。
# 旧写法只允许 2-3 个字母，导致 `.zh-Hans.ass` 这种 Emby 标准后缀根本匹配不上，
# 整理时字幕会被当成「认不出」而留在原处。
_SUB_TAIL_SEG = (r"(?:[A-Za-z]{2,4}(?:[-_][A-Za-z]{2,4})?|forced|foreign|default|defalut|defualt|sdh"
                 r"|简体|繁体|繁體|简中|繁中|中文|中字|中文字幕)")
SIDECAR_TAIL_RE = re.compile(
    r"^(?:-(?:thumb|poster|cover|fanart|landscape|banner|logo|clearlogo|disc|cdart))?"
    rf"(?:\.{_SUB_TAIL_SEG})*"
    r"\.(?:nfo|srt|ass|ssa|sub|idx|vtt|sup|jpg|jpeg|png|webp|tbn)$",
    re.I,
)
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".tbn"}
# 分集附属文件（nfo、字幕、剧照）的扩展名，用于按 SxxExx 归位
SIDECAR_EXT = {
    ".nfo", ".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup",
    ".jpg", ".jpeg", ".png", ".webp",
}

# 垃圾文件：下载残留、系统缓存、快捷方式等，可以直接删除。
# 统一使用 config.is_junk_file_name，避免各扫描入口规则不一致。
# 只在「没有任何视频」的目录里才算无效的说明文件（发布页、简介等）
LOOSE_DOC_SUFFIX = {".txt", ".html", ".htm"}

# 分集剧照：Emby 只认「{视频文件名}-thumb.jpg」
THUMB_NAME_RE = re.compile(r"-thumb\.(?:jpe?g|png|webp|tbn)$", re.I)
# 从任意文件名里抽 SxxExx
EPISODE_TOKEN_RE = re.compile(r"(?:^|[^0-9A-Za-z])S(\d{1,2})[\s._-]*E(\d{1,4})(?![0-9])", re.I)
# 特别篇季图片：Emby 认 season-specials-poster，不认 season00-poster
SPECIALS_IMAGE_RE = re.compile(
    r"^(?:season|s)[\s._-]*0+[\s._-]*-(poster|fanart|banner|landscape)"
    r"\.(jpe?g|png|webp|tbn)$",
    re.I,
)

# 剧集目录级元数据：tvshow.nfo / season01-poster.jpg / poster.jpg …
TITLE_META_RE = re.compile(
    r"^(?:tvshow|season\d{1,2}|season-specials)\.nfo$"
    r"|^(?:poster|fanart|banner|logo|clearlogo|clearart|disc|discart|backdrop|"
    r"landscape|thumb|folder|cover|season\d{1,2}-poster|season-specials-poster)"
    r"\.(?:jpe?g|png|webp|tbn)$",
    re.I,
)


def sanitize_name(value):
    """Remove characters Emby / the filesystem cannot handle and collapse spaces."""
    text = INVALID_CHARS.sub(" ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text.rstrip(" .")


# 标题尾部残留：空括号、音轨/来源标记（扫描时从文件名带进来的）
TITLE_NOISE_RE = re.compile(
    r"[\s._-]*(?:\(\s*\)|（\s*）|AAC|AC3|EAC3|E-AC3|"
    r"DTS(?:[\s._-]?HD)?(?:\s*MA)?|TrueHD|Atmos|DDP?\s*\d(?:\.\d)?|"
    r"FLAC|sample|WEB-?DL|BluRay|REMUX)$",
    re.I,
)


def clean_title(value):
    """去掉标题尾部的空括号与技术标记，避免目录名变成「片名 ( ) AAC (2006)」。"""
    text = sanitize_name(value)
    previous = None
    while previous != text:
        previous = text
        text = TITLE_NOISE_RE.sub("", text).strip()
    return text


def folder_name(title, year, ids=None):
    name = sanitize_name(title) or "未命名"
    year = str(year or "").strip()
    if YEAR_RE.match(year):
        base = f"{name} ({year})"
    elif re.search(r"\(\s*(?:19|20)\d{2}\s*\)\s*$", name):
        base = name
    else:
        base = name
    # Emby/Jellyfin 都支持目录名里的 Provider ID；写进去后重新扫描不会
    # 因为同名重拍片或译名近似而配错。已有 ID 标签时不重复追加。
    if re.search(r"\[(?:tmdb|imdb|tvdb)id[-=]", base, re.I):
        return base
    ids = ids or {}
    if str(get_settings().get("video_folder_provider_id", "1")) == "0":
        return base
    tmdb_id = re.sub(r"[^A-Za-z0-9]", "", str(ids.get("tmdb_id") or ""))
    imdb_id = re.sub(r"[^A-Za-z0-9]", "", str(ids.get("imdb_id") or ""))
    if tmdb_id:
        return f"{base} [tmdbid-{tmdb_id}]"
    if imdb_id:
        return f"{base} [imdbid-{imdb_id}]"
    return base


def season_dir_name(season_number):
    try:
        number = int(season_number or 0)
    except (TypeError, ValueError):
        number = 0
    return f"Season {number:02d}" if number > 0 else "Specials"


def episode_file_name(series, season, episode, episode_title, ext):
    """Emby 分集命名：``剧名 - S01E01 - 分集标题.mkv``（文件名不带年份）。"""
    base = f"{series} - S{int(season):02d}E{int(episode):02d}"
    title = sanitize_name(episode_title)
    if title:
        base = f"{base} - {title}"
    return base + ext


def _common_dir(paths):
    dirs = sorted({str(Path(p).parent) for p in paths if p})
    if not dirs:
        return None
    if len(dirs) == 1:
        return Path(dirs[0])
    try:
        return Path(os.path.commonpath(dirs))
    except ValueError:
        return Path(dirs[0])


def _norm(path):
    return os.path.normpath(str(path))


NON_WORD = re.compile(r"[\s\W_]+", re.UNICODE)


def _same_name(a, b):
    """忽略空格与标点比较文件名，避免把「第11.5集」和「第11 5集」当成不同名字反复改名。"""
    return NON_WORD.sub("", a).casefold() == NON_WORD.sub("", b).casefold()


def _load(media_id):
    with connect() as conn:
        row = conn.execute(
            "SELECT mt.*, s.path AS source_path FROM media_titles mt "
            "JOIN sources s ON s.id=mt.source_id WHERE mt.id=?",
            (media_id,),
        ).fetchone()
        if not row:
            raise ValueError("影视条目不存在")
        title = row_to_dict(row)
        if title.get("media_type") == "movie":
            rows = conn.execute(
                "SELECT * FROM movie_files WHERE title_id=? ORDER BY id", (media_id,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tv_episodes WHERE title_id=? "
                "ORDER BY season_number, episode_number, id",
                (media_id,),
            ).fetchall()
    return title, [row_to_dict(r) for r in rows]


def _file_tech_hint(path):
    """Pick a distinguishing token for multi-version movies."""
    import video_scanner
    parsed = video_scanner.parse_video_name(Path(path).name)
    for key in ("edition", "resolution", "source_tag"):
        value = (parsed.get(key) or "").strip()
        if value:
            return value
    return ""


def _episode_token_re(season, episode):
    """匹配文件名中的集号标记：S01E01 / s1e1 / S01.E01 / S01E01-thumb 等。"""
    return re.compile(
        rf"(?:^|[^0-9A-Za-z])S0*{int(season)}[\s._-]*E0*{int(episode)}(?![0-9])",
        re.I,
    )


_BARE_EP_RE = re.compile(r"[\[\(]\s*0*(\d{1,4})(?:v\d+)?\s*[\]\)]")
_EP_ONLY_RE = re.compile(
    r"(?:^|[\s._\-])(?:EP|Episode|第)\s*0*(\d{1,4})(?:集)?(?=$|[\s._\-\]])", re.I)
_EP_SKIP = {0, 480, 576, 720, 1080, 1440, 2160, 4320}


def _bare_episode(name):
    """提取 [01] / EP01 / 第01集 裸集号；分辨率与年份不算。"""
    text = name or ""
    for pattern in (_BARE_EP_RE, _EP_ONLY_RE):
        for match in pattern.finditer(text):
            value = int(match.group(1))
            if value in _EP_SKIP or 1900 <= value <= 2099:
                continue
            return value
    return None


def _video_episode_number(name, season):
    """视频名可能是 [01] 原文件名，也可能是已规范化的 S01E01；统一取集号。"""
    # SxxEyy 是权威集号，必须先于 [xx] 提取，否则标题里的 (27) 会被误认成第27集。
    match = EPISODE_TOKEN_RE.search(name or "")
    if match and int(match.group(1)) == int(season or 0):
        return int(match.group(2))
    return _bare_episode(name)


_SPECIAL_HINT_RE = re.compile(
    r"kanketsu|kanketsu-hen|ova|特别篇|特別篇|特典|specials?|sp[\s._-]*\d", re.I)


def _special_hint(name) -> bool:
    """区分 OVA/总集篇/特别篇字幕与正片字幕，避免同号串集。"""
    return bool(_SPECIAL_HINT_RE.search(name or ""))


def _subtitle_target_name(path: Path, base_stem: str) -> str:
    """Emby 可识别的外挂字幕名：视频名 + 语言码 + 可选标记 + 扩展名。"""
    ext = path.suffix.lower()
    if ext not in {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup"}:
        return f"{base_stem}{ext}"
    label = detect_subtitle_language(path, name=path.name)
    tag = language_tag(label)
    flags = subtitle_flags(path.name)
    # 已带语言码时不重复追加（例如手动改过名的字幕）
    if tag and not re.search(rf"\.{re.escape(tag)}(?=[._]|$)", base_stem, re.I):
        base_stem = f"{base_stem}.{tag}"
    if flags and not base_stem.casefold().endswith(flags.casefold()):
        base_stem = f"{base_stem}{flags}"
    return f"{base_stem}{ext}"


# 字幕后缀里允许出现的「非语言」标记；只有这些标记时才会补语言码
_SUB_TAIL_FLAGS = {"default", "defalut", "defualt", "forced", "foreign", "sdh", "强制", "听障"}
# 只带中文语言词、没有标准语言码的后缀（.简体.ass）也要换成 Emby 认的 zh-Hans
_SUB_TAIL_LANG_HINTS = {"简体", "繁体", "繁體", "简中", "繁中", "中文", "中字", "中文字幕"}


def _localized_sub_tail(path: Path, tail: str) -> str:
    """字幕后缀缺语言码时补上：``xx.defalut.ass`` → ``xx.zh-Hans.default.ass``。

    只处理「除扩展名外只剩 default/forced/sdh 等已知标记」的字幕；已经带语言码
    （``.zh-Hans``）或自定义标记（``.commentary``）的原样保留，避免丢信息。
    ``detect`` 只看后缀本身，避免片名里的「英文/中文」被当成语言标记。
    """
    ext = path.suffix.lower()
    if ext not in {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup"}:
        return tail
    if not tail or not tail.lower().endswith(ext):
        return tail
    body = tail[: -len(ext)]
    tokens = [t for t in re.split(r"[._\-\s]+", body) if t]
    if any(t.casefold() not in (_SUB_TAIL_FLAGS | _SUB_TAIL_LANG_HINTS) for t in tokens):
        return tail
    name = Path(f"x{tail}").name
    tag = language_tag(detect_subtitle_language(path, name=name))
    if not tag:
        return tail
    return f".{tag}{subtitle_flags(name)}{ext}"


def _sidecar_tail(name, stem):
    """name 若属于该视频前缀，返回扩展名部分（含语言/thumb 标记），否则 None。"""
    if not stem or not name.startswith(stem):
        return None
    tail = name[len(stem):]
    return tail if SIDECAR_TAIL_RE.match(tail) else None


def _iter_sidecar_files(dirs, depth=2):
    """按给定顺序遍历目录里的附属文件，同一路径只出现一次。

    外挂字幕常放在视频所在目录的「外挂字幕 / subs」等子目录里，
    因此向下递归两层；季目录/剧集根目录本身仍只扫一层，避免跨季串字幕。
    """
    seen = set()
    for directory in dirs:
        if not directory:
            continue
        key = _norm(directory)
        if key in seen:
            continue
        seen.add(key)
        base = Path(directory)
        stack = [(base, 0 if depth else 1)]
        while stack:
            folder, level = stack.pop()
            try:
                entries = sorted(folder.iterdir())
            except OSError:
                continue
            for path in entries:
                if path.is_dir():
                    if level < depth and not is_junk_file_name(path.name) and \
                            path.name.lower() not in ("extras", "specials", "封面", "海报"):
                        stack.append((path, level + 1))
                elif path.is_file() and not is_junk_file_name(path.name) and \
                        path.suffix.lower() in SIDECAR_EXT:
                    yield path


def _plan_tv_sidecars(files, season_dirs, show_dir):
    """为每个分集找出应随它一起放进季目录的 nfo / 字幕 / 剧照。

    两类来源都要覆盖：
    - 与视频同前缀的附属文件（``[01][Ma10p].nfo``、``xx.zh-CN.ass``）；
    - 刮削时按 Emby 命名的附属文件（``剧名 - S01E01 - 标题.nfo``、
      ``S01E01-thumb.jpg``），它们可能被写在剧集根目录里。
    """
    # 先看分集所在目录（已就位的优先），再看季目录与剧集根目录
    dirs = [Path(f["path"]).parent for f in files]
    dirs += [Path(d) for d in (season_dirs or {})]
    if show_dir:
        dirs.append(Path(show_dir))

    entries = list(_iter_sidecar_files(dirs))
    items = []
    used_sources = set()
    used_targets = set()
    subtitle_exts = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup"}
    subtitle_entries = [p for p in entries if p.suffix.lower() in subtitle_exts]

    def has_special_subtitle(number: int) -> bool:
        return any(_bare_episode(p.stem) == number and _special_hint(p.name)
                   for p in subtitle_entries)

    for row in files:
        if row.get("unknown") or not row.get("episode"):
            continue
        season = int(row.get("season") or 0)
        episode = int(row.get("episode") or 0)
        target_dir_str = row.get("target_dir") or ""
        if not target_dir_str or not row.get("new_name"):
            continue
        target_dir = Path(target_dir_str)
        old = Path(row["path"])
        old_stem, new_stem = old.stem, Path(row["new_name"]).stem
        token = _episode_token_re(season, episode)
        video_bare = _video_episode_number(old_stem, season)

        for path in entries:
            if str(path) in used_sources:
                continue
            name = path.name
            old_tail = _sidecar_tail(name, old_stem)
            new_tail = _sidecar_tail(name, new_stem)
            is_subtitle = path.suffix.lower() in subtitle_exts
            bare_match = (video_bare is not None and is_subtitle and
                          _bare_episode(path.stem) == video_bare)
            if bare_match:
                # ReLIFE 这类同号 OVA/正片：正片只认无 OVA 标记的字幕，
                # 特别篇优先认 OVA/Kanketsu-hen 标记的字幕，避免串到同一集号。
                if season > 0 and _special_hint(name):
                    continue
                if season == 0 and not _special_hint(name) and has_special_subtitle(video_bare):
                    continue
            if old_tail is not None and old_stem != new_stem:
                # 旧前缀的附属文件跟着视频改名为新前缀；字幕缺语言码时补上
                target_name = new_stem + _localized_sub_tail(path, old_tail)
            elif old_tail is not None or new_tail is not None:
                target_name = name
            elif bare_match:
                # 外挂字幕由不同压制组制作、文件名 stem 与视频完全不同，
                # 只能按 [01] 裸集号配对（如 [DBD-Raws][ReLIFE][01].scjp.ass）
                target_name = _subtitle_target_name(path, new_stem)
            elif token.search(name):
                # 刮削写入的 SxxExx 剧照 / Emby 命名的 nfo
                if path.suffix.lower() in IMAGE_EXT:
                    # Emby 只认「{视频文件名}-thumb.jpg」：剧照必须与视频同名
                    target_name = new_stem + "-thumb" + path.suffix
                elif is_subtitle:
                    target_name = _subtitle_target_name(path, new_stem)
                else:
                    target_name = name
            else:
                continue
            target = target_dir / target_name
            if _norm(target) == _norm(path):
                used_sources.add(str(path))
                continue
            if _norm(target) in used_targets or (
                target.exists() and _norm(target) != _norm(path)
            ):
                # 目标位置已经有同名文件，保留原文件不重复搬运
                continue
            used_sources.add(str(path))
            used_targets.add(_norm(target))
            same_dir = _norm(target_dir) == _norm(path.parent)
            where = "" if same_dir else season_dir_name(season)
            if same_dir:
                reason = ("剧照需与视频同名（{视频名}-thumb.jpg）" if path.suffix.lower() in IMAGE_EXT
                          else "附属文件需随视频改名")
            else:
                reason = f"nfo/字幕/剧照应与分集同目录（{where or target_dir.name}）"
            items.append({
                "kind": "sidecar",
                "label": f"S{season:02d}E{episode:02d} 附属文件",
                "current": str(path),
                "target": str(target),
                "current_name": name,
                "target_name": f"{where}/{target_name}" if where else target_name,
                "season": season,
                "episode": episode,
                "reason": reason,
            })
    return items


def _is_junk_file(path: Path):
    """下载残留 / 系统缓存 / 快捷方式等无效文件。"""
    return is_junk_file_name(path.name)


def _is_silent_system_file(path: Path) -> bool:
    """系统缓存文件：整理时完全忽略，既不搬动也不提示删除。"""
    return is_system_junk_file_name(path.name)


def _plan_tv_cleanup(episodes, show_dir, claimed=None, merge_dirs=None):
    """找出剧集目录下可以清理的东西：错位元数据、垃圾文件、空目录、孤儿剧照。

    kind 含义：
    - ``stray``：没有视频的目录里的 tvshow.nfo / 海报等，应移到剧集根目录；
    - ``junk``：下载残留、系统缓存、无对应视频的图片等无效文件，可删除；
    - ``sidecar``：特别篇季图片命名不合规（``season00-poster`` → ``season-specials-poster``）；
    - ``empty_dir``：空目录（含归位/删除后变空的目录），可删除。

    ``merge_dirs``：旧季目录 → 已存在的目标季目录。这些目录的内容将并入目标，
    目录自身随后删除；其中未被分集/附属计划接管的残留文件（如 season.nfo）
    在目标名空闲时跟随移动，撞名时作为冗余删除。
    """
    items = []
    if not show_dir:
        return items
    root = Path(show_dir)
    if not root.is_dir():
        return items

    claimed = {_norm(p) for p in (claimed or ())}
    merge_map = {_norm(k): Path(v) for k, v in (merge_dirs or {}).items()}
    deleted_dirs = set()

    # 现有视频名与集号：用来判断某个剧照是否还有对应视频。
    # 除了库里记录的分集，还要把磁盘上扫到的视频一起算进来——
    # 库里可能还没扫到某个目录，单看数据库会把正常剧照误判成孤儿。
    video_stems = {Path(e["path"]).stem.casefold() for e in episodes}
    tokens = {
        (int(e.get("season_number") or 0), int(e.get("episode_number") or 0))
        for e in episodes if int(e.get("episode_number") or 0) > 0
    }
    for dirpath, dirnames, filenames in os.walk(root):
        # 蓝光原盘/原声 CDs 等附赠目录不参与命名计划，和普通剧集的 Specials 无关
        dirnames[:] = [d for d in dirnames if not is_disc_extras_dir(d)]
        for name in filenames:
            path = Path(name)
            if path.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            video_stems.add(path.stem.casefold())
            found = EPISODE_TOKEN_RE.search(path.stem)
            if found:
                tokens.add((int(found.group(1)), int(found.group(2))))
    specials_exist = any(season == 0 for season, _ in tokens)
    episode_paths = {
        (int(e.get("season_number") or 0), int(e.get("episode_number") or 0)): Path(e["path"])
        for e in episodes if int(e.get("episode_number") or 0) > 0
    }

    def junk_item(path, reason):
        return {
            "kind": "junk", "label": "无效文件", "current": str(path), "target": "",
            "current_name": path.name, "target_name": "（删除）", "reason": reason,
        }

    def stale_duplicate(path):
        """集号剧照在分集目录里已有正式剧照 → 这份是重复残留。

        只按「同集号」判断，不再比较文件大小：重新刮削后剧照往往被压缩成不同
        体积，旧的那份仍是残留（Emby 只认与视频同目录同名的 ``{视频名}-thumb.jpg``）。
        """
        if path.suffix.lower() not in IMAGE_EXT or _norm(path) in claimed:
            return None
        found = EPISODE_TOKEN_RE.search(path.name)
        if not found:
            return None
        key = (int(found.group(1)), int(found.group(2)))
        video = episode_paths.get(key)
        if not video or _norm(video.parent) == _norm(path.parent):
            return None
        try:
            entries = list(video.parent.iterdir())
        except OSError:
            return None
        token = _episode_token_re(*key)
        for other in entries:
            if other.suffix.lower() in IMAGE_EXT and token.search(other.name):
                return other
        return None

    def orphan_image(path):
        """剧照是否已无对应视频：既不是某个视频的附属文件，集号也对不上。"""
        if path.suffix.lower() not in IMAGE_EXT or _norm(path) in claimed:
            return False
        if not THUMB_NAME_RE.search(path.name):
            return False
        stem = THUMB_NAME_RE.sub("", path.name)
        # 季图片（season01-thumb / season-specials-thumb）属于季级图片，不是分集剧照
        if re.match(r"^(?:season|s)[\s._-]*(?:\d{1,2}|specials)$", stem, re.I):
            return False
        if stem.casefold() in video_stems:
            return False
        return not any(_episode_token_re(season, episode).search(stem)
                       for season, episode in tokens)

    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        current = Path(dirpath)
        if any(is_disc_extras_dir(part) for part in current.relative_to(root).parts):
            continue  # 碟片附赠目录里的文件既不清也不数，避免误删/误判空目录
        files = [current / name for name in filenames]

        if current == root:
            # 剧集根目录只清垃圾文件与孤儿图片，不搬文件、不删目录
            for path in files:
                if _is_silent_system_file(path):
                    continue
                if _is_junk_file(path):
                    items.append(junk_item(path, "系统缓存/下载残留，无用"))
                    continue
                specials = SPECIALS_IMAGE_RE.match(path.name)
                if specials:
                    # Emby 只认 season-specials-poster，season00-poster 不会被读取
                    if specials_exist:
                        target = root / f"season-specials-{specials.group(1).lower()}{path.suffix.lower()}"
                        if not target.exists():
                            items.append({
                                "kind": "sidecar", "label": "季图片命名",
                                "current": str(path), "target": str(target),
                                "current_name": path.name,
                                "target_name": target.name,
                                "reason": "特别篇季图片应命名为 season-specials-…（Emby 不识别 season00-…）",
                            })
                        continue
                    items.append(junk_item(
                        path, "没有特别篇视频，Emby 不会读取该图片（特别篇季图片应命名为 season-specials-poster）"))
                    continue
                if orphan_image(path):
                    items.append(junk_item(path, "没有对应视频文件的剧照，Emby 无法关联"))
                    continue
                dup = stale_duplicate(path)
                if dup:
                    items.append(junk_item(
                        path, f"分集目录里已有对应剧照（{dup.name}），此文件为重复残留"))
            continue
        if is_junk_file_name(current.name):
            continue

        is_season_dir = bool(SEASON_DIR_RE.match(current.name)
                            or SPECIAL_DIR_RE.match(current.name))
        videos = [p for p in files if p.suffix.lower() in VIDEO_EXTENSIONS]
        remaining = 1 if videos else 0

        merge_target = None if current == root else merge_map.get(_norm(current))
        if merge_target is not None:
            # 旧季目录将并入已存在的标准季目录：分集与附属文件已由并入计划接管
            # （在 claimed 里），这里只处理剩下的残留文件——目标名空闲就跟随
            # 移动，撞名则作为冗余删除。全部处理完后旧目录变空、可删除。
            for path in files:
                if _is_silent_system_file(path):
                    continue
                if _norm(path) in claimed:
                    continue
                if _is_junk_file(path):
                    items.append(junk_item(path, "系统缓存/下载残留，无用"))
                    continue
                tgt = merge_target / path.name
                if tgt.exists():
                    items.append(junk_item(
                        path, f"并入「{merge_target.name}」时已有同名文件，此份冗余可删除"))
                else:
                    items.append({
                        "kind": "sidecar", "label": "并入季目录",
                        "current": str(path), "target": str(tgt),
                        "current_name": path.name,
                        "target_name": f"{merge_target.name}/{path.name}",
                        "reason": f"目录「{current.name}」将并入「{merge_target.name}」，此文件跟随移动",
                    })
            remaining = 0  # 内容将被清空，旧目录随后可删除
        else:
            for path in files:
                if _is_silent_system_file(path):
                    continue
                if _is_junk_file(path):
                    items.append(junk_item(path, "系统缓存/下载残留，无用"))
                    continue
                if orphan_image(path):
                    items.append(junk_item(path, "没有对应视频文件的剧照，Emby 无法关联"))
                    continue
                dup = stale_duplicate(path)
                if dup:
                    items.append(junk_item(
                        path, f"分集目录里已有对应剧照（{dup.name}），此文件为重复残留"))
                    continue
                if is_season_dir:
                    remaining += 1
                    continue
                if path.suffix.lower() == ".nfo" or TITLE_META_RE.match(path.name):
                    if videos:
                        # 有视频的目录里 season.nfo 属于该季，保持不动
                        remaining += 1
                        continue
                    target = root / path.name
                    if target.exists():
                        remaining += 1
                        continue
                    items.append({
                        "kind": "stray", "label": "错位元数据",
                        "current": str(path), "target": str(target),
                        "current_name": path.name, "target_name": f"根目录/{target.name}",
                        "reason": "剧集元数据应放在剧集根目录（此目录没有视频文件）",
                    })
                    continue
                if path.suffix.lower() in LOOSE_DOC_SUFFIX:
                    items.append(junk_item(path, "无视频目录里的说明文件，无用"))
                    continue
                remaining += 1

        subdirs = [current / name for name in dirnames
                   if not is_disc_extras_dir(name)
                   and str((current / name)) not in deleted_dirs]
        if remaining == 0 and not subdirs and current != root:
            items.append({
                "kind": "empty_dir", "label": "空目录",
                "current": str(current), "target": "",
                "current_name": current.name, "target_name": "（删除）",
                "reason": ("里面的文件归位/删除后变空，可删除" if files
                           else "空文件夹，可删除"),
            })
            deleted_dirs.add(str(current))
    return items


def _plan_tv(title, episodes):
    if not episodes:
        return {"title": title, "items": [], "files": [], "show_dir": "", "folder_target": "",
                "season_dirs": {}, "summary": "没有分集文件"}
    show_dir = _common_dir([e["path"] for e in episodes])
    # 所有分集都在同一个季目录里时，公共父目录是季目录，需要再上溯一级。
    while show_dir and show_dir.parent != show_dir and (
        SEASON_DIR_RE.match(show_dir.name) or SPECIAL_DIR_RE.match(show_dir.name)
    ):
        show_dir = show_dir.parent
    show = folder_name(title.get("title"), title.get("year"), title)
    # 分集文件名不带年份：文档示例为 `Glee S01E01.mp4`（年份只在剧集目录上）
    series = sanitize_name(title.get("title")) or "未命名"
    series = re.sub(r"\s*[(（](?:19|20)\d{2}[)）]\s*$", "", series).strip() or series
    source_root = str(title.get("source_path") or "")
    # 目标剧集目录始终锚定在数据源根下，避免整季文件原本位于下载包目录时
    # 在数据源里再嵌一层（例如 anime/尖-帽-Z的-M法-エ房/尖帽子的魔法工房 (2026)）。
    # 数据源外或无法判定时退回 show_dir.parent，并保持原有边界保护。
    folder_parent = show_dir.parent
    if source_root and within(show_dir, source_root):
        folder_parent = Path(source_root)
    elif source_root and not within(folder_parent, source_root):
        folder_parent = Path(source_root)
    folder_target = folder_parent / show

    # 分集直接放在数据源根目录时，剧集目录就是数据源本身：
    # 既不能改名，也不能按季建目录（会把不同剧混进同一个 Season 目录）。
    # 分集整体位于数据源之外时同样不跨目录移动，避免把文件搬到挂载盘根。
    out_of_source = bool(source_root) and not within(show_dir, source_root)
    blocked = bool(source_root) and (_norm(show_dir) == _norm(source_root) or out_of_source)
    warnings = []
    if out_of_source:
        warnings.append("分集文件位于数据源目录之外，已跳过目录改名与跨目录移动")

    season_dirs = {}
    if not blocked:
        for ep in episodes:
            parent = Path(ep["path"]).parent
            if parent != show_dir:
                season_dirs[str(parent)] = int(ep.get("season_number") or 0)

    seasons = sorted({int(ep.get("season_number") or 0) for ep in episodes})
    # 单季也统一放进 Season 01：Emby 虽然允许扁平（分集直接在剧集目录下），
    # 但统一分层后，将来续订第二季/特别篇时不会因为根目录散集被误判成第 1 季，
    # 也能直接按季显示海报。只有分集直接在数据源根目录（多部剧混在一起，
    # blocked）时才不建季目录。
    split_seasons = not blocked

    # 季目录的规范化位置（剧集目录尚未改名，以当前 show_dir 为基准）
    season_current_target = {
        directory: str(show_dir / season_dir_name(number))
        for directory, number in season_dirs.items()
    }

    items = []
    if blocked and not out_of_source:
        warnings.append("分集直接位于数据源根目录，未重命名剧集目录；建议为每部剧单独建目录")
    elif not blocked and _norm(str(show_dir)) != _norm(str(folder_target)):
        items.append({
            "kind": "folder",
            "label": "剧集目录",
            "current": str(show_dir),
            "target": str(folder_target),
            "current_name": show_dir.name,
            "target_name": folder_target.name,
            "reason": "剧集目录应为「剧名 (年份)」",
        })

    season_targets = {}
    merge_dirs = {}  # 旧季目录 → 已存在的目标季目录（不整目录改名，逐文件并入）
    for directory, season_number in season_dirs.items():
        target = folder_target / season_dir_name(season_number)
        season_targets[directory] = target
        if Path(directory).name != target.name:
            if Path(target).is_dir() and _norm(str(target)) != _norm(directory):
                # 目标季目录已存在（如残留的「Season 1」+ 规范的「Season 01」并存）：
                # 整目录改名必然撞名失败，改为把旧目录里的分集逐个并入、旧目录清空后删除。
                merge_dirs[directory] = target
            else:
                items.append({
                    "kind": "season",
                    "label": "季目录",
                    "current": directory,
                    "target": str(target),
                    "current_name": Path(directory).name,
                    "target_name": target.name,
                    "reason": f"第 {season_number} 季目录应为「{target.name}」",
                })

    files = []
    for ep in episodes:
        old = Path(ep["path"])
        season = int(ep.get("season_number") or 0)
        number = int(ep.get("episode_number") or 0)
        cur_dir = old.parent

        # 位置：已在季目录里的文件交给「季目录改名」负责；
        # 目标季目录已存在（合并场景）时逐文件移入既有目录。
        # 散在多季剧集根目录的文件需要归入对应季目录。
        if str(cur_dir) in season_current_target:
            target_dir = Path(season_current_target[str(cur_dir)])
            moved = str(cur_dir) in merge_dirs
        elif split_seasons:
            target_dir = show_dir / season_dir_name(season)
            moved = _norm(target_dir) != _norm(cur_dir)
        else:
            target_dir = cur_dir
            moved = False

        if number <= 0:
            files.append({"path": str(old), "new_name": old.name, "episode": 0,
                          "season": season, "unknown": True, "target_dir": str(cur_dir)})
            continue
        new_name = old.name if out_of_source else episode_file_name(
            series, season, number, ep.get("title"), old.suffix)
        # 标题里标点/空格写法不同（刮削入库时会规范化）不算不符合规则，保留原文件名
        if new_name != old.name and _same_name(Path(new_name).stem, old.stem):
            new_name = old.name
        files.append({"path": str(old), "new_name": new_name,
                      "season": season, "episode": number, "unknown": False,
                      "target_dir": str(target_dir)})
        renamed = new_name != old.name
        if not renamed and not moved:
            continue
        reasons = []
        if renamed:
            if re.search(r"[\[【][^\]】]*[\]】]", old.name):
                reasons.append("文件名含发布组/压制标记，应改为 Emby 标准格式")
            else:
                reasons.append("文件名应为「剧名 - SxxExx - 分集标题」（不带年份）")
        if moved:
            if str(cur_dir) in merge_dirs:
                reasons.append(f"目录「{Path(cur_dir).name}」应并入已存在的「{target_dir.name}」")
            elif len(seasons) > 1:
                reasons.append(f"多季剧集需按季分目录，应归入「{season_dir_name(season)}」")
            else:
                reasons.append(
                    f"单季也放进季目录（为后续季预留），应归入「{season_dir_name(season)}」")
        items.append({
            "kind": "move" if moved else "file",
            "label": f"S{season:02d}E{number:02d}",
            "current": str(old),
            "target": str(target_dir / new_name),
            "current_name": old.name,
            # 移动项带上目标季目录，方便在列表里看出文件会被放到哪里
            "target_name": new_name if not moved else f"{season_dir_name(season)}/{new_name}",
            "season": season,
            "episode": number,
            "reason": "；".join(reasons),
        })

    # 附属文件（nfo/字幕/剧照）同样要跟随分集归位，否则季目录里只有视频
    sidecar_items = _plan_tv_sidecars(files, season_dirs, show_dir)
    items += sidecar_items
    # 空目录 / 无效文件 / 放错层级的剧集元数据 / 没有视频的孤儿图片。
    # 已计划移动的分集（并入既有季目录等）也视为「会离开当前目录」，
    # 让旧目录在全部内容处理完后能被识别为空目录删除。
    claimed = [i["current"] for i in sidecar_items]
    claimed += [f["path"] for f in files
                if _norm(f["target_dir"]) != _norm(str(Path(f["path"]).parent))]
    if not blocked:
        items += _plan_tv_cleanup(
            episodes, show_dir, claimed=claimed, merge_dirs=merge_dirs
        )

    unknown = sum(1 for f in files if f["unknown"])
    if unknown:
        warnings.append(f"有 {unknown} 个文件集号未知，已跳过重命名")
    return {
        "title": title, "items": items, "files": files,
        "show_dir": str(show_dir), "folder_target": str(folder_target),
        "season_dirs": season_dirs, "warnings": warnings,
    }


def _title_art_paths(title):
    """库里为这部电影登记过的图片路径（标题级字段 + media_images）。"""
    paths = [title.get("poster_path"), title.get("fanart_path"), title.get("banner_path")]
    try:
        with connect() as conn:
            rows = conn.execute(
                "SELECT local_path FROM media_images WHERE owner_type='title' AND owner_id=?",
                (title.get("id"),),
            ).fetchall()
        paths += [row["local_path"] for row in rows]
    except Exception:
        pass
    return [p for p in paths if p]


def _movie_folder_peers(folder_dir, own_paths):
    """目录里是否还混着别的电影视频。

    一部电影独占一个目录时才能整体改名；若目录里还有别的视频，整体改名会把
    别人的文件一起带走，下一部再刮削时原路径就不存在了。
    """
    own = {_norm(p) for p in own_paths}
    try:
        entries = list(folder_dir.iterdir())
    except OSError:
        return []
    return [e for e in entries
            if e.is_file() and e.suffix.lower() in VIDEO_EXTENSIONS
            and _norm(e) not in own]


def _plan_movie(title, files):
    items = []
    warnings = []
    if not files:
        return {"title": title, "items": [], "files": [], "show_dir": "",
                "folder_target": "", "season_dirs": {}, "warnings": ["没有视频文件"]}
    show = folder_name(clean_title(title.get("title")), title.get("year"), title)
    parents = sorted({str(Path(f["path"]).parent) for f in files})
    single = len(files) == 1
    folder_dir = Path(parents[0]) if len(parents) == 1 else None
    source_root = Path(title["source_path"]) if title.get("source_path") else None

    # 视频直接躺在媒体库根目录（还没建自己的电影目录）：
    # 不能把媒体库根目录当成「电影目录」去改名，否则会试图重命名整个库。
    # 正确做法是新建「片名 (年份)/」再把视频与同前缀的附属文件搬进去。
    bare = bool(folder_dir and source_root and _norm(folder_dir) == _norm(source_root))

    # 系列电影里的每一部都按单片管理：电影目录必须直接放在媒体库根目录，
    # 刮削时多建的「XX（系列）」层要拍平，否则 Emby 会把合集目录当成一层分类。
    flatten = bool(folder_dir and source_root and not bare
                   and _norm(folder_dir.parent) != _norm(source_root))
    base = source_root if (flatten or bare) else (folder_dir.parent if folder_dir else None)
    # 影片位于数据源之外时，目标目录一律锚定数据源根，禁止写到挂载盘上层。
    if source_root and folder_dir and not within(folder_dir, source_root):
        base = source_root
    folder_target = (base / show) if base else None

    # 一个目录里混着多部电影时，绝不能把整个目录改名成当前这部：
    # 那样会把别人的视频一起带走，下一部再刮削时原路径就不存在了。
    # 改为「新建本部电影目录 → 只搬本部文件 → 原目录仅剩垃圾时再清理」。
    shared = False
    if folder_dir and not bare:
        shared = bool(_movie_folder_peers(folder_dir, [f["path"] for f in files]))

    if shared and folder_target and _norm(folder_dir) != _norm(folder_target):
        items.append({
            "kind": "new_folder",
            "label": "电影目录",
            "current": str(folder_dir),
            "target": str(folder_target),
            "current_name": folder_dir.name,
            "target_name": show,
            "reason": "该目录混有多部电影，不能整目录改名；新建本部目录后只移入本部文件",
        })
    elif folder_dir and not bare and _norm(folder_dir) != _norm(folder_target):
        target_name = f"媒体库根目录/{show}" if flatten else show
        items.append({
            "kind": "folder",
            "label": "电影目录",
            "current": str(folder_dir),
            "target": str(folder_target),
            "current_name": folder_dir.name,
            "target_name": target_name,
            "reason": ("电影目录应直接放在媒体库根目录，不保留合集/系列层"
                       if flatten else "电影目录应为「电影名 (年份)」"),
        })

    # 合集层本身：被本部电影引用的海报/背景图搬进电影目录，其余无归属的删掉，
    # 清空后连目录一起删。共享目录改用「新建+移入」，此刻合集层还不为空，跳过。
    if flatten and shared:
        warnings.append("该目录混有多部电影，已改为新建目录并移入本部文件；合集层暂不处理")
    elif flatten:
        layer = folder_dir.parent
        if COLLECTION_DIR_RE.search(layer.name):
            referenced = {
                _norm(p) for p in _title_art_paths(title)
                if _norm(Path(p).parent) == _norm(layer)
            }
            try:
                entries = sorted(layer.iterdir())
            except OSError:
                entries = []
            for entry in entries:
                if _is_silent_system_file(entry):
                    continue
                if entry.is_dir() or entry.suffix.lower() in VIDEO_EXTENSIONS:
                    continue
                if _norm(entry) in referenced:
                    items.append({
                        "kind": "stray", "label": "合集层图片",
                        "current": str(entry), "target": str(folder_dir / entry.name),
                        "current_name": entry.name,
                        "target_name": f"{show}/{entry.name}",
                        "reason": "该图片只属于本部电影，应放进电影目录（合集层取消）",
                    })
                    continue
                items.append({
                    "kind": "junk", "label": "合集层文件",
                    "current": str(entry), "target": "",
                    "current_name": entry.name, "target_name": "（删除）",
                    "reason": "系列层取消后无归属（海报/nfo 已随各电影目录保存）",
                })
            items.append({
                "kind": "empty_dir", "label": "合集目录",
                "current": str(layer), "target": "",
                "current_name": layer.name, "target_name": "（删除）",
                "reason": "系列电影应各自平铺在媒体库根目录，该层清空后可删除",
            })
        else:
            warnings.append(
                f"电影目录外还有一层「{layer.name}」，将拍平到媒体库根目录")

    planned = []
    used = set()
    for index, row in enumerate(files, start=1):
        old = Path(row["path"])
        qualifier = "" if single else _file_tech_hint(old.name)
        if not single and not qualifier:
            qualifier = f"Part {index}"
        base = show + (f" - {sanitize_name(qualifier)}" if qualifier else "")
        new_name = base + old.suffix
        if new_name in used:
            new_name = f"{base} - Part {index}{old.suffix}"
        used.add(new_name)
        planned.append({"path": str(old), "new_name": new_name, "episode": 0,
                        "season": 0, "unknown": False})
        if (bare or shared) and folder_target:
            target = folder_target / new_name
        else:
            target = old.parent / new_name
        if new_name != old.name or ((bare or shared) and target.parent != old.parent):
            items.append({
                # 裸文件 / 共享目录都要「新建目录并移入」，与真正的文件改名区分开
                "kind": "move" if (bare or shared) else "file",
                "label": "电影文件",
                "current": str(old),
                "target": str(target),
                "current_name": old.name,
                "target_name": (f"{show}/{new_name}" if (bare or shared) else new_name),
                "reason": ("电影没有独立目录，应新建「电影名 (年份)」目录并移入" if bare
                           else "同一目录混有多部电影，只把本部文件移入新建目录" if shared
                           else "电影文件应为「电影名 (年份)」"),
            })
        # 裸文件 / 共享目录里本部电影的 nfo / 字幕 / 剧照同前缀一起搬进新目录
        if (bare or shared) and folder_target:
            try:
                siblings = sorted(old.parent.glob(glob.escape(old.stem) + "*.*"))
            except OSError:
                siblings = []
            for extra in siblings:
                if extra == old or not extra.is_file():
                    continue
                tail = extra.name[len(old.stem):]
                if not SIDECAR_TAIL_RE.match(tail):
                    continue
                tail = _localized_sub_tail(extra, tail)
                sidecar_target = folder_target / (Path(new_name).stem + tail)
                # 共享目录里另一部电影已就位时，本部附属文件可能恰好已在目标位置：
                # 不能生成 current==target 的幽灵项，否则 check 说要整理、apply 又说无需整理。
                if _norm(extra) == _norm(sidecar_target):
                    continue
                items.append({
                    "kind": "sidecar",
                    "label": "附属文件",
                    "current": str(extra),
                    "target": str(sidecar_target),
                    "current_name": extra.name,
                    "target_name": f"{show}/{Path(new_name).stem}{tail}",
                    "reason": "nfo/字幕/剧照应与视频同目录（新建的电影目录）",
                })
    # 校验原目录：本部文件搬走后，剩下的如果是下载/系统残留，列入清理项；
    # 若除垃圾外什么都没有且目录不再改名（共享目录场景），连空目录一起清掉。
    # 删除类默认不在刮削后自动执行，需人工在整理确认里勾选。
    check_dir = folder_dir if (folder_dir and not bare and folder_dir.is_dir()) else None
    if check_dir:
        moving = {_norm(i["current"]) for i in items
                  if i["kind"] in ("move", "sidecar", "file")}
        try:
            entries = sorted(check_dir.iterdir())
        except OSError:
            entries = []
        rest, junk_entries = [], []
        for entry in entries:
            if _is_silent_system_file(entry):
                continue
            if _norm(entry) in moving:
                continue
            if entry.is_file() and _is_junk_file(entry):
                junk_entries.append(entry)
            else:
                rest.append(entry)
        for entry in junk_entries:
            items.append({
                "kind": "junk", "label": "目录垃圾",
                "current": str(entry), "target": "",
                "current_name": entry.name, "target_name": "（删除）",
                "reason": "下载/系统残留，目录里已无对应视频",
            })
        # 整目录改名时目录内文件会随目录一起走，不算「剩下」
        remaining = [] if any(i["kind"] == "folder" for i in items) else rest
        if not remaining and junk_entries:
            warnings.append("目录里除垃圾文件外已无其他内容，可在整理确认里勾选清理")

    return {
        "title": title, "items": items, "files": planned,
        "show_dir": str(folder_target if (bare or shared) else folder_dir) if (folder_dir or bare) else "",
        "folder_target": str(folder_target) if folder_target else "",
        "season_dirs": {}, "warnings": warnings,
    }


def build_plan(media_id):
    title, files = _load(media_id)
    if title.get("locked"):
        # 已锁定条目不进整理计划，避免「整理全库」破坏已整理好的资源。
        return {
            "title": title, "items": [], "files": [],
            "show_dir": "", "folder_target": "", "season_dirs": {},
            "warnings": ["已锁定，跳过整理"], "reason": "已锁定",
        }
    plan = _plan_movie(title, files) if title.get("media_type") == "movie" else _plan_tv(title, files)
    # 最后一道边界：任何越出数据源的操作都不允许进入预览/执行列表。
    root = title.get("source_path")
    if root:
        kept = []
        dropped = 0
        for item in plan.get("items") or []:
            target = item.get("target")
            if target and not within(target, root):
                dropped += 1
                continue
            kept.append(item)
        if dropped:
            plan["items"] = kept
            plan.setdefault("warnings", []).append(
                f"已跳过 {dropped} 项目标位于数据源之外的整理操作")
        plan["season_dirs"] = {
            directory: number for directory, number in (plan.get("season_dirs") or {}).items()
            if within(directory, root)
        }
        for f in plan.get("files") or []:
            if not within(f.get("target_dir"), root):
                f["target_dir"] = str(root)
    return plan


def check_media(media_id):
    """Return the Emby naming diff for one title (read-only)."""
    plan = build_plan(media_id)
    title = plan["title"]
    # 兜底：任何 current==target 的项都不是实际改动，不能拿去弹「需要整理」通知。
    # junk/empty_dir 的 target 为空，是待人工确认的删除项，不在此过滤。
    items = [i for i in plan["items"]
             if not (i.get("target") and _norm(i.get("current")) == _norm(i["target"]))]
    return {
        "media_id": media_id,
        "media_type": title.get("media_type"),
        "title": title.get("title"),
        "year": title.get("year") or "",
        "ok": not items,
        "items": items,
        "counts": {
            "folder": sum(1 for i in items if i["kind"] in ("folder", "new_folder")),
            "season": sum(1 for i in items if i["kind"] == "season"),
            "move": sum(1 for i in items if i["kind"] == "move"),
            "file": sum(1 for i in items if i["kind"] == "file"),
            "sidecar": sum(1 for i in items if i["kind"] == "sidecar"),
            "stray": sum(1 for i in items if i["kind"] == "stray"),
            "junk": sum(1 for i in items if i["kind"] == "junk"),
            "empty_dir": sum(1 for i in items if i["kind"] == "empty_dir"),
        },
        "warnings": plan.get("warnings") or [],
    }


def _same_file_content(src: Path, dst: Path) -> bool:
    """判断两个文件是否是同一份内容（同 inode / 大小+采样哈希一致）。

    「日常」这类资源的目录里同时存在 `xxx-hash.mkv`（DB 指向）和 `xxx.mkv`
    （命名目标），二者字节完全相同。若按字面判为「目标已存在」冲突，整批
    重命名都会被拒绝。这里用 samefile + 大小 + 头/中/尾采样哈希低开销确认
    内容一致，供预检把这类项从冲突降级为「去重替换」。
    """
    try:
        if not src.is_file() or not dst.is_file():
            return False
        if os.path.samefile(src, dst):
            return True
        size = src.stat().st_size
        if size != dst.stat().st_size:
            return False
        import hashlib
        chunk = 1 << 20  # 1MB

        def _sample_digest(path: Path):
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                if size <= chunk * 8:
                    for block in iter(lambda: fh.read(chunk), b""):
                        h.update(block)
                else:
                    h.update(fh.read(chunk))
                    fh.seek(max(0, size // 2 - chunk // 2))
                    h.update(fh.read(chunk))
                    fh.seek(max(0, size - chunk))
                    h.update(fh.read(chunk))
            return h.digest()

        return _sample_digest(src) == _sample_digest(dst)
    except OSError:
        return False


def _safe_rename(src: Path, dst: Path):
    """Rename that also handles case-only changes on case-insensitive filesystems."""
    if src == dst:
        return False
    if dst.exists():
        if str(src).lower() == str(dst).lower():
            temp = src.with_name(src.name + ".emmm-tmp")
            src.rename(temp)
            temp.rename(dst)
            return True
        raise FileExistsError(f"目标已存在：{dst}")
    src.rename(dst)
    return True


def _rename_sidecars(src: Path, dst: Path):
    """Move .nfo / 字幕 / -thumb.jpg that share the video's stem."""
    if src.stem == dst.stem:
        return []
    moved = []
    candidates = []
    for pattern in (glob.escape(src.stem) + ".*", glob.escape(src.stem) + "-*.*"):
        try:
            candidates += list(src.parent.glob(pattern))
        except OSError:
            continue
    for path in candidates:
        if path == src or not path.is_file():
            continue
        tail = path.name[len(src.stem):]
        if not SIDECAR_TAIL_RE.match(tail):
            continue
        target = dst.parent / (dst.stem + _localized_sub_tail(path, tail))
        try:
            _safe_rename(path, target)
            moved.append(str(target))
        except OSError:
            continue
    return moved


def _replace_prefix(value, pairs):
    """Apply all (old_prefix, new_prefix) replacements, deepest first."""
    text = str(value or "")
    for old, new in pairs:
        if text == old:
            text = new
        elif text.startswith(old + os.sep):
            text = new + text[len(old):]
    return text


def _relative(path_str, source_root):
    try:
        return str(Path(path_str).relative_to(Path(source_root)))
    except (ValueError, OSError):
        return path_str


def _remote_write_blocked(show_dir):
    """网盘/网络挂载默认只读：避免在远端批量改名/移动/删除。"""
    if not show_dir:
        return ""
    from db import get_settings
    from video_scanner import remote_fs_type
    fs = remote_fs_type(show_dir)
    if not fs:
        return ""
    if str(get_settings().get("allow_remote_write") or "0") == "1":
        return ""
    return (f"该目录位于网络挂载（{fs}），默认只读，未做任何改动。"
            "如需在网盘上整理，请在设置里打开「允许整理网络挂载」。")


def apply_media(media_id, selected=None):
    """Rename the selected entries to Emby-compliant names and sync the DB."""
    plan = build_plan(media_id)
    title = plan["title"]
    blocked = _remote_write_blocked(plan.get("show_dir"))
    if blocked:
        raise RuntimeError(blocked)
    items = plan["items"]
    if not items:
        return {"ok": True, "renamed": [], "skipped": [], "errors": [], "message": "命名已符合 Emby 规则"}

    chosen_paths = {str(p) for p in (selected or [])}
    def chosen(item):
        return not chosen_paths or item["current"] in chosen_paths

    folder_item = next((i for i in items if i["kind"] == "folder" and chosen(i)), None)
    new_folder_items = {i["target"]: i for i in items
                        if i["kind"] == "new_folder" and chosen(i)}
    season_items = {i["current"]: i for i in items if i["kind"] == "season" and chosen(i)}
    file_items = {i["current"]: i for i in items if i["kind"] in ("file", "move") and chosen(i)}
    sidecar_items = {i["current"]: i for i in items if i["kind"] == "sidecar" and chosen(i)}
    stray_items = {i["current"]: i for i in items if i["kind"] == "stray" and chosen(i)}
    junk_items = {i["current"]: i for i in items if i["kind"] == "junk" and chosen(i)}
    empty_items = {i["current"]: i for i in items if i["kind"] == "empty_dir" and chosen(i)}
    media_type = title.get("media_type")

    show_dir = Path(plan["show_dir"]) if plan["show_dir"] else None
    folder_target = Path(plan["folder_target"]) if folder_item else show_dir
    season_targets = {}
    for directory, number in (plan["season_dirs"] or {}).items():
        if directory in season_items:
            # 季目录先于剧集目录改名，目标必须落在“当前”剧集目录内，
            # 否则父目录尚未改名，rename 会因目标父路径不存在而失败。
            season_targets[directory] = show_dir / season_dir_name(number)

    # 选中「归入季目录」时，源文件所在的旧季目录必须一并规范化，否则会出现两个同季目录。
    for path, item in file_items.items():
        src_dir = Path(path).parent
        if _norm(Path(item["target"]).parent) == _norm(src_dir):
            continue
        number = (plan["season_dirs"] or {}).get(str(src_dir))
        if number is not None:
            target_dir = show_dir / season_dir_name(number)
            # 目标季目录已存在（合并场景）：旧目录不能改名过去，分集由 move 项
            # 直接并入既有目录，之后旧目录按空目录删除。
            if target_dir.exists():
                continue
            season_targets.setdefault(str(src_dir), target_dir)

    # 冲突预检：目标已存在且不是同一文件 → 拒绝。
    # 例外：目标与源是同一份内容（如 hash 后缀副本 vs 干净名副本），
    # 这种不是真冲突，降级为「去重」——保留规范名文件、删掉冗余源副本、DB 指向规范名。
    conflicts = []
    duplicate_targets = {}  # current → target（目标已存在且内容一致）
    merge_folders = {}      # current → target（目标目录已存在：改为并入，不整目录改名）
    for item in items:
        if not chosen(item):
            continue
        if item["kind"] in ("junk", "empty_dir", "new_folder"):
            continue
        if item["kind"] == "season":
            dst = season_targets[item["current"]]
        else:
            dst = Path(item["target"])
        src = Path(item["current"])
        if dst.exists() and str(dst).lower() != str(src).lower():
            if item["kind"] in ("file", "move") and _same_file_content(src, dst):
                duplicate_targets[item["current"]] = str(dst)
            elif item["kind"] in ("folder", "season") and dst.is_dir():
                # 目标「片名 (年份)/」已存在（常见于之前刮削只写了海报/NFO）：
                # 不能整目录改名过去，否则会一次阻断所有文件；改为把本部文件
                # 直接搬进现有目录，已有的封面、演员图全部保留。
                merge_folders[item["current"]] = str(dst)
            else:
                conflicts.append(f"{dst} 已存在")
    if conflicts:
        return {"ok": False, "renamed": [], "skipped": [], "errors": conflicts,
                "message": "存在同名目标，未执行任何重命名"}

    renamed, errors, sidecars = [], [], []
    deduplicated = []  # 同内容冗余副本：源已删除，DB 指向已存在的规范名目标
    file_moves = {}   # 原路径 → 当前路径（可能已改名）
    dir_alias = {}    # 旧季目录 → 改名后的季目录
    sidecar_moves = {}  # 附属文件原路径 → 当前路径
    stray_moves = {}  # 错位元数据原路径 → 归位后路径
    removed_files = []  # 已删除的无效文件
    removed_dirs = []   # 已删除的空目录
    skipped = []

    # 0) 同内容冗余副本：目标规范名已存在且与源字节一致（如 xxx-hash.mkv → xxx.mkv）。
    # 不做物理改名，直接删掉源副本，让 DB 指向已有目标——等价于一次无损重命名。
    for src_str, dst_str in duplicate_targets.items():
        src, dst = Path(src_str), Path(dst_str)
        if not src.is_file():
            continue
        try:
            trashed = trash_paths(
                [src], workers=1, label="移到废纸篓",
                before={"kind": "dedup", "from": src_str, "to": dst_str})
            if trashed["deleted"]:
                deduplicated.append(src_str)
                file_moves[src_str] = dst_str
                renamed.append({"kind": "dedup", "from": src_str, "to": dst_str})
            else:
                errors.append(f"删除冗余副本 {src.name}：" + ("；".join(r for _, r in trashed["errors"]) or "未移入废纸篓"))
        except OSError as exc:
            errors.append(f"删除冗余副本 {src.name}：{exc}")
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
                raise
            errors.append(f"删除冗余副本 {src.name} 被拦截：{type(exc).__name__}")
        # 副本的侧车文件（nfo/字幕/剧照）同样与规范名那份一致时一并清掉，避免残留垃圾。
        if src_str in file_moves:
            for tail_path in list(src.parent.glob(glob.escape(src.stem) + "*")):
                if tail_path == src or not tail_path.is_file():
                    continue
                if not SIDECAR_TAIL_RE.match(tail_path.name[len(src.stem):]):
                    continue
                peer = dst.parent / (dst.stem + tail_path.name[len(src.stem):])
                if peer.is_file() and peer.resolve() != tail_path.resolve():
                    try:
                        trash_paths([tail_path], workers=1, label="移到废纸篓")
                    except OSError:
                        pass
    for src_str in duplicate_targets:
        file_items.pop(src_str, None)

    # 1) 同目录内改名（先做，避免目录改名后路径失效）
    for path, item in file_items.items():
        src = Path(path)
        dst = Path(item["target"])
        if _norm(dst.parent) != _norm(src.parent) or src.name == dst.name:
            continue
        try:
            if _safe_rename(src, dst):
                if media_type == "movie":
                    sidecars += _rename_sidecars(src, dst)
                file_moves[str(src)] = str(dst)
                renamed.append({"kind": "file", "from": str(src), "to": str(dst)})
        except OSError as exc:
            errors.append(f"{src.name} → {dst.name}：{exc}")

    dir_moves = []
    # 2) 季目录改名（跨目录移动的目标目录必须先就位）
    for directory, dst in season_targets.items():
        src = Path(directory)
        if src.name == dst.name:
            continue
        if str(src) in merge_folders and dst.is_dir():
            # 目标季目录已存在：分集按 item["target"] 直接并入，不整目录改名
            skipped.append(f"季目录 {dst.name} 已存在，分集并入现有目录")
            continue
        try:
            if _safe_rename(src, dst):
                dir_alias[str(src)] = str(dst)
                dir_moves.append((str(src), str(dst)))
                renamed.append({"kind": "season", "from": str(src), "to": str(dst)})
        except OSError as exc:
            errors.append(f"{src.name} → {dst.name}：{exc}")

    # 2.5) 共享目录先建好本部电影目录，再在后面只搬本部文件进去
    created_dirs = []
    for target in new_folder_items:
        dst = Path(target)
        if dst.exists():
            continue
        try:
            dst.mkdir(parents=True, exist_ok=True)
            created_dirs.append(str(dst))
            renamed.append({"kind": "new_folder", "from": "", "to": str(dst)})
        except OSError as exc:
            errors.append(f"创建目录 {dst.name}：{exc}")

    # 3) 跨目录移动：把散落在剧集根目录的分集归入 Season NN
    for path, item in file_items.items():
        src = Path(path)
        dst = Path(item["target"])
        if _norm(dst.parent) == _norm(src.parent):
            continue
        cur = Path(file_moves.get(str(src), str(src)))
        cur = Path(dir_alias.get(str(cur.parent), str(cur.parent))) / cur.name
        if _norm(cur) == _norm(dst):
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if _safe_rename(cur, dst):
                if media_type == "movie":
                    sidecars += _rename_sidecars(cur, dst)
                file_moves[str(src)] = str(dst)
                renamed.append({"kind": "move", "from": str(cur), "to": str(dst)})
        except OSError as exc:
            errors.append(f"{cur.name} → {dst.name}：{exc}")

    # 3.5) 附属文件（nfo / 字幕 / 剧照）跟随分集落进对应的季目录
    for path, item in sidecar_items.items():
        src = Path(path)
        cur = Path(dir_alias.get(str(src.parent), str(src.parent))) / src.name
        dst = Path(item["target"])
        if _norm(cur) == _norm(dst):
            continue
        if not cur.is_file():
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                # 目标已有同名文件，保留原文件，避免相互覆盖
                continue
            if _safe_rename(cur, dst):
                sidecar_moves[str(src)] = str(dst)
                sidecars.append(str(dst))
                renamed.append({"kind": "sidecar", "from": str(cur), "to": str(dst)})
        except OSError as exc:
            errors.append(f"{cur.name} → {dst.name}：{exc}")

    # 3.6) 错位的剧集元数据（tvshow.nfo / 海报）搬回剧集根目录
    for path, item in stray_items.items():
        src = Path(path)
        cur = Path(dir_alias.get(str(src.parent), str(src.parent))) / src.name
        dst = Path(item["target"])
        if not cur.is_file() or _norm(cur) == _norm(dst):
            continue
        try:
            if dst.exists():
                skipped.append(f"{dst} 已存在，保留 {cur}")
                continue
            _safe_rename(cur, dst)
            stray_moves[str(src)] = str(dst)
            renamed.append({"kind": "stray", "from": str(cur), "to": str(dst)})
        except OSError as exc:
            errors.append(f"{cur.name} → {dst.name}：{exc}")

    # 3.7) 删除无效文件（下载残留、系统缓存等）
    for path in junk_items:
        src = Path(path)
        cur = Path(dir_alias.get(str(src.parent), str(src.parent))) / src.name
        if not cur.is_file():
            continue
        try:
            trashed = trash_paths([cur], workers=1, label="移到废纸篓",
                                  before={"kind": "junk", "path": str(cur)})
            if trashed["deleted"]:
                removed_files.append(str(cur))
                renamed.append({"kind": "junk", "from": str(cur), "to": ""})
            else:
                errors.append(f"删除 {cur.name}：" + ("；".join(r for _, r in trashed["errors"]) or "未移入废纸篓"))
        except OSError as exc:
            errors.append(f"删除 {cur.name}：{exc}")
        except BaseException as exc:
            # 外部删除守卫（沙箱 sitecustomize 等）会抛 SystemExit，
            # 不能让它带崩整个服务；记成错误继续处理后面的文件。
            if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
                raise
            errors.append(f"删除 {cur.name} 被拦截：{type(exc).__name__}")

    # 3.8) 删除空目录（由深到浅，父目录随后才能删掉）
    for path in sorted(empty_items, key=lambda p: str(p).count(os.sep), reverse=True):
        src = Path(path)
        cur = Path(dir_alias.get(str(src.parent), str(src.parent))) / src.name
        if not cur.is_dir():
            continue
        try:
            cur.rmdir()
            removed_dirs.append(str(cur))
            renamed.append({"kind": "empty_dir", "from": str(cur), "to": ""})
        except OSError:
            skipped.append(f"{cur.name} 非空，未删除")
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
                raise
            skipped.append(f"{cur.name} 删除被拦截：{type(exc).__name__}")

    # 4) 剧集/电影目录改名或搬到上一层（最后执行，内部文件随之移动）
    if folder_item and show_dir:
        dst = Path(folder_item["target"])
        if _norm(show_dir) != _norm(dst):
            if str(show_dir) in merge_folders and dst.is_dir():
                # 同名目标目录已存在（常见：之前刮削只写了海报/NFO）：
                # 上面的文件移动已经把视频/侧车文件并入目标，这里只跳过目录改名，
                # 并把搬空的源目录清掉，避免留下一个空壳目录反复被检查出来。
                skipped.append(f"目标目录 {dst.name} 已存在，已并入现有目录（保留原有封面/NFO）")
                try:
                    if show_dir.is_dir() and not any(show_dir.iterdir()):
                        show_dir.rmdir()
                        removed_dirs.append(str(show_dir))
                except OSError:
                    pass
            else:
                try:
                    if _safe_rename(show_dir, dst):
                        dir_moves.append((str(show_dir), str(dst)))
                        renamed.append({"kind": "folder", "from": str(show_dir), "to": str(dst)})
                except OSError as exc:
                    errors.append(f"{show_dir.name} → {dst.name}：{exc}")

    # 4.5) 合集/系列层：电影目录搬走后才变空，这里再试一次删除
    for path in sorted(empty_items, key=lambda p: str(p).count(os.sep), reverse=True):
        if path in removed_dirs:
            continue
        src = Path(path)
        cur = Path(dir_alias.get(str(src.parent), str(src.parent))) / src.name
        if not cur.is_dir() or cur == Path(show_dir or ""):
            continue
        try:
            cur.rmdir()
            removed_dirs.append(str(cur))
            renamed.append({"kind": "empty_dir", "from": str(cur), "to": ""})
            skipped = [s for s in skipped if not s.startswith(f"{cur.name} 非空")]
        except OSError:
            skipped.append(f"{cur.name} 非空，未删除")

    if not renamed:
        return {"ok": not errors, "renamed": [], "skipped": skipped, "errors": errors,
                "message": "没有需要整理的项" if not errors else "整理失败"}

    # 目录先季后剧集，前缀替换顺序与之一致。
    prefix_pairs = sorted(dir_moves, key=lambda p: len(p[0]), reverse=True)
    source_root = title.get("source_path") or ""

    with connect() as conn:
        table = "movie_files" if media_type == "movie" else "tv_episodes"
        if media_type == "movie":
            rows = conn.execute(
                "SELECT id, path FROM movie_files WHERE title_id=?", (media_id,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, path, still_path, has_nfo FROM tv_episodes WHERE title_id=?",
                (media_id,),
            ).fetchall()
        for row in rows:
            new_path = file_moves.get(row["path"], row["path"])
            new_path = _replace_prefix(new_path, prefix_pairs)
            if media_type == "movie":
                has_nfo = 1 if Path(new_path).with_suffix(".nfo").is_file() else 0
                if new_path == row["path"]:
                    continue
                conn.execute(
                    "UPDATE movie_files SET path=?, rel_path=?, has_nfo=?, updated_at=? "
                    "WHERE id=?",
                    (new_path, _relative(new_path, source_root), has_nfo, _now(), row["id"]),
                )
                continue
            # 分集：路径变化、nfo 是否就位、剧照路径都要跟着更新
            still = sidecar_moves.get(row["still_path"], row["still_path"])
            has_nfo = 1 if Path(new_path).with_suffix(".nfo").is_file() else 0
            if (new_path == row["path"] and still == row["still_path"]
                    and has_nfo == (row["has_nfo"] or 0)):
                continue
            conn.execute(
                "UPDATE tv_episodes SET path=?, rel_path=?, still_path=?, has_nfo=?, "
                "updated_at=? WHERE id=?",
                (new_path, _relative(new_path, source_root), still, has_nfo,
                 _now(), row["id"]),
            )
        # 附属文件（剧照等）单独挪动时，媒体库里的路径也要跟着走
        for old, new in sidecar_moves.items():
            conn.execute(
                "UPDATE media_images SET local_path=? WHERE local_path=?", (new, old)
            )
            conn.execute(
                "UPDATE tv_episodes SET still_path=? WHERE still_path=?", (new, old)
            )
        # 错位的 tvshow.nfo / 海报归位后同步记录
        for old, new in stray_moves.items():
            conn.execute(
                "UPDATE media_images SET local_path=? WHERE local_path=?", (new, old)
            )
            conn.execute(
                "UPDATE tv_seasons SET poster_path=? WHERE poster_path=? AND title_id=?",
                (new, old, media_id),
            )
            conn.execute(
                "UPDATE media_titles SET "
                "poster_path=CASE WHEN poster_path=? THEN ? ELSE poster_path END, "
                "fanart_path=CASE WHEN fanart_path=? THEN ? ELSE fanart_path END, "
                "banner_path=CASE WHEN banner_path=? THEN ? ELSE banner_path END WHERE id=?",
                (old, new, old, new, old, new, media_id),
            )
        # 艺术图 / 剧照 / 季海报路径同步
        for old, new in prefix_pairs:
            conn.execute(
                "UPDATE media_titles SET poster_path=REPLACE(poster_path,?,?),"
                "fanart_path=REPLACE(fanart_path,?,?),banner_path=REPLACE(banner_path,?,?) "
                "WHERE id=?",
                (old, new, old, new, old, new, media_id),
            )
            conn.execute(
                "UPDATE media_images SET local_path=REPLACE(local_path,?,?) WHERE local_path LIKE ?",
                (old, new, old + os.sep + "%"),
            )
            conn.execute(
                "UPDATE tv_seasons SET poster_path=REPLACE(poster_path,?,?) WHERE title_id=?",
                (old, new, media_id),
            )
            conn.execute(
                "UPDATE tv_episodes SET still_path=REPLACE(still_path,?,?) WHERE title_id=?",
                (old, new, media_id),
            )
        # 引用已删除文件的艺术图路径要清掉，避免详情页指向不存在的图片
        art = conn.execute(
            "SELECT poster_path,fanart_path,banner_path FROM media_titles WHERE id=?",
            (media_id,),
        ).fetchone()
        if art:
            missing = {key: "" for key in art.keys()
                       if art[key] and not Path(art[key]).is_file()}
            if missing:
                conn.execute(
                    "UPDATE media_titles SET " + ", ".join(f"{k}=?" for k in missing)
                    + " WHERE id=?", (*missing.values(), media_id))
        for image in conn.execute(
            "SELECT id, local_path FROM media_images WHERE owner_type='title' AND owner_id=?",
            (media_id,),
        ).fetchall():
            if image["local_path"] and not Path(image["local_path"]).is_file():
                conn.execute("DELETE FROM media_images WHERE id=?", (image["id"],))
        conn.execute("UPDATE media_titles SET updated_at=? WHERE id=?", (_now(), media_id))

    # 整理改了目录/文件名后，磁盘 NFO 的文件名由 _rename_sidecars 跟随，
    # 但 <title> 内容不会被改。同步一次，避免 Emby 扫描仍显示旧片名。
    if media_type == "movie" and title.get("title"):
        try:
            from nfo import sync_existing_nfo_title
            sync_existing_nfo_title(media_id, "movie", title["title"])
        except Exception:
            pass

    rename_count = sum(1 for r in renamed if r["kind"] in ("file", "move", "folder", "season"))
    bits = []
    if created_dirs:
        bits.append(f"新建 {len(created_dirs)} 个目录")
    if deduplicated:
        bits.append(f"去重 {len(deduplicated)} 个同内容副本")
    if rename_count:
        text = f"已重命名 {rename_count} 项"
        if sidecars:
            text += f"（含 {len(sidecars)} 个附属文件）"
        bits.append(text)
    if stray_moves:
        bits.append(f"{len(stray_moves)} 个元数据归位")
    if removed_files:
        bits.append(f"删除 {len(removed_files)} 个无效文件")
    if removed_dirs:
        bits.append(f"删除 {len(removed_dirs)} 个空目录")
    if errors:
        bits.append(f"{len(errors)} 项失败")
    message = "，".join(bits) or "没有需要整理的项"
    return {
        "ok": not errors,
        "renamed": renamed,
        "sidecars": sidecars,
        "deduplicated": len(deduplicated),
        "stray_moves": len(stray_moves),
        "removed_files": len(removed_files),
        "removed_dirs": len(removed_dirs),
        "skipped": skipped,
        "errors": errors,
        "message": message,
        "media_id": media_id,
    }


# 刮削后自动整理只做「改名 / 归位」；删除类（无效文件、空目录）必须人工确认，
# 避免自动流程在没人看着的时候删掉文件。
AUTO_ORGANIZE_KINDS = ("folder", "new_folder", "season", "move", "file", "sidecar", "stray")
DEFERRED_DELETE_KINDS = ("junk", "empty_dir")


def auto_organize_enabled(settings=None):
    """设置里是否开启了「刮削完成后自动整理文件」。"""
    if settings is None:
        from db import get_settings
        settings = get_settings()
    return str(settings.get("auto_organize") or "0").strip().lower() in (
        "1", "true", "on", "yes"
    )


def auto_organize(media_id, settings=None, dry_run=False, force=False):
    """刮削完成后自动按 Emby 规则整理（只改名/归位，删除项留给人工确认）。

    ``force=True`` 供界面上的「整理」按钮使用：不看全局开关，直接执行。
    返回 ``{"ok", "applied", "message", "deferred_deletes", "errors", "warnings"}``。
    """
    if not force and not auto_organize_enabled(settings):
        return {
            "ok": True, "applied": 0, "skipped": True, "deferred_deletes": 0,
            "message": "未开启自动整理", "errors": [],
        }
    try:
        plan = build_plan(media_id)
    except Exception as exc:  # 条目被移除、路径失效等，不应影响刮削结果
        return {
            "ok": False, "applied": 0, "deferred_deletes": 0,
            "message": f"自动整理跳过：{exc}", "errors": [str(exc)],
        }

    items = plan.get("items") or []
    chosen = [i for i in items if i.get("kind") in AUTO_ORGANIZE_KINDS]
    deferred = [i for i in items if i.get("kind") in DEFERRED_DELETE_KINDS]
    warnings = plan.get("warnings") or []

    if not chosen:
        if deferred:
            msg = f"命名已符合规则，另有 {len(deferred)} 项待清理"
        else:
            msg = "命名已符合规则"
        return {
            "ok": True, "applied": 0, "deferred_deletes": len(deferred),
            "message": msg, "errors": [], "warnings": warnings,
        }
    if dry_run:
        return {
            "ok": True, "applied": len(chosen), "deferred_deletes": len(deferred),
            "message": f"将自动整理 {len(chosen)} 项", "errors": [],
            "warnings": warnings, "items": chosen,
        }

    result = apply_media(media_id, [i["current"] for i in chosen])
    errors = result.get("errors") or []
    message = result.get("message") or ""
    if deferred:
        message += f"；另有 {len(deferred)} 项待你确认删除"
    return {
        "ok": bool(result.get("ok")) and not errors,
        "applied": len(result.get("renamed") or []),
        "deferred_deletes": len(deferred),
        "message": message,
        "errors": errors,
        "warnings": warnings,
    }


def _now():
    from db import now as _db_now
    return _db_now()
