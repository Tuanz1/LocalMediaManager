"""Video directory scanning, filename parsing and technical probing."""
import hashlib
import json
import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from config import FFPROBE_BIN, VIDEO_EXTENSIONS, is_junk_file_name
from db import connect, get_settings, now

# ffprobe 的 format_name 是容器 MIME 名（matroska,webm / mov,mp4,...），
# 直接展示给用户会出现「matroska」这类术语；统一映射成常见文件后缀。
FORMAT_ALIASES = {
    "matroska": "mkv", "mov": "mp4", "quicktime": "mov",
    "mpegts": "ts", "mpeg": "mpg", "webm": "webm",
}


def normalize_video_format(value, fallback=""):
    """容器名 -> 用户可读后缀；未知值原样小写返回。"""
    first = str(value or "").strip().lower().split(",")[0]
    if not first:
        return str(fallback or "").lower()
    return FORMAT_ALIASES.get(first, first)


# 明确写出的季集标记：S01E02 / 1x02 / Season 1 Episode 2 / 第1季第2集
TOKEN_PATTERNS = (
    r"[Ss](\d{1,2})[ ._-]*[Ee](\d{1,4})(?:v\d+)?",
    r"(?<![\dx])(\d{1,2})[xX](\d{1,4})(?!\d)",
    r"[Ss]eason\s*(\d{1,2})[^\d]{0,14}[Ee]p(?:isode)?[ ._-]*(\d{1,4})",
    r"第\s*(\d{1,2})\s*季[^\d]{0,4}第\s*(\d{1,4})\s*[集话話]",
)

# 只写了集号：EP12 / Episode 12 / 第12集
EPISODE_ONLY_PATTERNS = (
    # [E8D66444] 这类哈希会被 EP? 误读成 E8：数字后必须紧跟分隔/结尾，
    # 不能再跟字母（v2 版本标记除外）。
    r"(?:^|[\s._\-\[])(?:Episode|EP?)[ ._-]*(\d{1,4})(?:v\d+)?(?![\dA-Za-z])",
    r"第\s*(\d{1,4})\s*[集话話]",
)

# 标题后、方括号规格块前的独立集号：
#   [SAIO-Raws] Tensei Shitara Slime Datta Ken 01 [BD 1920x1080 ...].mkv
# 动画压制组常把集号直接写在罗马音/英文标题后，紧跟一个纯技术规格方括号。
# 限制：数字前必须是「至少 3 个连续字母」的标题词（如 Ken 01 / Naruto 1），
# 数字后必须是空白+方括号或结尾；排除年份/分辨率档位。
# 用 ≥3 字母而非单个字母，是为了不让「电影A 3.mkv / 电影B 99.mkv」这类
# 片名带字母后缀的电影合集被误判成剧集（单字母 A/B 也会满足字母前缀）。
TRAILING_EPISODE = re.compile(
    r"[A-Za-z]{3,}[ ._-]+(\d{1,4})(?:v\d+)?"
    r"(?=$|[\s._-]+(?:END|Fin|完)?[\s._-]*[\[\(])",
    re.I,
)

# 动画压制组常见写法：[01] / [01v2] / [01-02] 才是集号；
# [1080p]、[2160p]、[2020] 这类分辨率/年份标记必须排除。
BRACKET_EPISODE = re.compile(
    r"[\[\(]\s*(\d{1,4})(?:\s*[-~]\s*(\d{1,4}))?(?:v\d+)?\s*(?:END|Fin|完)?\s*[\]\)]",
    re.I,
)
# 明显不是集号的分辨率档位
EPISODE_SKIP_VALUES = {480, 576, 720, 1080, 1440, 2160, 4320}

# 集号之外单独标注的季信息：[S2] / Season 2 / 2nd Season / 第2季
SEASON_HINTS = (
    r"[Ss]eason[ ._-]*(\d{1,2})",
    r"第\s*(\d{1,2})\s*季",
    r"\b(\d{1,2})(?:st|nd|rd|th)[ ._-]*[Ss]eason\b",
    r"\[[Ss](\d{1,2})\]",
)

# 花絮/特典目录按 Emby 惯例归入第 0 季（Specials），不能当成一部新剧
EXTRAS_DIR = re.compile(
    r"^(?:sp|sps|special|specials|extra|extras|bonus|featurettes?|menus?|"
    r"特典|映像特典|特别篇|花絮)$",
    re.I,
)

# 蓝光原盘 / 碟片附赠内容：扫描时整棵目录剪枝，不进媒体库索引。
# .iso / .flac / .wav 本来就不在 VIDEO_EXTENSIONS 里，真正会污染索引的是
# BDMV/STREAM 里的 .m2ts、以及 CDs / 特典目录里夹带的视频。
DISC_MEDIA_DIR_RE = re.compile(
    r"^(?:bdmv|certificate|stream|bd[-_ ]?rom|video_ts|"
    r"cds?(?:[\s._-]*\d+)?|cd[\s._-]*\d+|disc[\s._-]*\d+|disk[\s._-]*\d+|"
    r"原声(?:带|集|碟|cds?)?|ost|soundtracks?)$",
    re.I,
)
# 电影源里的 Specials / 特典是碟片赠品；剧集源里的 Specials 是合法的 S0，
# 必须保留（库里现存的《亚人》《冰菓》等节目就依赖它），因此只在 movie 源剪枝。
MOVIE_EXTRAS_DIR_RE = re.compile(
    r"^(?:sp|sps|specials?|extra|extras|bonus|bonuses|featurettes?|menus?|"
    r"特典|映像特典|特别篇|花絮|sample|trailer|ova|oad)$",
    re.I,
)


def is_disc_extras_dir(name, media_type=None):
    """目录名是否为蓝光碟附赠/原盘结构；媒体库扫描与整理计划共用。"""
    text = str(name or "").strip().strip("[]【】").strip()
    if not text:
        return False
    if DISC_MEDIA_DIR_RE.match(text):
        return True
    return media_type == "movie" and bool(MOVIE_EXTRAS_DIR_RE.match(text))

# 季范围合集目录：S01-03 / S01-S03 / Season 1-3 / 01-03，本身不是剧名
SEASON_RANGE_DIR = re.compile(
    r"^(?:season[\s._-]*|s)?(\d{1,2})\s*(?:[-~]\s*(?:season[\s._-]*|s)?|至|到)\s*(\d{1,2})$",
    re.I,
)

# 集号区间标记：(0001-0061) / ( 1-1122 ) / 1109-1114 / 普码 1123-1173。
# 网盘合集常用「按集数分区」的目录名，这类目录只是容器，不是剧名也不是季名。
EPISODE_RANGE_BRACKET = re.compile(
    r"[\(\[]\s*(\d{1,4})\s*[-~]\s*(\d{1,4})\s*[\)\]]"
)
EPISODE_RANGE_PLAIN = re.compile(
    r"(?:^|[\s._-])(\d{1,4})\s*[-~]\s*(\d{1,4})(?=$|[\s._-])"
)
# 「剧名 - 1105」这种没有 SxxExx、只写绝对集号的常见写法
DASH_EPISODE = re.compile(r"\s+[-–—]\s+(\d{1,4})(?!\d)")
# 纯集号文件名：1152.mkv / 1156.4K.mp4
BARE_EPISODE = re.compile(
    r"^(\d{1,4})(?:[\s._-]*(?:4k|2160p|1080p|720p|uhd|hdr))?(?:v\d+)?$", re.I
)
# 混在正片目录里的特别篇/OVA：SP16 / Special 3 / OVA2，归入第 0 季
SPECIAL_TOKEN = re.compile(
    r"(?:^|[\s._\[\-])(?:SP|Special|OVA|OAD|特别篇|特典)[\s._-]*(\d{1,4})(?!\d)", re.I
)


def find_episode_ranges(text):
    """从目录名/文件名里提取所有集号区间 [(start, end), ...]。

    只接受跨度 >= 4 的区间，避免把 2020-2021 这类年份区间、5.1-7.1 这类
    音轨编号当成集号范围。
    """
    found = []
    for pattern in (EPISODE_RANGE_BRACKET, EPISODE_RANGE_PLAIN):
        for match in pattern.finditer(text or ""):
            try:
                start, end = int(match.group(1)), int(match.group(2))
            except (TypeError, ValueError):
                continue
            if start < 1 or end <= start or end - start < 4 or end > 5000:
                continue
            if 1900 <= start <= 2099 and 1900 <= end <= 2099:
                continue  # 年份区间
            found.append((start, end))
    return found


def _container_episode_range(name):
    """目录名是「按集数分区」的容器时返回其区间，否则返回 None。"""
    ranges = find_episode_ranges(name)
    if not ranges:
        return None
    # 取跨度最大的区间，例如「海贼王 1080P 高码率( 1-1122 )」取 1-1122
    return max(ranges, key=lambda r: r[1] - r[0])


# 季号必须出现在目录名「结尾附近」：发布组目录名里也会写 S2（如
# "[Moozzi2] Grand Blue S2 (BD 1920x1080 x265-10Bit Flac)"），若把它当季目录，
# 剧名就会被内层发布组目录污染。结尾只允许集号区间/年份这类补充块。
_NAMED_SEASON_DIR = re.compile(
    r"(?:^|[\s._\-])(?:season[\s._-]*|[Ss])0*(\d{1,2})"
    r"(?:[\s._-]*(?:[\(\[]\s*\d{1,4}\s*[-~]\s*\d{1,4}\s*[\)\]])?[\s._-]*)?$",
    re.I,
)
_NAMED_SEASON_CN = re.compile(r"第\s*([一二三四五六七八九十]{1,3}|\d{1,2})\s*[季部]\s*$")
_NAMED_SEASON_ORDINAL = re.compile(r"(\d{1,2})(?:st|nd|rd|th)[\s._-]*season\s*$", re.I)
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_number(text):
    """把 一/二/十/十二 这类小写中文数字转成整数。"""
    text = (text or "").strip()
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if "十" in text:
        head, tail = text.split("十", 1)
        return (_CN_DIGITS.get(head, 1) * 10) + (_CN_DIGITS.get(tail, 0) if tail else 0)
    return _CN_DIGITS.get(text)


def _season_dir_number(name):
    """目录名结尾的季号；发布组目录名中间的 S2 不算。"""
    text = (name or "").strip()
    for pattern in (_NAMED_SEASON_DIR, _NAMED_SEASON_CN, _NAMED_SEASON_ORDINAL):
        match = pattern.search(text)
        if match:
            return _cn_number(match.group(1))
    # 「第 1 季 / 第二季」之外的裸目录名「2」也按季号认，避免用户手选 1-11。
    if re.fullmatch(r"\d{1,2}", text):
        return int(text)
    return None


def _dir_episode_info(name):
    """解析目录名：返回 (季号或 None, 集号区间或 None)。

    季号 0 表示特典目录；季目录与集号分区目录都会被调用方从剧名路径里剥离。
    「碧藍之海 S1」「Grand Blue Season 2」「某剧 第3季」这类带剧名的季目录
    也必须识别，否则整个合集会被拆成多个单季剧集。
    """
    text = (name or "").strip()
    if not text:
        return None, None
    if EXTRAS_DIR.match(text):
        return 0, _container_episode_range(text)
    match = re.fullmatch(
        r"(?:season[\s._-]*|s[\s._-]*)(\d{1,2})"
        r"(?:\s*[\(\[]?\s*\d{1,4}\s*[-~]\s*\d{1,4}\s*[\)\]]?)?",
        text, re.I,
    )
    if match:
        return int(match.group(1)), _container_episode_range(text)
    season = _season_dir_number(text)
    if season is not None:
        return season, _container_episode_range(text)
    if SEASON_RANGE_DIR.match(text):
        return None, None
    rng = _container_episode_range(text)
    if rng:
        return None, rng
    return None, None

