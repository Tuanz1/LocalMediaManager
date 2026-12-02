"""外挂字幕的语言识别。

只依赖文本文件本身，不需要联网或第三方库：
1. 文件名后缀（zh-CN / zh-TW / chs / cht / .sc. / .tc. …）优先，最可靠；
2. 文件名无法判断时读取字幕正文的一小段，按字符集统计推断简中/繁中/日语/韩语/英语。

ASS/SSA 的对白在 ``Dialogue:`` 行最后一个逗号之后；SRT 对白在时间轴行之后。
为了不拖慢大批量扫描，只读文件头部有限字节，并带 (路径, mtime, size) 缓存。
"""
from __future__ import annotations

import re
from pathlib import Path

SUBTITLE_EXT = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".sup"}

# 文件名语言标记：顺序即优先级（zh-Hans 必须先于泛化的 zh / chi）
_FILENAME_LANG = [
    (r"zh[-_.]?(?:hans|cn|sg)|(?:^|[._\-])chs\b|(?:^|[._\-])sc\b|简中|简体|中文简体|国标|gb\b", "简体中文"),
    (r"zh[-_.]?(?:hant|tw|hk|mo)|(?:^|[._\-])cht\b|(?:^|[._\-])tc\b|繁中|繁体|中文繁体|big5", "繁体中文"),
    (r"(?:^|[._\-])chi\b|chinese|中文|中字", "中文"),
    (r"(?:^|[._\-])eng?\b|english|英文|英语", "英语"),
    (r"(?:^|[._\-])jpn?\b|japanese|日文|日语", "日语"),
    (r"(?:^|[._\-])kor?\b|korean|韩文|韩语", "韩语"),
]

# 简繁差异高频字：只取字形差别明显、字幕里常见的字，避免误判。
_SIMPLIFIED = set("这们来说时还为会国学问间门队边过还进远连运动长车马鸟鱼书本页话语转录观众点无电发见识觉觉乐开关马鸟龙凤台湾单独难进退买卖东车丝线红绿级脏纸线结给绘纪纯约练细终组经统请读谢证评课谁识诉诊词话该详语误说请诸课诞谓讲谢译诗视规觅觉览观订计认讨让议训记讯讲论评识诉诊词试诚话该详语说读")  # noqa: E501
_TRADITIONAL = set("這們來說時還為會國學問間門隊邊過還進遠連運動長車馬鳥魚書本頁話語轉錄觀眾點無電發見識覺樂開關馬鳥龍鳳臺灣單獨難進退買賣東車絲線紅綠級髒紙線結給繪紀純約練細終組經統請讀謝證評課誰識訴診詞話該詳語誤說讀諸課誕謂講謝譯詩視規覓覺覽觀訂計認討讓議訓記訊講論評識訴診詞試誠話該詳語說讀")  # noqa: E501

# 假名与谚文范围
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")

# 每种语言读多少字节正文
_SAMPLE_BYTES = 256 * 1024
# ASS 覆盖样式块 {\an8\pos(...)} 与 HTML 风格标签
_TAG_RE = re.compile(r"\{[^{}]*\}|<[^>]+>|\\[nN]")

_cache = {}


def from_filename(name: str) -> str:
    """仅用文件名判断语言，无法判断返回空串。"""
    low = (name or "").lower()
    for pattern, label in _FILENAME_LANG:
        if re.search(pattern, low):
            return label
    return ""


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "big5", "gb18030", "utf-16"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="ignore")


def _dialogue_lines(text: str):
    """抽取字幕正文行，跳过 ASS 头/SRT 序号与时间轴。"""
    lines = []
    for line in text.splitlines()[:2000]:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith("dialogue:"):
            # ASS: 第 10 个字段之后是对白
            parts = stripped.split(",", 9)
            if len(parts) == 10:
                lines.append(_TAG_RE.sub("", parts[9]))
            continue
        if stripped.startswith("[") and stripped.endswith("]") and ":" in stripped:
            continue  # ASS Section，如 [Script Info]
        if re.match(r"^\d{1,2}:\d{2}:\d{2}[.,]\d{1,3}\s*-->\s*", stripped):
            continue  # SRT/VTT 时间轴
        if stripped.isdigit():
            continue  # SRT 序号
        if stripped.lower().startswith(("note:", "comment:", "title:", "script", "playres", "format:", "style:")):
            continue
        lines.append(_TAG_RE.sub("", stripped))
    return lines


def from_content(path, max_bytes: int = _SAMPLE_BYTES) -> str:
    """读取字幕文件内容推断语言；无法判断返回空串。"""
    try:
        p = Path(path)
        stat = p.stat()
        if not stat.st_size:
            return ""
        with p.open("rb") as fh:
            raw = fh.read(max_bytes)
    except OSError:
        return ""
    text = _decode(raw)
    lines = _dialogue_lines(text)
    if not lines:
        return ""

    # 逐行投票：双语字幕（如日语原文轨 + 中文翻译轨）不能把整篇字符混在一起，
    # 否则假名多的一轨会把纯中文轨盖掉。以「行」为单位判定后再取多数。
    votes = {"简体中文": 0, "繁体中文": 0, "中文": 0, "日语": 0, "韩语": 0, "英语": 0}
    for body in lines:
        if not body.strip():
            continue
        kana = len(_KANA_RE.findall(body))
        hangul = len(_HANGUL_RE.findall(body))
        cjk = len(_CJK_RE.findall(body))
        latin = len(_LATIN_RE.findall(body))
        if kana >= 2 and kana >= cjk:
            votes["日语"] += 1
            continue
        if hangul >= 2 and hangul >= cjk:
            votes["韩语"] += 1
            continue
        simp = sum(1 for ch in body if ch in _SIMPLIFIED)
        trad = sum(1 for ch in body if ch in _TRADITIONAL)
        if simp > trad and simp >= 1:
            votes["简体中文"] += 1
        elif trad > simp and trad >= 1:
            votes["繁体中文"] += 1
        elif cjk >= 2:
            votes["中文"] += 1
        elif latin >= 8 and latin > cjk:
            votes["英语"] += 1

    # 中文三种票合并后再与日/韩/英比较，避免「简中+繁中」分散票被日语反超
    zh = votes["简体中文"] + votes["繁体中文"] + votes["中文"]
    best_other = max(votes["日语"], votes["韩语"], votes["英语"])
    if zh >= best_other and zh > 0:
        simp, trad = votes["简体中文"], votes["繁体中文"]
        if simp > trad * 1.5 and simp >= 2:
            return "简体中文"
        if trad > simp * 1.5 and trad >= 2:
            return "繁体中文"
        if simp or trad:
            return "简体中文" if simp >= trad else "繁体中文"
        return "中文"
    if best_other <= 0:
        return ""
    return max((k for k in ("日语", "韩语", "英语")), key=lambda k: votes[k])


def detect(path, name: str | None = None) -> str:
    """综合文件名与内容识别字幕语言，返回中文标签或空串。

    文件名标记优先（发布组写得最准），内容作为兜底与交叉验证。
    """
    p = Path(path)
    label = from_filename(name or p.name)
    if label and label != "中文":
        return label
    try:
        stat = p.stat()
    except OSError:
        return label
    key = (str(p), stat.st_mtime_ns, stat.st_size)
    if key in _cache:
        content_label = _cache[key]
    else:
        content_label = from_content(p)
        if len(_cache) > 512:
            _cache.clear()
        _cache[key] = content_label
    if content_label == "中文":
        return label or content_label
    return content_label or label