TECH_TOKENS = (
    "2160p", "4k", "1080p", "720p", "480p", "hdr10", "hdr", "dv",
    "dolby vision", "x264", "x265", "h264", "h265", "hevc", "av1",
    "xvid", "bluray", "bdrip", "web-dl", "webdl", "webrip", "hdtv",
    "pdtv", "dvdrip", "remux", "repack", "proper", "extended",
    "uncut", "remastered", "directors cut", "director's cut",
    "special edition", "theatrical", "limited", "internal", "amzn",
    "nf", "dsnp", "hmax", "atc",
)


def normalize_title(value):
    value = re.sub(r"[._]+", " ", value or "")
    value = re.sub(r"\s+", " ", value).strip(" -[]()")
    return value


def _bracket_episode(stem):
    """匹配 [01] / [01v2] / [01-02] 这类括号集号，跳过分辨率与年份。"""
    matches = [m for m in BRACKET_EPISODE.finditer(stem)]
    group_count = len(re.findall(r"[\[\(][^\]\)]*[\]\)]", stem))
    for match in matches:
        raw = match.group(1)
        value = int(raw)
        if value in EPISODE_SKIP_VALUES:
            continue
        if len(raw) == 4 and 1900 <= value <= 2099:
            continue
        # 片头的 [字幕组] 块偶尔是纯数字，此时不当集号
        if match.start() <= 1 and group_count > 1:
            continue
        return match
    return None


def _season_hint(stem):
    for pattern in SEASON_HINTS:
        match = re.search(pattern, stem, re.I)
        if match:
            try:
                return int(match.group(1))
            except (TypeError, ValueError):
                continue
    return 0


# 音轨/字幕/压制标记：括号块里只有这些内容时视为技术信息，不是标题
AUDIO_TECH = (
    "ma10p", "10bit", "8bit", "hi10p", "flac", "aac", "ac3", "eac3", "dts",
    "dtshd", "truehd", "atmos", "opus", "mp3", "pcm", "lpcm", "ass", "ssa",
    "srt", "pgs", "sub", "subs", "chs", "cht", "jpn", "eng", "big5",
    "fin", "end", "complete",
)
TECH_WORDS = {t.lower() for t in TECH_TOKENS} | set(AUDIO_TECH)
TECH_WORDS |= {"2160p", "1080p", "720p", "480p", "4k", "web", "webdl", "bd", "bdmv", "bit"}
# 允许从正文里删掉的词：只保留不会与真实标题冲突的写法
# （end / fin / sub 这类词在剧名、分集名里很常见，只能用于判断括号块）
WORD_STRIP = {w for w in TECH_WORDS if len(w) >= 3} - {"end", "fin", "complete", "sub", "subs"}
# 长词优先，一次扫描替换全部技术词；原先每个文件跑约 50 次独立 re.sub。
_WORD_STRIP_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    + "|".join(re.escape(w) for w in sorted(WORD_STRIP, key=len, reverse=True))
    + r")(?![A-Za-z0-9])", re.I)


def _is_technical_block(text):
    """判断括号里的内容是不是纯技术标记（分辨率、编码、音轨、发布组后缀等）。"""
    core = (text or "").strip()
    if not core:
        return True
    if re.search(r"[\u4e00-\u9fff\u3040-\u30ff]", core):
        return False
    tokens = [t for t in re.split(r"[^0-9a-z]+", core.lower()) if t]
    if not tokens:
        return False
    return all(t.isdigit() or t in TECH_WORDS for t in tokens)


def _strip_tech_blocks(text):
    """去掉只含技术信息的括号块，保留 (承前)、(Overdrive) 这类真标题内容。"""
    return re.sub(
        r"[\[\(][^\]\)]*[\]\)]",
        lambda m: " " if _is_technical_block(m.group(0)[1:-1]) else m.group(0),
        text or "",
    )


def _strip_tech_words(text):
    value = text or ""
    # 版本标注整体去掉，避免只删掉 "Extended" 留下 "Edition"
    value = re.sub(
        r"(?i)[\s._-]*(?:extended|special|theatrical|limited|collector'?s|uncut)[\s._-]*edition\b",
        " ", value)
    value = re.sub(r"(?i)[\s._-]*(?:director'?s|directors)[\s._-]*cut\b", " ", value)
    value = re.sub(r"(?i)\b\d{1,2}\s*-?\s*bit\b", " ", value)
    return _WORD_STRIP_RE.sub(" ", value)


# 中文发布目录里常见的「非标题」描述（4K / 杜比视界 / 内封简繁英字幕 / 全15集 等）
CN_TECH_PATTERNS = (
    r"(?i)(?<![A-Za-z0-9])(?:4k|8k|uhd|hdr10\+?|hdr|dolby\s*vision|dv)(?![A-Za-z0-9])",
    r"杜比视界|杜比全景声|杜比音效|杜比",
    r"内封|内嵌|外挂|内挂|硬字幕|软字幕|无删减|未删减",
    r"[简繁英中日韩国粤双中]*字幕",
    r"国语|粤语|日语|英语|双语|多音轨|原声|中字",
    r"全\s*\d{1,4}\s*[集话話]|共\s*\d{1,4}\s*[集话話]|更新至\s*\d{1,4}\s*[集话話]"
    r"|全\s*\d{1,4}\s*季|全集|完结|已完结|连载中",
)
# 尾部季标记：目录名是「剧名 第一季 (2024)」，标题只需「剧名」
CN_SEASON_TAIL_RE = re.compile(
    r"(?i)(?:[\s._-]*(?:第\s*[一二三四五六七八九十\d]{1,3}\s*[季部]|season\s*\d{1,2}))\s*$"
)


def _strip_cn_tech(text):
    value = text or ""
    for pattern in CN_TECH_PATTERNS:
        value = re.sub(pattern, " ", value)
    return value


def _clean_title_text(text):
    """把文件名/目录名清理成可读标题。"""
    value = _strip_tech_words(_strip_tech_blocks(text))
    value = _strip_cn_tech(value)
    value = CN_SEASON_TAIL_RE.sub("", normalize_title(value))
    return normalize_title(value)


# 纯发布组/语言标记不是分集标题：JAP / CHS / CHT / OPFansMaplesnow / Baha 等
_RELEASE_TAG_TOKENS = {
    "jap", "jp", "chs", "cht", "cn", "gb", "big5", "sc", "tc", "baha",
    "cr", "avc", "mkv", "mp4", "hevc", "x264", "x265", "flac", "aac",
    "opfansmaplesnow", "opfan", "vcb", "vcbs", "loli", "dmhy", "scy",
}


def _is_group_tag_title(value):
    """标题只剩语言/发布组代号（如 JAP、OPFansMaplesnow）时视为无效。"""
    if not value:
        return True
    collapsed = re.sub(r"[\s._\-]+", "", value).lower()
    if collapsed in _RELEASE_TAG_TOKENS:
        return True
    # 2~4 个连续纯字母且是已知代号组合（如 JAPCHS、JAPCHSCHT）
    if re.fullmatch(r"[a-z]{2,16}", collapsed):
        parts = re.findall(r"[a-z]{2,4}", collapsed)
        return bool(parts) and all(p in _RELEASE_TAG_TOKENS for p in parts)
    return False


# 分集标题后面的发布标记（DDP5.1 / DV / H.265 / AMZN / 2160p…），从这里截断
EPISODE_TAIL_CUT = re.compile(
    r"(?i)[\s._-]+(?:2160p|1080p|720p|480p|4k|web-?dl|webrip|bdrip|bluray|remux|amzn|"
    r"atvp|dsnp|hmax|nf|ddp(?:\d(?:[ .]\d)?)?|dd\+|eac3|ac3|aac|truehd|atmos|flac|opus|"
    r"dts(?:[\s._-]?hd)?|h[\s._-]?26[45]|x26[45]|hevc|av1|dv|hdr10\+?|hdr|\d{1,2}bit)\b"
)


def _clean_episode_title(tail):
    """从季集标记之后的部分提取真正的分集标题。"""
    if not tail:
        return ""
    value = _strip_tech_words(_strip_tech_blocks(tail))
    cut = EPISODE_TAIL_CUT.search(value)
    if cut and cut.start() > 0:
        value = value[:cut.start()]
    value = re.sub(r"^第\s*\d{1,4}\s*[集话話][\s.、:：-]*", "", value)
    # 分辨率写成 1920x1080、以及 CR/AVC/MKV 这类平台/编码标记不是标题
    value = re.sub(r"\b\d{3,4}\s*[x×]\s*\d{3,4}\b", " ", value)
    value = re.sub(r"(?i)(?<![A-Za-z0-9])(?:cr|avc|mkv|mp4)(?![A-Za-z0-9])", " ", value)
    value = re.sub(r"-\s*[A-Za-z0-9_]+$", "", value)
    value = normalize_title(value)
    if not value or _is_group_tag_title(value):
        return ""
    return value


def parse_video_name(name):
    """Parse title, year, season/episode and technical hints from a filename."""
    stem = Path(name).stem
    # 1920x1080 里的 1920 不是年份；分辨率紧邻的 4 位数一律排除
    year_match = re.search(r"(?<![\dx])(19|20)\d{2}(?![\dx])", stem)
    year = year_match.group(0) if year_match else ""

    season = episode = 0
    season_explicit = False
    episode_source = ""
    token_match = None
    for pattern in TOKEN_PATTERNS:
        match = re.search(pattern, stem, re.I)
        if match:
            season, episode = int(match.group(1)), int(match.group(2))
            season_explicit = True
            token_match = match
            episode_source = "season"
            break
    if not episode:
        # 特别篇混在正片目录里（SP16），归入第 0 季而不是抢占正片集号
        match = SPECIAL_TOKEN.search(stem)
        if match:
            season, episode = 0, int(match.group(1))
            season_explicit = True
            token_match = match
            episode_source = "special"
    if not episode:
        for pattern in EPISODE_ONLY_PATTERNS:
            match = re.search(pattern, stem, re.I)
            if match:
                season, episode = 0, int(match.group(1))
                token_match = match
                episode_source = "episode"
                break
    if not episode:
        match = _bracket_episode(stem)
        if match:
            season, episode = 0, int(match.group(1))
            token_match = match
            episode_source = "bracket"
    if not episode:
        # 「Title 01 [BD 1920x1080 …]」：标题后的独立集号，方括号里是规格不是集号。
        matches = [m for m in TRAILING_EPISODE.finditer(stem)
                   if int(m.group(1)) not in EPISODE_SKIP_VALUES
                   and not (1900 <= int(m.group(1)) <= 2099)]
        if matches:
            match = matches[-1]
            season, episode = 0, int(match.group(1))
            token_match = match
            episode_source = "trailing"
    if not episode:
        # 「One Piece - 1105 (CR 1920x1080 …)」：破折号后的纯数字是绝对集号，
        # 但 1900-2099 更可能是年份（如 Spider-Man - 2002），必须排除。
        match = DASH_EPISODE.search(stem)
        if match:
            value = int(match.group(1))
            if not (1900 <= value <= 2099) and value not in EPISODE_SKIP_VALUES:
                season, episode = 0, value
                token_match = match
                episode_source = "dash"
    if not episode:
        # 纯集号文件名：1152.mkv / 1156.4K.mp4（网盘合集按集数分区时很常见）
        match = BARE_EPISODE.match(stem.strip())
        if match:
            value = int(match.group(1))
            if value not in EPISODE_SKIP_VALUES:
                season, episode = 0, value
                token_match = match
                episode_source = "bare"
    if episode and not season_explicit:
        hint = _season_hint(stem)
        if hint:
            season, season_explicit = hint, True

    cleaned = stem
    cleaned = re.sub(r"^\[[^\]]+\]\s*", "", cleaned)
    for pattern in TOKEN_PATTERNS + EPISODE_ONLY_PATTERNS:
        cleaned = re.sub(pattern, " ", cleaned, flags=re.I)
    if token_match:
        cleaned = cleaned.replace(token_match.group(0), " ", 1)
    cleaned = re.sub(r"(?<![\dx])(19|20)\d{2}(?![\dx])", " ", cleaned)
    cleaned = _strip_tech_words(_strip_tech_blocks(cleaned))
    cleaned = re.sub(r"-+", " ", cleaned)
    cleaned = normalize_title(cleaned)
    title = cleaned or normalize_title(stem)

    resolution = ""
    if re.search(r"\b(2160p|4k)\b", stem, re.I):
        resolution = "2160p"
    elif re.search(r"\b1080p\b", stem, re.I):
        resolution = "1080p"
    elif re.search(r"\b720p\b", stem, re.I):
        resolution = "720p"
    elif re.search(r"\b480p\b", stem, re.I):
        resolution = "480p"
    if not resolution:
        # 「1920x1080」这种写法：按高度归一到 1080p/2160p，便于同集多版本比画质
        match = re.search(r"(?<!\d)(\d{3,4})\s*[x×]\s*(\d{3,4})(?!\d)", stem)
        if match:
            height = int(match.group(2))
            resolution = "2160p" if height >= 2160 else f"{height}p"

    codec = ""
    if re.search(r"\b(x265|h265|hevc)\b", stem, re.I):
        codec = "HEVC"
    elif re.search(r"\b(x264|h264|avc)\b", stem, re.I):
        codec = "H.264"
    elif re.search(r"\bav1\b", stem, re.I):
        codec = "AV1"
    elif re.search(r"\bxvid\b", stem, re.I):
        codec = "XviD"

    hdr = ""
    if re.search(r"\b(dv|dolby vision)\b", stem, re.I):
        hdr = "Dolby Vision"
    elif re.search(r"\bhdr10\b", stem, re.I):
        hdr = "HDR10"
    elif re.search(r"\bhdr\b", stem, re.I):
        hdr = "HDR"

    edition = ""
    for token in ("director's cut", "directors cut", "extended", "uncut",
                  "remastered", "special edition", "theatrical", "limited"):
        if token in stem.lower():
            edition = token.title()
            break

    source_tag = ""
    for token in ("bluray", "bdrip", "web-dl", "webdl", "webrip", "hdtv",
                  "pdtv", "dvdrip", "remux"):
        if token in stem.lower():
            source_tag = token.upper()
            break

    # 压制组名：优先取开头的 [组名]，否则沿用结尾标记
    group_tag = ""
    lead_group = re.match(r"^\[([^\]]{1,40})\]", stem)
    if lead_group and not re.fullmatch(r"[\d\s._-]+", lead_group.group(1)):
        group_tag = lead_group.group(1).strip()
    else:
        group_match = re.search(r"\[([^\]]+)\]\s*$", stem)
        if not group_match and not source_tag:
            group_match = re.search(r"-([A-Za-z0-9_]+)$", stem)
        group_tag = group_match.group(1) if group_match else ""

    # 剧集场景：季集标记之前的部分是剧名提示，之后的部分是分集标题
    show_hint = ""
    episode_title = ""
    show_year = year
    if token_match:
        prefix = re.sub(r"^\[[^\]]+\]\s*", "", stem[:token_match.start()])
        prefix = re.sub(r"(?<![\dx])(19|20)\d{2}(?![\dx])", " ", prefix)
        show_hint = normalize_title(prefix)
        tail = stem[token_match.end():]
        tail = re.sub(r"^[\s._-]+", "", tail)
        episode_title = _clean_episode_title(tail)
        # 只有出现在季集标记之前的年份才算剧集年份；
        # 标记之后的年份通常属于分集标题（如 ...The.Queens.2024.Cradle...）
        year_match = re.search(r"(?<![\dx])((?:19|20)\d{2})(?![\dx])", stem[:token_match.start()])
        show_year = year_match.group(1) if year_match else ""

    return {
        "title": title,
        "year": year,
        "show_year": show_year,
        "season": season,
        "season_explicit": season_explicit,
        "episode": episode,
        "episode_source": episode_source,
        "show_hint": show_hint,
        "episode_title": episode_title,
        "resolution": resolution,
        "codec": codec,
        "hdr": hdr,
        "edition": edition,
        "source_tag": source_tag,
        "group_tag": group_tag,
    }


@lru_cache(maxsize=1)
def find_ffprobe():
    bundled = Path(FFPROBE_BIN)
    if bundled.exists():
        return str(bundled)
    return shutil.which("ffprobe")


def _rate(value):
    if not value or "/" not in str(value):
        return ""
    try:
        numerator, denominator = str(value).split("/", 1)
        denominator = float(denominator)
        return str(round(float(numerator) / denominator, 3)) if denominator else ""
    except (TypeError, ValueError):
        return ""


# —— 音轨/字幕轨元数据 ——
# ffprobe 的 tags.language 是 ISO 639-2 三字母码（chi/jpn/eng…），直接展示无意义，
# 统一映射成中文名；没有标记（und）时退回轨道标题里的「国语/粤语/日语」等字样。
_LANG_NAMES = {
    "chi": "中文", "zho": "中文", "cmn": "国语", "yue": "粤语", "jpn": "日语",
    "eng": "英语", "kor": "韩语", "fre": "法语", "fra": "法语", "ger": "德语",
    "deu": "德语", "spa": "西班牙语", "ita": "意大利语", "rus": "俄语",
    "por": "葡萄牙语", "tha": "泰语", "vie": "越南语", "ara": "阿拉伯语",
    "hin": "印地语", "mul": "", "und": "", "": "",
}
_TITLE_LANG_HINTS = (
    ("国语", "国语"), ("国配", "国语"), ("台配", "国语"), ("普通话", "国语"),
    ("粤语", "粤语"), ("广东话", "粤语"), ("日语", "日语"), ("英语", "英语"),
    ("韩语", "韩语"), ("评论", "评论音轨"), ("commentary", "评论音轨"),
)
_SUB_CODECS = {
    "subrip": "SRT", "srt": "SRT", "ass": "ASS", "ssa": "SSA",
    "hdmv_pgs_subtitle": "PGS", "dvd_subtitle": "VOBSUB", "dvdsub": "VOBSUB",
    "mov_text": "MOV_TEXT", "webvtt": "VTT", "text": "TEXT",
}


def _lang_name(stream):
    tags = stream.get("tags") or {}
    code = str(tags.get("language") or "").strip().lower()
    name = _LANG_NAMES.get(code, "")
    if name:
        return name
    blob = f"{tags.get('title') or ''} {tags.get('handler_name') or ''}".lower()
    for hint, label in _TITLE_LANG_HINTS:
        if hint in blob:
            return label
    return ""


def _stream_info(audios, subs):
    """音轨/字幕轨逐条元数据，供详情页展示；空则返回空串（未探测）。"""
    audio_tracks = []
    seen_audio = set()
    for s in audios:
        try:
            channels = int(s.get("channels") or 0)
        except (TypeError, ValueError):
            channels = 0
        try:
            bitrate = int(s.get("bit_rate") or 0)
        except (TypeError, ValueError):
            bitrate = 0
        codec = (s.get("codec_name") or "").upper()
        language = _lang_name(s)
        title = (s.get("tags") or {}).get("title") or ""
        # 完全相同的音轨去重（ffprobe 偶尔重复上报同一条流），语言/标题不同的独立轨保留
        sig = (codec, channels, bitrate, language, title)
        if sig in seen_audio:
            continue
        seen_audio.add(sig)
        audio_tracks.append({
            "codec": codec,
            "channels": channels,
            "bitrate": bitrate,
            "language": language,
            "title": title,
        })
    subtitle_tracks = []
    for s in subs:
        disposition = s.get("disposition") or {}
        codec = str(s.get("codec_name") or "").lower()
        subtitle_tracks.append({
            "codec": _SUB_CODECS.get(codec, codec.upper()),
            "language": _lang_name(s),
            "forced": bool(disposition.get("forced")),
            "default": bool(disposition.get("default")),
            "title": (s.get("tags") or {}).get("title") or "",
        })
    if not audio_tracks and not subtitle_tracks:
        return ""
    return json.dumps({"audio": audio_tracks, "subtitle": subtitle_tracks},
                      ensure_ascii=False)


def probe_video(path):
    """Return technical info via ffprobe. Missing ffprobe is non-fatal."""
    executable = find_ffprobe()
    if not executable:
        return {}
    try:
        proc = subprocess.run(
            [executable, "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {}
        data = json.loads(proc.stdout)
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        audios = [s for s in streams if s.get("codec_type") == "audio"]
        subs = [s for s in streams if s.get("codec_type") == "subtitle"]
        fmt = data.get("format") or {}
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        # 分辨率按「宽度」归类：宽银幕电影常见 1920×800 / 1920×1036，
        # 直接按高度会得出 800p / 1036p 这类无意义值，Emby 也认不出来。
        resolution = ""
        if width or height:
            if width >= 3800 or height >= 2100:
                resolution = "2160p"
            elif width >= 2500:
                resolution = "1440p"
            elif width >= 1900 or height >= 1060:
                resolution = "1080p"
            elif width >= 1260 or height >= 700:
                resolution = "720p"
            elif height:
                resolution = f"{height}p"
            else:
                resolution = f"{width}p"
        first_audio = audios[0] if audios else {}
        # 位深：优先取 ffprobe 的原始位深，其次从像素格式（yuv420p10le 等）推断。
        bit_depth = 0
        for key in ("bits_per_raw_sample", "bits_per_sample"):
            try:
                bit_depth = int(video.get(key) or 0)
            except (TypeError, ValueError):
                bit_depth = 0
            if bit_depth:
                break
        if not bit_depth:
            # pix_fmt 形如 yuv420p10le（位深写在 p 后）、yuv420p（8bit，无后缀）
            pix = str(video.get("pix_fmt") or "")
            match = re.search(r"p(\d{1,2})(?:le|be)?$", pix)
            if match and int(match.group(1)) in (8, 9, 10, 12, 14, 16):
                bit_depth = int(match.group(1))
            elif pix.endswith("p"):
                bit_depth = 8
        # HDR：优先看杜比视界 side_data，再看传递函数（PQ=HDR10/HDR10+，HLG=HLG）
        hdr = ""
        side_raw = json.dumps(video.get("side_data_list") or [], ensure_ascii=False).lower()
        transfer = str(video.get("color_transfer") or "").lower()
        if "dovi" in side_raw or "dolby vision" in side_raw:
            hdr = "Dolby Vision"
        elif transfer == "smpte2084" or transfer == "smpte-st-2084":
            hdr = "HDR10+"
            if "smpte 2094" not in side_raw and "smpte2094" not in side_raw:
                hdr = "HDR10"
        elif transfer in ("arib-std-b67", "arib_std_b67"):
            hdr = "HLG"
        return {
            "format": normalize_video_format(fmt.get("format_name")),
            "resolution": resolution,
            "codec": (video.get("codec_name") or "").upper(),
            "hdr": hdr,
            "frame_rate": _rate(video.get("r_frame_rate") or video.get("avg_frame_rate")),
            "audio_codec": (first_audio.get("codec_name") or "").upper(),
            "audio_channels": str(first_audio.get("channels") or ""),
            "bitrate": int(fmt.get("bit_rate") or video.get("bit_rate") or 0),
            "bit_depth": bit_depth,
            "duration": float(fmt.get("duration") or video.get("duration") or 0),
            "stream_subtitle_count": len(subs),
            "stream_info": _stream_info(audios, subs),
            "width": width,
            "height": height,
        }
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired):
        return {}


def _technical(parsed, probe, path, stat):
    # 位深：ffprobe 精确值优先；没有 ffprobe 时按文件名/编码标记推断（10bit、Hi10P、Ma10p…）。
    bit_depth = int(probe.get("bit_depth") or 0)
    if not bit_depth:
        stem = path.stem
        if re.search(r"(?:hi10p?|ma10p?|10[\s._-]?bit)", stem, re.I):
            bit_depth = 10
        elif re.search(r"12[\s._-]?bit", stem, re.I):
            bit_depth = 12
        elif re.search(r"8[\s._-]?bit", stem, re.I):
            bit_depth = 8
    values = {
        "format": path.suffix.lower().lstrip("."),
        "resolution": parsed["resolution"],
        "codec": parsed["codec"],
        "hdr": parsed["hdr"],
        "audio_codec": "",
        "audio_channels": "",
        "frame_rate": "",
        "bitrate": 0,
        "bit_depth": bit_depth,
        "duration": 0,
        "edition": parsed["edition"],
        "source_tag": parsed["source_tag"],
        "group_tag": parsed["group_tag"],
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "stream_subtitle_count": 0,
        "stream_info": "",
    }
    for key in ("format", "resolution", "codec", "hdr", "audio_codec", "audio_channels",
                "frame_rate", "bitrate", "duration"):
        if probe.get(key):
            values[key] = probe[key]
    # 格式一律以真实文件后缀为准（ffprobe 对 mkv 给 matroska、mp4 给 mov），
    # 只有后缀不可识别时才退回归一化后的容器名。
    suffix = path.suffix.lower().lstrip(".")
    values["format"] = suffix if suffix in VIDEO_EXTENSIONS else normalize_video_format(
        values["format"], suffix)
    # 内置字幕轨数量：仅在有探测结果时写入（否则保留 0，不误判为无字幕）。
    if probe and probe.get("stream_subtitle_count") is not None:
        values["stream_subtitle_count"] = probe["stream_subtitle_count"]
    # 音轨/字幕轨明细：探测成功但没有任何轨道时写 "{}" 作为「已探测」标记，
    # 避免详情页每次打开都重新 ffprobe。
    if probe:
        values["stream_info"] = probe.get("stream_info") or "{}"
    return values


def _upsert_title(conn, source_id, media_key, media_type, title, year, rel_path):
    row = conn.execute(
        "SELECT * FROM media_titles WHERE source_id=? AND media_key=?",
        (source_id, media_key),
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE media_titles SET title=?, year=?, updated_at=? WHERE id=?",
            (title, year, now(), row["id"]),
        )
        return row["id"], row["scraped"], row["poster_path"], row["fanart_path"], row["banner_path"]
    cur = conn.execute(
        "INSERT INTO media_titles(source_id, media_key, media_type, title, year, updated_at) "
        "VALUES(?,?,?,?,?,?)",
        (source_id, media_key, media_type, title, year, now()),
    )
    return cur.lastrowid, 0, "", "", ""


def parse_tv_path(rel_path, parsed=None):
    """按目录结构解析剧集信息：目录名优先，文件名分集标题作为补充。"""
    parsed = parsed or parse_video_name(Path(rel_path).name)
    parts = [p for p in Path(rel_path).parts if p and p != "."]
    parents = list(parts[:-1])
    season_from_dir = None
    range_from_dir = None
    # 从最内层往外找季目录（Season 02 / S2 / 碧藍之海 S1 / 1109-1114 分区）。
    # 季目录及其以内的发布组/技术目录都只是容器，剧名在季目录的上一层：
    # 例如 …/碧蓝之海 (2018)/碧藍之海 S1/[VCB-Studio] Grand Blue BDRip/…，
    # 若只剥到季目录就停，剧名会被内层发布组目录污染成「Grand Blue」，
    # 三季因此被拆成三个不同剧集。
    season_index = None
    for index in range(len(parents) - 1, -1, -1):
        dir_season, dir_range = _dir_episode_info(parents[index].strip())
        if dir_season is not None and season_from_dir is None:
            season_from_dir = dir_season
        if dir_range and range_from_dir is None:
            range_from_dir = dir_range
        # 集区间容器（如 [01-12]）也可能出现在季目录更内侧；继续往外找季目录，
        # 只记下它的区间信息，不在此停步。
        if dir_season is not None:
            season_index = index
            break
    if season_index is not None:
        parents = parents[:season_index]
    else:
        # 无季目录时沿用旧逻辑：连续剥离无剧名的集区间容器
        while parents:
            dir_season, dir_range = _dir_episode_info(parents[-1].strip())
            if dir_season is None and dir_range is None:
                break
            if dir_range and range_from_dir is None:
                range_from_dir = dir_range
            parents = parents[:-1]

    show_dir = parents[-1] if parents else ""
    title = parsed.get("show_hint") or parsed.get("title") or ""
    year = parsed.get("year", "")
    if show_dir and not re.fullmatch(r"(?:season[\s._-]*)?\d{1,2}", show_dir, re.I):
        # 「1.剧名」这类带序号的目录名：去掉序号再匹配；「2.5次元的诱惑」不受影响
        show_dir = re.sub(r"^\s*\d{1,3}\s*[.、,]\s*(?=[^\d])", "", show_dir)
        show_dir = re.sub(r"^\[[^\]]+\]\s*", "", show_dir)
        # 剧名目录里的集号区间（海贼王 1080P 高码率( 1-1122 )…）只是分区信息
        show_dir = EPISODE_RANGE_BRACKET.sub(" ", show_dir)
        # 年份可以在目录名任意位置（如「剧名 第一季 (2024) 4K ...」），不限结尾
        match = re.search(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]", show_dir)
        if not match:
            match = re.search(r"(?:^|[\s._-])((?:19|20)\d{2})(?=$|[\s._-])", show_dir)
        if match:
            year = match.group(1)
            show_dir = show_dir[:match.start()] + " " + show_dir[match.end():]
        else:
            # 目录名没写年份时，只接受分集标记之前的年份；
            # 分集标题里的年份（The.Queens.2024.Cradle）会让同一部剧被拆成多个条目
            year = parsed.get("show_year", "")
        candidate = _clean_title_text(show_dir)
        if candidate:
            title = candidate

    season = parsed.get("season") or 0
    if not parsed.get("season_explicit"):
        if season_from_dir is not None:
            season = season_from_dir
        elif not season:
            season = 1

    info = dict(parsed)
    info.update({
        "title": normalize_title(title) or "未知剧集",
        "year": year,
        "season": season,
        "episode": parsed.get("episode") or 0,
        "episode_title": parsed.get("episode_title", ""),
        "episode_range": range_from_dir,
    })
    return info


def _assign_missing_episodes(items):
    """给解析不出集号的文件按文件名顺序补号，避免多集全部落在第 0 集。

    items: [(sort_key, info), ...]；info 会被就地修改。
    """
    used = {info["episode"] for _, info in items if info["episode"]}
    seq = 0
    for _, info in sorted(items, key=lambda x: x[0]):
        if info["episode"]:
            continue
        seq += 1
        while seq in used:
            seq += 1
        info["episode"] = seq


def _looks_like_residue(value):
    """判断分集标题是否为文件名残留（如 'Ma10p ][ flac ass'），这类要清掉。"""
    if not value:
        return False
    if "[" in value or "]" in value:
        return True
    lowered = value.lower()
    return any(tok in lowered for tok in
               ("ma10p", "10bit", "x265", "x264", "flac", "2160p", "1080p", "hevc"))


# ---------------------------------------------------------------- 绝对集号

_RES_RANK = {"2160p": 4, "1080p": 3, "720p": 2, "480p": 1, "": 0}
# 中文字幕标记：同一集有多个版本时，分辨率相同优先带中文的版本
_CN_SUB_HINT = re.compile(r"中字|简繁|简中|繁中|简体|繁体|chs|cht|字幕|sub", re.I)


def looks_absolute_numbering(infos):
    """判断一部剧是否使用「绝对集号」（第 1015 集这种全剧连续编号）。

    命中任一即认为整部剧是绝对编号：
    1. 文件名写了季号，但第 2 季及以后的集号不从 1 开始：
       ``Season 02 (0062-0077)`` 里是 ``S02E0062``——这是「假季号」，
       真实含义仍是全剧第 62 集；
    2. 目录名带集号区间（``1109-1114`` / ``普码 1123-1173`` /
       ``Season 01 (0001-0061)``），说明资源本身就是按集数分区存放的。
    """
    per_season = {}
    for info in infos:
        if not info.get("episode"):
            continue
        per_season.setdefault(info["season"], []).append(info["episode"])
    # 「假季号」必须满足：后一季从「已有的最大集号之后」继续。
    # 反例：TMDB 把前三季合并成 36 集的 S01，第四季另起 S02 却从第 18 集编号，
    # 这种 18-24 与 S01 的 18-24 重叠，是真季号（有缺集），不能当绝对编号，
    # 否则会被 _dedupe_episodes 判成同集重复而丢文件。
    seasons_sorted = sorted(per_season)
    for season in seasons_sorted:
        if season < 2:
            continue
        eps = per_season[season]
        prior_max = max((e for s in seasons_sorted if s < season
                         for e in per_season[s]), default=0)
        if min(eps) > 1 and min(eps) > prior_max:
            return True

    # 「[01-12]」这类从 1 开始的区间只是「本季全 12 集」的标注，不是全剧绝对编号。
    # 真正的绝对编号区间往往从中段开始（1109-1114 / 0001-0061 且跨多季）。
    # 各季都从 E01 开始且明确分了多季时，按普通多季剧处理。
    ranged = [info for info in infos if info.get("episode_range")]
    if not ranged:
        return False
    multi_season = len([s for s in per_season if s >= 1]) > 1
    if multi_season and all(r["episode_range"][0] <= 1 for r in ranged):
        return False
    return True


def _apply_absolute_numbering(items, sizes=None):
    """把绝对集号剧集压平成单季，并补全缺失集号。就地修改 info。"""
    sizes = sizes or {}
    for _, info in items:
        # 特典保留在第 0 季，其余全部归入 Season 01
        if info.get("season") != 0:
            info["season"] = 1
        info["episode_order"] = "absolute"

    # 有集号区间但文件名没写集号的（如「普码 1123-1173」里的无编号文件），
    # 按目录内文件名顺序从区间起点依次补号
    missing = {}
    for path, info in items:
        if not info.get("episode"):
            missing.setdefault(str(Path(path).parent), []).append((path, info))
    for group in missing.values():
        rng = next((i.get("episode_range") for _, i in group if i.get("episode_range")), None)
        for index, (_, info) in enumerate(sorted(group), 1):
            if rng:
                info["episode"] = rng[0] + index - 1

    used = {info["episode"] for _, info in items if info.get("episode")}
    nxt = max(used) if used else 0
    for _, info in sorted(items):
        if info.get("episode"):
            continue
        nxt += 1
        while nxt in used:
            nxt += 1
        info["episode"] = nxt
        used.add(nxt)


def _pick_best_episode_copy(copies, locked_paths=None):
    """同一集有多份文件时选一份最优：已锁定副本 → 分辨率 → 中文字幕标记 → 体积。

    体积只在前两项打平时才用，避免把「低码率但有内嵌中字」的版本换掉；
    中文字幕优先是硬需求（"1109-1114-中字" vs 无字幕高码率版）。
    """
    locked = locked_paths or set()

    def score(item):
        path, info = item
        stat = info.get("_stat")
        size = getattr(stat, "st_size", 0) or 0
        # 只看文件名与直接父目录：合集根目录常带「内封简繁字幕」，
        # 用完整路径会让整包文件都被判成「带中字」而失去区分度。
        local_name = f"{Path(path).parent.name}/{Path(path).stem}"
        has_cn = 1 if _CN_SUB_HINT.search(local_name) else 0
        is_locked = 1 if str(path) in locked else 0
        return (is_locked, _RES_RANK.get(info.get("resolution") or "", 0), has_cn, size)

    return max(copies, key=score)


def _dedupe_episodes(items, locked_paths=None):
    """按 (季, 集) 去重，返回 {被丢弃路径: 保留路径}。"""
    buckets = {}
    for path, info in items:
        buckets.setdefault((info["season"], info["episode"]), []).append((path, info))
    dropped = {}
    for copies in buckets.values():
        if len(copies) < 2:
            continue
        keep_path, _ = _pick_best_episode_copy(copies, locked_paths)
        for path, _ in copies:
            if path != keep_path:
                dropped[path] = keep_path
    return dropped


# ------------------------------------------------------- 网盘/网络挂载优化

_REMOTE_FS = {"nfs", "smbfs", "afpfs", "cifs", "webdav", "davfs", "sshfs",
              "fuse", "fusefs", "osxfuse", "fuse-t", "9p", "nfs4"}
_mount_cache = None


def mount_table():
    """解析 ``mount`` 输出，返回 [(挂载点, 文件系统类型), ...]（长路径优先）。"""
    global _mount_cache
    if _mount_cache is not None:
        return _mount_cache
    table = []
    try:
        output = subprocess.run(["mount"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        output = ""
    for line in output.splitlines():
        match = re.match(r"^.+? on (.+?) \(([^,)]+)", line)
        if match:
            table.append((match.group(1), match.group(2).lower()))
    table.sort(key=lambda item: len(item[0]), reverse=True)
    _mount_cache = table
    return table


def remote_fs_type(path):
    """返回路径所在文件系统类型；本地磁盘返回空字符串。"""
    target = str(Path(path).resolve())
    for mountpoint, fstype in mount_table():
        if target == mountpoint or target.startswith(mountpoint.rstrip("/") + "/"):
            return fstype if fstype in _REMOTE_FS else ""
    return ""


def is_remote_path(path):
    return bool(remote_fs_type(path))


def _walk_video_files(root, excludes, min_size, media_type=None):
    """一次 scandir 遍历收集视频文件，并保留 stat 结果。

    ``os.walk`` 只给文件名，后面还要为每个文件单独 stat；网盘挂载（FUSE/NFS）
    上一次 stat 就是一次远端往返，1178 集会多花几分钟。scandir 的 DirEntry
    自带 stat 缓存，直接用可以省掉一半系统调用。

    蓝光原盘的 BDMV/CERTIFICATE、原声 CDs、电影目录下的 Specials/花絮等
    整棵子树在入栈前剪掉，避免把碟片附赠内容当成电影/剧集入库。
    """
    found = []
    stack = [str(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if is_junk_file_name(entry.name):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if is_disc_extras_dir(entry.name, media_type):
                                continue
                            stack.append(entry.path)
                            continue
                        if Path(entry.name).suffix.lower() not in VIDEO_EXTENSIONS:
                            continue
                        if any(word in entry.name.lower() for word in excludes):
                            continue
                        stat = entry.stat(follow_symlinks=False)
                        if min_size and stat.st_size < min_size:
                            continue
                        found.append((Path(entry.path), stat))
                    except OSError:
                        continue
        except OSError:
            continue
    found.sort(key=lambda item: str(item[0]))
    return [path for path, _ in found], {str(path): st for path, st in found}


# 字幕单独放一层子目录（外挂字幕 / Subs）很常见，扫描时也要认
_SUBTITLE_DIR_HINT = re.compile(r"字幕|subs?|subtitles?|外挂", re.I)


def _folder_has_subtitle(directory, exts) -> bool:
    """子目录里是否有字幕文件（只看一层，避免整库深扫）。"""
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.is_file() and Path(entry.name).suffix.lower() in exts:
                    return True
    except OSError:
        return False
    return False


def _dir_artifacts(directory, cache):
    """按目录缓存 nfo / 外挂字幕探测结果。

    原实现为每个视频文件都 iterdir() 一次目录：1178 集就要列 22 个目录
    1178 次。缓存后只列 22 次。
    """
    key = str(directory)
    if key in cache:
        return cache[key]
    nfo_stems, has_movie_nfo, has_subtitle = set(), False, False
    # .sup 是蓝光 PGS 图形字幕，和 .idx/.sub 一样属于外挂字幕
    subtitle_exts = {".srt", ".ass", ".ssa", ".sub", ".vtt", ".sup"}
    try:
        with os.scandir(key) as entries:
            for entry in entries:
                name = entry.name.lower()
                suffix = Path(name).suffix
                if suffix == ".nfo":
                    if name == "movie.nfo":
                        has_movie_nfo = True
                    else:
                        nfo_stems.add(Path(name).stem)
                elif suffix in subtitle_exts:
                    has_subtitle = True
                elif entry.is_dir() and _SUBTITLE_DIR_HINT.search(entry.name):
                    # 「外挂字幕 / Subs」单独一层的情况很常见，不能因此判成没字幕
                    if _folder_has_subtitle(entry.path, subtitle_exts):
                        has_subtitle = True
    except OSError:
        pass
    cache[key] = (nfo_stems, has_movie_nfo, has_subtitle)
    return cache[key]




def regroup_tv_titles(source_id=None, report=None):
    """重新按剧集目录聚合已有电视条目，修复“每集一部剧”的历史索引。"""
    with connect() as conn:
        sql = (
            "SELECT te.id AS episode_id, te.rel_path, te.title_id, te.season_number, "
            "te.episode_number, te.title, te.season_id FROM tv_episodes te "
            "JOIN media_titles mt ON mt.id=te.title_id WHERE mt.media_type='tv'"
        )
        params = []
        if source_id:
            sql += " AND te.source_id=?"
            params.append(source_id)
        rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]

    total = len(rows)
    if report:
        report(total=total, done=0, message=f"重新归类 {total} 个分集")
    groups = {}
    for index, row in enumerate(rows, 1):
        info = parse_tv_path(row["rel_path"])
        key = "tv:" + normalize_title(info["title"]).lower() + "|" + info["year"]
        group = groups.setdefault(key, {
            "title": info["title"], "year": info["year"], "source_id": None, "items": [],
        })
        group["items"].append((row, info))
        if report and index % 50 == 0:
            report(done=index, message=f"分析剧集 {index}/{total}")

    merged = 0
    created = 0
    absolute_keys = set()
    # 同一部剧同一季里解析不出集号的文件按文件名顺序补号，避免都落在第 0 集
    for key, group in groups.items():
        items = [(row["rel_path"], info) for row, info in group["items"]]
        if looks_absolute_numbering([info for _, info in items]):
            _apply_absolute_numbering(items)
            absolute_keys.add(key)
            continue
        buckets = {}
        for path_str, info in items:
            buckets.setdefault(info["season"], []).append((path_str, info))
        for bucket in buckets.values():
            _assign_missing_episodes(bucket)

    with connect() as conn:
        for key, group in groups.items():
            target = conn.execute(
                "SELECT * FROM media_titles WHERE media_key=? AND media_type='tv'", (key,)
            ).fetchone()
            if target:
                title_id = target["id"]
                conn.execute(
                    "UPDATE media_titles SET title=?, year=?, updated_at=? WHERE id=?",
                    (group["title"], group["year"], now(), title_id),
                )
                if key in absolute_keys:
                    conn.execute(
                        "UPDATE media_titles SET episode_order='absolute' WHERE id=?", (title_id,)
                    )
                else:
                    # 文件已改成官方季结构时，清掉旧文件名留下的绝对集号标记，
                    # 否则刮削/比较仍按 S01E{绝对} 处理，会误报大量缺失集。
                    conn.execute(
                        "UPDATE media_titles SET episode_order='' WHERE id=?", (title_id,)
                    )
            else:
                first_source = group["items"][0][0]
                source = conn.execute(
                    "SELECT source_id FROM tv_episodes WHERE id=?", (first_source["episode_id"],)
                ).fetchone()
                cur = conn.execute(
                    "INSERT INTO media_titles(source_id,media_key,media_type,title,year,updated_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (source["source_id"] if source else 0, key, "tv",
                     group["title"], group["year"], now()),
                )
                title_id = cur.lastrowid
                created += 1
                if key in absolute_keys:
                    conn.execute(
                        "UPDATE media_titles SET episode_order='absolute' WHERE id=?", (title_id,)
                    )

            season_ids = {}
            for row, info in group["items"]:
                season_number = info["season"]
                episode_number = info["episode"]
                if season_number not in season_ids:
                    season = conn.execute(
                        "SELECT id FROM tv_seasons WHERE title_id=? AND season_number=?",
                        (title_id, season_number),
                    ).fetchone()
                    if season:
                        season_id = season["id"]
                    else:
                        cur = conn.execute(
                            "INSERT INTO tv_seasons(title_id,season_number,updated_at) VALUES(?,?,?)",
                            (title_id, season_number, now()),
                        )
                        season_id = cur.lastrowid
                    season_ids[season_number] = season_id
                if info["episode_title"]:
                    conn.execute(
                        "UPDATE tv_episodes SET title_id=?,season_id=?,season_number=?,episode_number=?,"
                        "title=? WHERE id=?",
                        (title_id, season_ids[season_number], season_number, episode_number,
                         info["episode_title"], row["episode_id"]),
                    )
                elif _looks_like_residue(row.get("title")):
                    # 旧数据里用文件名碎片当分集标题的，重新解析后清空
                    conn.execute(
                        "UPDATE tv_episodes SET title_id=?,season_id=?,season_number=?,episode_number=?,"
                        "title='' WHERE id=?",
                        (title_id, season_ids[season_number], season_number, episode_number,
                         row["episode_id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE tv_episodes SET title_id=?,season_id=?,season_number=?,episode_number=? "
                        "WHERE id=?",
                        (title_id, season_ids[season_number], season_number, episode_number,
                         row["episode_id"]),
                    )
                if row["title_id"] != title_id:
                    merged += 1

        conn.execute(
            "UPDATE tv_seasons SET episode_count=(SELECT COUNT(*) FROM tv_episodes te "
            "WHERE te.season_id=tv_seasons.id)"
        )
        conn.execute("DELETE FROM tv_seasons WHERE episode_count=0")
        conn.execute(
            "UPDATE media_titles SET season_count=(SELECT COUNT(*) FROM tv_seasons ts "
            "WHERE ts.title_id=media_titles.id AND ts.season_number>0), episode_count=(SELECT COUNT(*) FROM tv_episodes te "
            "WHERE te.title_id=media_titles.id) WHERE media_type='tv'"
        )
        conn.execute("DELETE FROM media_titles WHERE media_type='tv' AND episode_count=0")

    if report:
        report(done=total, message=f"重新归类完成：{len(groups)} 部剧集")
    return {
        "total": total, "shows": len(groups), "created": created,
        "merged": merged, "errors": [],
    }


def _load_fingerprints(conn, source_id):
    return {
        r["path"]: dict(r) for r in conn.execute(
            "SELECT path,inode,mtime,size FROM scan_file_fingerprints WHERE source_id=?",
            (source_id,),
        )
    }


def _fingerprint_matches(fp, stat):
    """mtime/size 之外再比 inode，识别「保留时间戳的复制/替换」。"""
    return bool(fp) and int(fp["inode"] or 0) == int(stat.st_ino) \
        and abs(float(fp["mtime"] or 0) - stat.st_mtime) < 0.001 \
        and int(fp["size"] or 0) == stat.st_size


def _remember_fingerprint(conn, source_id, path_str, stat):
    conn.execute(
        "INSERT INTO scan_file_fingerprints(source_id,path,inode,mtime,size) VALUES(?,?,?,?,?) "
        "ON CONFLICT(source_id,path) DO UPDATE SET inode=excluded.inode,"
        "mtime=excluded.mtime,size=excluded.size",
        (source_id, path_str, int(stat.st_ino), stat.st_mtime, stat.st_size),
    )


def _prune_fingerprints(conn, source_id, seen, path_prefix=""):
    stale = [r["path"] for r in conn.execute(
        "SELECT path FROM scan_file_fingerprints WHERE source_id=?", (source_id,)
    ) if r["path"] not in seen and (not path_prefix or r["path"].startswith(path_prefix))]
    if stale:
        conn.executemany(
            "DELETE FROM scan_file_fingerprints WHERE source_id=? AND path=?",
            [(source_id, path) for path in stale],
        )


def source_tree_signature(root):
    """Whole-directory fingerprint used to skip an unchanged rescan.

    Includes file names, sizes, mtimes and inodes for every non-junk file, not
    just video files: adding an NFO/poster/subtitle is a real change and must
    invalidate the cache. Hidden macOS/Windows cache files are ignored so a
    Finder visit does not trigger a full library scan.
    """
    root = Path(root)
    digest = hashlib.sha256()
    if not root.is_dir():
        return ""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in {".git", "__pycache__", "@eaDir"})
        for name in sorted(filenames):
            if is_junk_file_name(name):
                continue
            path = Path(dirpath) / name
            try:
                st = path.stat()
            except OSError:
                continue
            try:
                rel = str(path.relative_to(root))
            except ValueError:
                rel = str(path)
            digest.update(
                f"{rel}\0{st.st_mtime_ns}\0{st.st_size}\0{st.st_ino}\n".encode("utf-8", "replace")
            )
    return digest.hexdigest()


_TMDB_ID_RE = re.compile(
    r"<id[^>]*\btype\s*=\s*['\"]tmdb['\"][^>]*>\s*(\d+)\s*</id>"
    r"|<\s*tmdbid\s*>\s*(\d+)\s*<\s*/\s*tmdbid\s*>",
    re.IGNORECASE,
)


_LOCAL_ART_KIND = {
    "poster": "poster", "fanart": "fanart", "banner": "banner",
    "thumb": "other", "landscape": "other", "clearart": "other", "clearlogo": "other",
}
_LOCAL_SEASON_POSTER_RE = re.compile(
    r"^season(?:(\d{2})|-specials)-poster\.(?:jpg|jpeg|png)$", re.IGNORECASE
)
_LOCAL_ID_RE = re.compile(r"(?i)<tmdbid>\s*(\d+)|<uniqueid[^>]*\btype=['\"]tmdb['\"][^>]*>\s*(\d+)")


def _read_local_nfo(path):
    """读取 tinyMediaManager/Emby 等软件写出的本地 NFO，只取需要的字段。"""
    import xml.etree.ElementTree as ET

    info = {}
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError, ValueError):
        return info

    def text(tag, default=""):
        node = root.find(tag)
        return (node.text or "").strip() if node is not None else default

    info["title"] = text("title") or text("originaltitle")
    info["original_title"] = text("originaltitle")
    info["year"] = text("year")[:10]
    info["overview"] = text("plot") or text("outline")

    ids = {name: text(name) for name in ("tmdbid", "imdbid", "tvdbid")}
    for uid in root.findall("uniqueid"):
        key = (uid.get("type") or "").lower()
        if key in ("tmdb", "imdb", "tvdb") and (uid.text or "").strip():
            if not ids.get(f"{key}id"):
                ids[f"{key}id"] = uid.text.strip()
    guide = text("episodeguide")
    if guide:
        try:
            parsed = json.loads(guide)
            for key in ("tmdb", "imdb", "tvdb"):
                if parsed.get(key) and not ids.get(f"{key}id"):
                    ids[f"{key}id"] = str(parsed[key])
        except (ValueError, TypeError):
            pass
    info.update({k: v for k, v in ids.items() if v})

    for rating in root.findall("./ratings/rating"):
        name = (rating.get("name") or "").lower()
        value = (rating.findtext("value") or "").strip()
        if value and name in ("themoviedb", "tmdb", "imdb", "default"):
            try:
                info["rating"] = float(value)
            except ValueError:
                pass
            break
    info["genres"] = [x.text.strip() for x in root.findall("genre") if (x.text or "").strip()]
    return info


def _adopt_local_artifacts(conn, row, title_dir):
    """把磁盘上已有的海报/NFO 补进库里（只填空值，不覆盖用户自定义内容）。

    返回 (external_id, 是否发现本地产物)。典型场景：资源已被 tinyMediaManager
    等软件刮削过，但本工具首次扫描只建了文件路径，poster_path 为空、列表显示
    未刮削。这里在扫描建库阶段就把本地产物认领回来，不需要重新联网刮削。
    """
    nfo_path = title_dir / ("tvshow.nfo" if row["media_type"] == "tv" else "movie.nfo")
    if not nfo_path.is_file():
        nfo_path = next(
            (p for p in (title_dir / "tvshow.nfo", title_dir / "movie.nfo") if p.is_file()),
            None,
        )
    info = _read_local_nfo(nfo_path) if nfo_path else {}
    ext_id = info.get("tmdbid") or info.get("imdbid") or info.get("tvdbid") or ""

    artwork = {}
    try:
        candidates = sorted(p for p in title_dir.iterdir() if p.is_file())
    except OSError:
        candidates = []
    for p in candidates:
        lower = p.name.lower()
        stem = Path(lower).stem
        if stem in _LOCAL_ART_KIND:
            artwork.setdefault(_LOCAL_ART_KIND[stem], p)
        m = _LOCAL_SEASON_POSTER_RE.match(p.name)
        if m:
            season_no = 0 if m.group(1) is None else int(m.group(1))
            artwork.setdefault(f"season_{season_no}", p)

    if not info and not artwork:
        return "", False

    sets, params = [], []
    field_map = {
        "poster": "poster_path", "fanart": "fanart_path", "banner": "banner_path",
    }
    for kind, column in field_map.items():
        if kind in artwork and not (row.get(column) or ""):
            sets.append(f"{column}=?")
            params.append(str(artwork[kind]))
    for key, column in (
        ("tmdbid", "tmdb_id"), ("imdbid", "imdb_id"), ("tvdbid", "tvdb_id"),
        ("original_title", "original_title"), ("year", "year"),
        ("overview", "overview"), ("title", "title"),
    ):
        if info.get(key) and not (row.get(column) or ""):
            sets.append(f"{column}=?")
            params.append(info[key])
    if info.get("rating") and not (row.get("rating") or 0):
        sets.append("rating=?")
        params.append(info["rating"])
    if nfo_path and not (row.get("last_scrape_at") or ""):
        try:
            from datetime import datetime
            modified = datetime.fromtimestamp(nfo_path.stat().st_mtime).isoformat(timespec="seconds")
        except OSError:
            modified = now()
        sets.append("last_scrape_at=?")
        params.append(modified)
    if sets:
        params.append(row["id"])
        conn.execute(f"UPDATE media_titles SET {','.join(sets)} WHERE id=?", params)

    for kind, p in artwork.items():
        if kind.startswith("season_"):
            season_no = int(kind.split("_")[1])
            conn.execute(
                "UPDATE tv_seasons SET poster_path=? WHERE title_id=? AND season_number=? "
                "AND (poster_path='' OR poster_path IS NULL)",
                (str(p), row["id"], season_no),
            )
        image_type = "other" if kind.startswith("season_") else kind
        exists = conn.execute(
            "SELECT 1 FROM media_images WHERE owner_type='title' AND owner_id=? "
            "AND image_type=? AND local_path=?", (row["id"], image_type, str(p)),
        ).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO media_images(owner_type,owner_id,image_type,local_path,selected,source_url) "
                "VALUES('title',?,?,?,1,'local')", (row["id"], image_type, str(p)),
            )
    return ext_id, True


def repair_scraped_from_artifacts(conn, source_id=None):
    """Restore scraped flags from on-disk NFOs and local artwork.

    A title can be scraped on disk (tvshow.nfo, poster, episode NFOs) while the
    DB flag is cleared by an older scan or a duplicated source. Re-reading the
    NFO is cheap and keeps the list state consistent without a network call.
    Returns the number of repaired titles.
    """
    sql = (
        "SELECT mt.*, "
        "(SELECT path FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS movie_path, "
        "(SELECT path FROM tv_episodes te WHERE te.title_id=mt.id ORDER BY te.id LIMIT 1) AS episode_path "
        "FROM media_titles mt WHERE 1=1"
    )
    params = ()
    if source_id:
        sql += " AND mt.source_id=?"
        params = (source_id,)
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    repaired = 0
    for row in rows:
        sample = row.get("episode_path") or row.get("movie_path") or ""
        if not sample:
            continue
        path = Path(sample)
        title_dir = path.parent
        if row["media_type"] == "tv" and re.match(
            r"^(season|specials|s\d+|extra)", title_dir.name, re.IGNORECASE
        ):
            title_dir = title_dir.parent
        was_scraped = bool(row.get("scraped"))
        ext_id, found = _adopt_local_artifacts(conn, row, title_dir)
        if not found:
            continue

        # NFO 的外链 ID 是「本机已刮削」的可靠证据；只有海报没有 NFO 时不猜。
        nfo = title_dir / ("tvshow.nfo" if row["media_type"] == "tv" else "movie.nfo")
        has_nfo = nfo.is_file() or (title_dir / "movie.nfo").is_file()
        if not was_scraped:
            if not ext_id or not has_nfo:
                continue
            conn.execute(
                "UPDATE media_titles SET scraped=1, "
                "scrape_provider=CASE WHEN scrape_provider='' OR scrape_provider IS NULL "
                "THEN 'local' ELSE scrape_provider END, updated_at=? WHERE id=?",
                (now(), row["id"]),
            )
            repaired += 1

        if row["media_type"] == "tv":
            conn.execute("UPDATE tv_seasons SET scraped=1 WHERE title_id=?", (row["id"],))
            for ep in conn.execute(
                "SELECT id, path FROM tv_episodes WHERE title_id=? AND scraped=0", (row["id"],)
            ).fetchall():
                try:
                    if Path(ep["path"]).with_suffix(".nfo").is_file():
                        conn.execute("UPDATE tv_episodes SET scraped=1 WHERE id=?", (ep["id"],))
                except (OSError, TypeError):
                    pass
        else:
            conn.execute(
                "UPDATE movie_files SET scraped=1 WHERE title_id=? AND scraped=0", (row["id"],)
            )
    return repaired


def scan_video_source(source_id, root, report=None, cancelled=None):
    """Scan one movie or TV source. Returns counts and errors."""
    root = Path(root)
    with connect() as conn:
        source = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
    if not source:
        return {"added": 0, "updated": 0, "removed": 0, "errors": ["数据源不存在"], "total": 0}

    media_type = source["media_type"] if source["media_type"] in ("movie", "tv") else "movie"
    min_size = float(source["min_size_mb"] or 0) * 1024 * 1024
    excludes = [x.strip().lower() for x in (source["exclude_patterns"] or "").split(",") if x.strip()]

    signature = source_tree_signature(root)
    with connect() as conn:
        repair_scraped_from_artifacts(conn, source_id)
        cached = conn.execute(
            "SELECT signature,result_json FROM scan_source_cache WHERE source_id=?", (source_id,)
        ).fetchone()
    if cached and cached["signature"] == signature and cached["result_json"]:
        try:
            result = json.loads(cached["result_json"])
        except (ValueError, TypeError):
            result = {}
        if report:
            report(done=int(result.get("total") or 0), message="目录未变更，跳过扫描")
        return {
            **result, "skipped": True, "unchanged": int(result.get("total") or 0),
            "errors": result.get("errors", []),
        }

    files, stats = _walk_video_files(root, excludes, min_size, media_type)

    total = len(files)
    added = updated = removed = 0
    errors = []
    seen = set()
    remember = []  # 本轮确认未变的文件，循环结束后一次性落库，避免逐文件开连接
    interrupted = False

    remote_fs = remote_fs_type(root)
    settings = get_settings()
    # 网盘/网络挂载默认不跑 ffprobe：每集都要拉远端头部，1178 集等于把整库
    # 读一遍，既慢又会触发网盘限流。文件名里的分辨率/编码已经够用。
    probe_enabled = not (remote_fs and str(settings.get("probe_remote") or "0") != "1")

    # 剧集先整体解析一次：既避免重复解析，也能对识别不到集号的文件统一补号
    tv_meta = {}
    tv_duplicates = {}
    tv_absolute = set()
    if media_type == "tv":
        for path in files:
            info = parse_tv_path(str(path.relative_to(root)))
            info["_stat"] = stats.get(str(path))
            tv_meta[str(path)] = info

        shows = {}
        for path_str, info in tv_meta.items():
            key = (normalize_title(info["title"]).lower(), info["year"])
            shows.setdefault(key, []).append((path_str, info))

        for key, items in shows.items():
            if looks_absolute_numbering([info for _, info in items]):
                _apply_absolute_numbering(items, stats)
                tv_absolute.add(key)
                continue
            buckets = {}
            for path_str, info in items:
                buckets.setdefault(info["season"], []).append((path_str, info))
            for bucket in buckets.values():
                _assign_missing_episodes(bucket)

        # 同一集存在多份文件（如正片 + 字幕组版本）时只保留画质最好的一份；
        # 其余记入 duplicate_files 供人工确认，不删任何文件。
        locked_paths = set()
        with connect() as conn:
            locked_paths = {r["path"] for r in conn.execute(
                "SELECT te.path FROM tv_episodes te JOIN media_titles mt ON te.title_id=mt.id "
                "WHERE mt.locked=1 AND mt.source_id=?", (source_id,)).fetchall()}
        for key, items in shows.items():
            for dropped, kept in _dedupe_episodes(items, locked_paths).items():
                tv_duplicates[dropped] = kept

    dir_cache = {}

    with connect() as conn:
        title_keys = {row["id"]: row["media_key"] for row in conn.execute(
            "SELECT id,media_key FROM media_titles WHERE source_id=? AND media_type='tv'",
            (source_id,),
        )}
        if media_type == "movie":
            existing = {r["path"]: dict(r) for r in conn.execute(
                "SELECT id,path,mtime,size FROM movie_files WHERE source_id=?", (source_id,)
            )}
        else:
            existing = {r["path"]: dict(r) for r in conn.execute(
                "SELECT id,path,mtime,size,title_id,season_number,episode_number,title,scraped "
                "FROM tv_episodes WHERE source_id=?", (source_id,)
            )}
        fingerprints = _load_fingerprints(conn, source_id)

    for index, path in enumerate(files, 1):
        if cancelled and cancelled():
            interrupted = True
            break
        try:
            path_str = str(path)
            if path_str in tv_duplicates:
                # 同一集的多余副本：不入库（文件保留在原处），只在重复清单里留痕
                seen.add(path_str)
                if path_str in existing:
                    with connect() as conn:
                        conn.execute("DELETE FROM tv_episodes WHERE path=?", (path_str,))
                if report:
                    report(done=index, message=f"扫描 {index}/{total}（跳过重复集）")
                continue
            stat = stats.get(path_str) or path.stat()
            seen.add(path_str)
            old = existing.get(path_str)
            fingerprint = fingerprints.get(path_str)
            if old and abs(old["mtime"] - stat.st_mtime) < 0.001 and old["size"] == stat.st_size:
                info = tv_meta.get(path_str)
                unchanged = True
                if info:
                    current_key = ("tv:" + normalize_title(info["title"]).lower()
                                   + "|" + info["year"])
                    unchanged = (
                        old.get("season_number") == info["season"]
                        and old.get("episode_number") == info["episode"]
                        and title_keys.get(old.get("title_id")) == current_key
                    )
                if unchanged:
                    # 首次见到该文件时补记指纹；已有指纹则必须 inode 也一致才跳过。
                    if fingerprint and not _fingerprint_matches(fingerprint, stat):
                        unchanged = False
                    else:
                        remember.append((path_str, stat))
                    if unchanged:
                        if report:
                            report(done=index, message=f"扫描 {index}/{total}")
                        continue

            parsed = parse_video_name(path.name)
            probe = probe_video(path) if probe_enabled else {}
            tech = _technical(parsed, probe, path, stat)
            rel_path = str(path.relative_to(root))
            nfo_stems, has_movie_nfo, dir_has_subtitle = _dir_artifacts(path.parent, dir_cache)
            has_nfo = 1 if (path.stem.lower() in nfo_stems or has_movie_nfo) else 0
            has_subtitle = 1 if dir_has_subtitle else 0

            with connect() as conn:
                if media_type == "movie":
                    media_key = "movie:" + rel_path
                    title_id, scraped, poster, fanart, banner = _upsert_title(
                        conn, source_id, media_key, "movie", parsed["title"], parsed["year"], rel_path
                    )
                    values = (
                        title_id, source_id, path_str, rel_path, tech["mtime"], tech["size"],
                        tech["format"], tech["resolution"], tech["codec"], tech["hdr"],
                        tech["audio_codec"], tech["audio_channels"], tech["frame_rate"],
                        tech["bitrate"], tech["bit_depth"], tech["duration"], tech["edition"],
                        tech["source_tag"], tech["group_tag"], has_nfo, has_subtitle,
                        tech["stream_subtitle_count"], tech["stream_info"], scraped, now(),
                    )
                    if old:
                        conn.execute(
                            "UPDATE movie_files SET title_id=?,rel_path=?,mtime=?,size=?,format=?,"
                            "resolution=?,codec=?,hdr=?,audio_codec=?,audio_channels=?,frame_rate=?,"
                            "bitrate=?,bit_depth=?,duration=?,edition=?,source_tag=?,group_tag=?,has_nfo=?,"
                            "has_subtitle=?,stream_subtitle_count=?,stream_info=?,scraped=?,updated_at=? WHERE id=?",
                            values[:1] + values[3:] + (old["id"],),
                        )
                        updated += 1
                    else:
                        conn.execute(
                            "INSERT INTO movie_files(title_id,source_id,path,rel_path,mtime,size,format,"
                            "resolution,codec,hdr,audio_codec,audio_channels,frame_rate,bitrate,bit_depth,"
                            "duration,edition,source_tag,group_tag,has_nfo,has_subtitle,stream_subtitle_count,"
                            "stream_info,scraped,updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            values,
                        )
                        added += 1
                else:
                    tv_info = tv_meta.get(path_str) or parse_tv_path(rel_path, parsed)
                    title_key = "tv:" + normalize_title(tv_info["title"]).lower() + "|" + tv_info["year"]
                    title_id, scraped, poster, fanart, banner = _upsert_title(
                        conn, source_id, title_key, "tv", tv_info["title"], tv_info["year"], rel_path
                    )
                    if tv_info.get("episode_order") == "absolute":
                        conn.execute(
                            "UPDATE media_titles SET episode_order='absolute' WHERE id=?",
                            (title_id,),
                        )
                    season_number = tv_info["season"]
                    episode_number = tv_info["episode"]
                    season_row = conn.execute(
                        "SELECT id FROM tv_seasons WHERE title_id=? AND season_number=?",
                        (title_id, season_number),
                    ).fetchone()
                    if season_row:
                        season_id = season_row["id"]
                    else:
                        cur = conn.execute(
                            "INSERT INTO tv_seasons(title_id,season_number,updated_at) VALUES(?,?,?)",
                            (title_id, season_number, now()),
                        )
                        season_id = cur.lastrowid
                    # 已刮削过的分集标题以库内值为准：文件名派生值（含 JAP、发布组名
                    # 等残留）不能覆盖刮削结果，否则重扫会把 TMDB 标题冲掉。
                    episode_title = tv_info["episode_title"]
                    if old and old.get("scraped") and old.get("title"):
                        episode_title = old["title"]
                    values = (
                        title_id, season_id, source_id, season_number, episode_number,
                        episode_title, path_str, rel_path, tech["mtime"], tech["size"],
                        tech["format"], tech["resolution"], tech["codec"], tech["hdr"],
                        tech["audio_codec"], tech["audio_channels"], tech["frame_rate"],
                        tech["bitrate"], tech["bit_depth"], tech["duration"], has_nfo,
                        has_subtitle, tech["stream_subtitle_count"], tech["stream_info"],
                        scraped, now(),
                    )
                    if old:
                        update_values = [values[i] for i in (
                            0, 1, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13,
                            14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25,
                        )]
                        conn.execute(
                            "UPDATE tv_episodes SET title_id=?,season_id=?,season_number=?,episode_number=?,"
                            "title=?,rel_path=?,mtime=?,size=?,format=?,resolution=?,codec=?,hdr=?,"
                            "audio_codec=?,audio_channels=?,frame_rate=?,bitrate=?,bit_depth=?,duration=?,"
                            "has_nfo=?,has_subtitle=?,stream_subtitle_count=?,stream_info=?,scraped=?,updated_at=? WHERE id=?",
                            update_values + [old["id"]],
                        )
                        updated += 1
                    else:
                        conn.execute(
                            "INSERT INTO tv_episodes(title_id,season_id,source_id,season_number,episode_number,"
                            "title,path,rel_path,mtime,size,format,resolution,codec,hdr,audio_codec,"
                            "audio_channels,frame_rate,bitrate,bit_depth,duration,has_nfo,has_subtitle,"
                            "stream_subtitle_count,stream_info,scraped,updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            values,
                        )
                        added += 1
            remember.append((path_str, stat))
        except Exception as exc:
            errors.append(f"{path}: {exc}")
        if report:
            report(done=index, message=f"扫描 {index}/{total}")

    if not interrupted:
        with connect() as conn:
            if media_type == "movie":
                stale = [r["id"] for r in conn.execute("SELECT id,path FROM movie_files WHERE source_id=?", (source_id,)) if r["path"] not in seen]
                if stale:
                    conn.executemany("DELETE FROM movie_files WHERE id=?", [(i,) for i in stale])
                    removed += len(stale)
                conn.execute(
                    "UPDATE media_titles SET file_count=(SELECT COUNT(*) FROM movie_files WHERE title_id=media_titles.id) "
                    "WHERE media_type='movie' AND source_id=?", (source_id,)
                )
                # 已锁定条目在扫描删除阶段跳过：不删记录、不删文件。
                conn.execute(
                    "DELETE FROM media_titles WHERE media_type='movie' AND source_id=? AND file_count=0 AND locked=0",
                    (source_id,))
            else:
                stale = [r["id"] for r in conn.execute("SELECT id,path FROM tv_episodes WHERE source_id=?", (source_id,)) if r["path"] not in seen]
                if stale:
                    conn.executemany("DELETE FROM tv_episodes WHERE id=?", [(i,) for i in stale])
                    removed += len(stale)
                conn.execute(
                    "UPDATE tv_seasons SET episode_count=(SELECT COUNT(*) FROM tv_episodes WHERE season_id=tv_seasons.id) "
                    "WHERE title_id IN (SELECT id FROM media_titles WHERE source_id=?)", (source_id,)
                )
                conn.execute("DELETE FROM tv_seasons WHERE episode_count=0")
                conn.execute(
                    "UPDATE media_titles SET season_count=(SELECT COUNT(*) FROM tv_seasons WHERE title_id=media_titles.id AND season_number>0), "
                    "episode_count=(SELECT COUNT(*) FROM tv_episodes WHERE title_id=media_titles.id) "
                    "WHERE media_type='tv' AND source_id=?", (source_id,)
                )
                # 已锁定条目在扫描删除阶段跳过。
                conn.execute(
                    "DELETE FROM media_titles WHERE media_type='tv' AND source_id=? AND episode_count=0 AND locked=0",
                    (source_id,))
                # 重复集清单：每次扫描重建，文件本身不动
                conn.execute("DELETE FROM duplicate_files WHERE source_id=?", (source_id,))
                for dropped, kept in tv_duplicates.items():
                    info = tv_meta.get(dropped) or {}
                    title_key = "tv:" + normalize_title(info.get("title") or "").lower() + "|" + (info.get("year") or "")
                    row = conn.execute(
                        "SELECT id FROM media_titles WHERE source_id=? AND media_key=?",
                        (source_id, title_key),
                    ).fetchone()
                    stat = stats.get(dropped)
                    conn.execute(
                        "INSERT INTO duplicate_files(source_id,title_id,season_number,episode_number,"
                        "path,kept_path,size,resolution,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (
                            source_id, row["id"] if row else None,
                            info.get("season") or 1, info.get("episode") or 0,
                            dropped, kept, getattr(stat, "st_size", 0) or 0,
                            info.get("resolution") or "", now(),
                        ),
                    )
            for path_str, stat in remember:
                _remember_fingerprint(conn, source_id, path_str, stat)
            _prune_fingerprints(conn, source_id, seen)
            conn.execute("UPDATE sources SET last_scan_at=? WHERE id=?", (now(), source_id))

    result = {
        "added": added, "updated": updated, "removed": removed,
        "errors": errors, "total": total, "media_type": media_type,
        "duplicates": len(tv_duplicates), "remote_fs": remote_fs,
        "probe": probe_enabled, "unchanged": len(remember),
        "skipped": False,
    }
    if not interrupted:
        # Only a complete pass may populate the cache; a cancelled scan must
        # not make a half-updated library look current on the next run.
        with connect() as conn:
            conn.execute(
                "INSERT INTO scan_source_cache(source_id,signature,result_json,updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
                "signature=excluded.signature, result_json=excluded.result_json, updated_at=excluded.updated_at",
                (source_id, signature, json.dumps(result, ensure_ascii=False), now()),
            )
    return result


def refresh_title_episodes(title_id):
    """增量重扫单个剧集的目录，把补录/新增的分集同步进库，再返回统计。

    扫盘不是实时的：用户往剧集目录补录某一季后，DB 里还是旧的集清单，
    剧集比较会把这些新集误报为「远端有、本地缺」。这个函数只扫描该剧目录，
    把新增文件解析入库、移除已不存在的文件记录，并把改动范围严格限制在
    本 title 内（不触碰同数据源下的其他剧集），供比较前调用。

    Returns: {"added": n, "updated": n, "removed": n, "total": n, "show_dir": str}
    """
    with connect() as conn:
        title = conn.execute(
            "SELECT mt.*, s.path AS source_path FROM media_titles mt "
            "JOIN sources s ON s.id=mt.source_id WHERE mt.id=? AND mt.media_type='tv'",
            (title_id,),
        ).fetchone()
        if not title:
            return {"added": 0, "updated": 0, "removed": 0, "total": 0,
                    "show_dir": "", "error": "剧集不存在"}
        source_path = Path(title["source_path"])
        existing = [dict(r) for r in conn.execute(
            "SELECT id,path,mtime,size,title_id,season_number,episode_number,title,scraped "
            "FROM tv_episodes WHERE title_id=?", (title_id,)
        )]
        source_id = title["source_id"]
        fingerprints = _load_fingerprints(conn, source_id)

    # 剧集根目录：用 artwork 的上溯逻辑跳过季目录与集数分区目录，
    # 否则只有一个季时公共父目录会停在 Season 01，补录的新季就扫不到。
    try:
        from video_artwork import _media_root
        show_dir, _ = _media_root("tv", title_id)
    except Exception:
        show_dir = None
    show_dir = Path(show_dir) if show_dir else None
    if not show_dir or not show_dir.is_dir():
        return {"added": 0, "updated": 0, "removed": 0, "total": 0,
                "show_dir": "", "error": "剧集目录不存在，跳过重扫"}

    settings = get_settings()
    excludes = [x.strip().lower() for x in
                (settings.get("exclude_patterns") or "").split(",") if x.strip()]
    min_size = float(settings.get("min_size_mb") or 0) * 1024 * 1024
    remote_fs = remote_fs_type(source_path)
    probe_enabled = not (remote_fs and str(settings.get("probe_remote") or "0") != "1")

    files, stats = _walk_video_files(show_dir, excludes, min_size, "tv")
    by_path = {r["path"]: r for r in existing}
    dir_cache, seen = {}, set()
    remember = []
    added = updated = removed = 0

    # 先解析该目录下所有剧集文件（目录名优先），供绝对集号/补号使用
    tv_meta = {}
    for path in files:
        try:
            rel = str(path.relative_to(source_path))
        except ValueError:
            continue
        info = parse_tv_path(rel)
        info["_stat"] = stats.get(str(path))
        tv_meta[str(path)] = info

    for index, path in enumerate(files, 1):
        path_str = str(path)
        seen.add(path_str)
        try:
            stat = stats.get(path_str) or path.stat()
            old = by_path.get(path_str)
            if old and abs(old["mtime"] - stat.st_mtime) < 0.001 and old["size"] == stat.st_size:
                fingerprint = fingerprints.get(path_str)
                if not fingerprint or _fingerprint_matches(fingerprint, stat):
                    remember.append((path_str, stat))
                    continue  # 未变动（inode 也一致）
            parsed = parse_video_name(path.name)
            probe = probe_video(path) if probe_enabled else {}
            tech = _technical(parsed, probe, path, stat)
            rel_path = str(path.relative_to(source_path))
            tv_info = tv_meta.get(path_str) or parse_tv_path(rel_path, parsed)
            nfo_stems, has_movie_nfo, dir_has_subtitle = _dir_artifacts(path.parent, dir_cache)
            has_nfo = 1 if (path.stem.lower() in nfo_stems or has_movie_nfo) else 0
            has_subtitle = 1 if dir_has_subtitle else 0
            season_number = tv_info["season"]
            episode_number = tv_info["episode"]
            episode_title = tv_info["episode_title"]
            if old and old.get("scraped") and old.get("title"):
                episode_title = old["title"]  # 已刮削标题不被文件名覆盖
            with connect() as conn:
                season_row = conn.execute(
                    "SELECT id FROM tv_seasons WHERE title_id=? AND season_number=?",
                    (title_id, season_number),
                ).fetchone()
                if season_row:
                    season_id = season_row["id"]
                else:
                    season_id = conn.execute(
                        "INSERT INTO tv_seasons(title_id,season_number,updated_at) VALUES(?,?,?)",
                        (title_id, season_number, now()),
                    ).lastrowid
                values = (
                    title_id, season_id, source_id, season_number, episode_number,
                    episode_title, path_str, rel_path, tech["mtime"], tech["size"],
                    tech["format"], tech["resolution"], tech["codec"], tech["hdr"],
                    tech["audio_codec"], tech["audio_channels"], tech["frame_rate"],
                    tech["bitrate"], tech["bit_depth"], tech["duration"], has_nfo,
                    has_subtitle, 0, now(),
                )
                if old:
                    conn.execute(
                        "UPDATE tv_episodes SET title_id=?,season_id=?,season_number=?,episode_number=?,"
                        "title=?,rel_path=?,mtime=?,size=?,format=?,resolution=?,codec=?,hdr=?,"
                        "audio_codec=?,audio_channels=?,frame_rate=?,bitrate=?,bit_depth=?,duration=?,"
                        "has_nfo=?,has_subtitle=?,scraped=?,updated_at=? WHERE id=?",
                        values + (old["id"],),
                    )
                    updated += 1
                else:
                    conn.execute(
                        "INSERT INTO tv_episodes(title_id,season_id,source_id,season_number,episode_number,"
                        "title,path,rel_path,mtime,size,format,resolution,codec,hdr,audio_codec,"
                        "audio_channels,frame_rate,bitrate,bit_depth,duration,has_nfo,has_subtitle,"
                        "scraped,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        values,
                    )
                    added += 1
                remember.append((path_str, stat))
        except Exception:
            continue

    # 只清理本 title 下已不存在于磁盘的分集，不影响同数据源其他剧集
    with connect() as conn:
        stale = [r["id"] for r in existing if r["path"] and r["path"] not in seen]
        if stale:
            conn.executemany("DELETE FROM tv_episodes WHERE id=?", [(i,) for i in stale])
            removed = len(stale)
        conn.execute(
            "UPDATE tv_seasons SET episode_count=(SELECT COUNT(*) FROM tv_episodes WHERE season_id=tv_seasons.id) "
            "WHERE title_id=?", (title_id,)
        )
        conn.execute("DELETE FROM tv_seasons WHERE title_id=? AND episode_count=0", (title_id,))
        conn.execute(
            "UPDATE media_titles SET season_count=(SELECT COUNT(*) FROM tv_seasons WHERE title_id=media_titles.id AND season_number>0), "
            "episode_count=(SELECT COUNT(*) FROM tv_episodes WHERE title_id=media_titles.id) WHERE id=?",
            (title_id,),
        )
        for path_str, stat in remember:
            _remember_fingerprint(conn, source_id, path_str, stat)
        _prune_fingerprints(conn, source_id, seen, str(show_dir))

    return {"added": added, "updated": updated, "removed": removed,
            "total": len(files), "show_dir": str(show_dir), "unchanged": len(remember)}
