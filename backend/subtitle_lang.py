"""外挂字幕的语言识别。

只依赖文本文件本身，不需要联网或第三方库：
1. 文件名后缀（zh-CN / zh-TW / chs / cht / .sc. / .tc. …）优先，最可靠；
2. 文件名无法判断时读取字幕正文的一小段，按字符集统计推断简中/繁中/日语/韩语/英语。

ASS/SSA 的对白在 ``Dialogue:`` 行最后一个逗号之后；SRT 对白在时间轴行之后。
为了不拖慢大批量扫描，只读文件头部有限字节，并带 (路径, mtime, size) 缓存。
"""
from __future__ import annotations

import codecs
import re
from pathlib import Path

SUBTITLE_EXT = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".sup"}

# 文件名里语言标记前面的分隔符：`xx.sc.ass`、`xx zh-CN.ass`、`xx[CHS].ass` 都算。
_SEP = r"(?:^|[._\-\s\[\(【（「])"
# 分隔符也接受 `chs&eng` 这种合写，用 \b 做右侧边界。
_FILENAME_LANG = [
    # 简体中文：zh-Hans / zh-CN / zh-SG、chs、sc(scjp)、GB/国标、简体/简中、simplified
    (rf"zh[-_.\s]?(?:hans|cn|sg|chs)|{_SEP}chs\b|{_SEP}sc(?:jp)?\b"
     rf"|{_SEP}simplified\b|简中|简体|中文简体|国标|{_SEP}gb\b", "简体中文"),
    # 繁体中文：zh-Hant / zh-TW / zh-HK / zh-MO、cht、tc(tcjp)、Big5、繁体/繁體、traditional
    (rf"zh[-_.\s]?(?:hant|tw|hk|mo|cht)|{_SEP}cht\b|{_SEP}tc(?:jp)?\b"
     rf"|{_SEP}traditional\b|big5|繁中|繁体|繁體|中文繁体|繁體中文", "繁体中文"),
    # 泛中文：zh / zho / chi / cmn / chn、chinese、中文、中字
    (rf"{_SEP}(?:zh|zho|chi|cmn|chn)\b|chinese|中文|中字|中文字幕", "中文"),
    # 英语
    (rf"{_SEP}(?:eng?|english)\b|英文|英语|英語", "英语"),
    # 日语：ja 是 Emby 用的 ISO 639-1 码，不能只认 jp/jpn
    (rf"{_SEP}(?:jpn?|ja)\b|japanese|日文|日语|日語", "日语"),
    # 韩语
    (rf"{_SEP}(?:kor?|ko)\b|korean|韩文|韩语|韓語|韓文|韩国语", "韩语"),
]

# 简繁差异高频字：只取字形差别明显、字幕里常见的字，避免误判。
_SIMPLIFIED = set("这们来说时还为会国学问间门队边过还进远连运动长车马鸟鱼书本页话语转录观众点无电发见识觉觉乐开关马鸟龙凤台湾单独难进退买卖东车丝线红绿级脏纸线结给绘纪纯约练细终组经统请读谢证评课谁识诉诊词话该详语误说请诸课诞谓讲谢译诗视规觅觉览观订计认讨让议训记讯讲论评识诉诊词试诚话该详语说读")  # noqa: E501
_TRADITIONAL = set("這們來說時還為會國學問間門隊邊過還進遠連運動長車馬鳥魚書本頁話語轉錄觀眾點無電發見識覺樂開關馬鳥龍鳳臺灣單獨難進退買賣東車絲線紅綠級髒紙線結給繪紀純約練細終組經統請讀謝證評課誰識訴診詞話該詳語誤說讀諸課誕謂講謝譯詩視規覓覺覽觀訂計認討讓議訓記訊講論評識訴診詞試誠話該詳語說讀")  # noqa: E501
# 补充高频简繁差异字：字幕里「个/個」「应/應」「从/從」等出现率很高，
# 只收录基本只在一侧使用的字，避免把两岸通用字算成证据。
_SIMPLIFIED |= set("个么应对从样场钱爱现实际机构图题类数术业员团园儿处声气军农医战断显极权岁环双变达许设传伤归风飞梦")
_TRADITIONAL |= set("個麼應對從樣場錢愛現實際機構圖題類數術業員團園兒處聲氣軍農醫戰斷顯極權歲環雙變達許設傳傷歸風飛夢")

# 假名与谚文范围
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")

# 每种语言读多少字节正文
_SAMPLE_BYTES = 256 * 1024
# ASS 覆盖样式块 {\an8\pos(...)} 与 HTML 风格标签
_TAG_RE = re.compile(r"\{[^{}]*\}|<[^>]+>|\\[nN]")
# ASS 矢量绘图/遮罩指令：`{\p1}m 0 -250 b -9 -180 ...`。这类行没有自然语言，
# 但指令字母 m/l/b 会被算进拉丁字母票，让纯中文歌词字幕被判成英语。
# 只剥掉行首的「命令 + 坐标序列」，同一行后面的真正对白仍保留参与统计。
_DRAWING_PREFIX_RE = re.compile(r"^\s*(?:[mlbnspc]\s*(?:[-+]?\d+(?:\.\d+)?\s*)+)+")

_cache = {}


def from_filename(name: str) -> str:
    """仅用文件名判断语言，无法判断返回空串。"""
    low = (name or "").lower()
    for pattern, label in _FILENAME_LANG:
        if re.search(pattern, low):
            return label
    return ""


_ENCODINGS = ("utf-8-sig", "utf-8", "big5", "gb18030", "utf-16")
_UTF16_BOM = (b"\xff\xfe", b"\xfe\xff")


def _decode_utf8_partial(raw: bytes):
    """按 UTF-8 解码，容忍末尾被截断的半个字符；不是 UTF-8 返回 None。

    ``from_content`` 只读文件头部，读取边界可能正好切在多字节字符中间，
    严格解码会把整段 UTF-8 判成「不合法」进而误判成 UTF-16/GB18030。
    """
    try:
        return codecs.getincrementaldecoder("utf-8")("strict").decode(raw, final=False)
    except UnicodeDecodeError:
        return None


def _utf16_endianness(raw: bytes) -> str:
    """无 BOM 的 UTF-16 靠 NUL 分布判断字节序；看不出返回空串。

    字幕正文必然混着 ASCII（时间轴、``Dialogue:``、换行），UTF-16LE 时高字节
    为 0。GB18030/Big5 正文里不会出现 0x00，所以「有明显 NUL 才是 UTF-16」，
    否则偶数长度的简体字幕会被 UTF-16 解码成一堆乱码。
    """
    sample = raw[:8192]
    if len(sample) < 4:
        return ""
    even = sum(1 for i in range(0, len(sample) - 1, 2) if sample[i] == 0)
    odd = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
    if even == odd or max(even, odd) < 2:
        return ""
    return "utf-16-le" if odd > even else "utf-16-be"


def detect_encoding(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            raw.decode("utf-8-sig")
            return "utf-8-sig"
        except UnicodeDecodeError:
            pass
    if _decode_utf8_partial(raw) is not None:
        return "utf-8"
    if raw.startswith(_UTF16_BOM):
        try:
            raw.decode("utf-16")
            return "utf-16"
        except UnicodeDecodeError:
            return ""  # BOM 说 UTF-16 但正文残缺，宁可放弃也不当 GBK 乱猜
    # 无 BOM 的 UTF-16：只认「NUL 字节明显」这种可靠信号，避免误伤 GBK/Big5
    guess = _utf16_endianness(raw)
    if guess:
        try:
            raw[: len(raw) - len(raw) % 2].decode(guess)
            return guess
        except UnicodeDecodeError:
            pass
    # GB18030 和 Big5 都能「成功」解码对方的字节，用简繁高频字打分决定，
    # 否则简体中文字幕会被误当 Big5 转成一堆乱码。
    ranked = []
    for enc in ("gb18030", "big5"):
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        simp = sum(1 for ch in text if ch in _SIMPLIFIED)
        trad = sum(1 for ch in text if ch in _TRADITIONAL)
        ranked.append((simp - trad, enc))
    return max(ranked)[1] if ranked else ""


def _decode(raw: bytes) -> str:
    enc = detect_encoding(raw)
    if enc == "utf-8":
        return _decode_utf8_partial(raw) or ""
    if enc:
        return raw.decode(enc, errors="ignore")
    return raw.decode("utf-8", errors="ignore")


def ensure_utf8(path) -> bool:
    """把外挂字幕转成 UTF-8 无 BOM。已是该格式时不写文件，返回是否转换。"""
    import os

    p = Path(path)
    if p.suffix.lower() not in SUBTITLE_EXT or not p.is_file():
        return False
    try:
        raw = p.read_bytes()
    except OSError:
        return False
    if raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        encoding = detect_encoding(raw)
    if encoding == "utf-8":
        return False
    if not encoding:
        return False  # 无法可靠解码时宁可保留原文件
    try:
        text = raw.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        return False
    tmp = p.with_name(p.name + ".utf8tmp")
    try:
        tmp.write_bytes(text.encode("utf-8"))
        os.replace(tmp, p)
        _cache.clear()
        return True
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


# Emby/Jellyfin 接受的 ISO 语言码；数据库里存的中文标签统一转成短码。
LANGUAGE_TAG = {
    "简体中文": "zh-Hans",
    "繁体中文": "zh-Hant",
    "中文": "zh",
    "英语": "en",
    "日语": "ja",
    "韩语": "ko",
}
_DEFAULT_FLAGS = [
    ("forced", "forced"), ("foreign", "forced"), ("强制", "forced"),
    ("sdh", "sdh"), ("听障", "sdh"), ("default", "default"),
    # defalut/defualt 是发布组常见的 default 错拼，认出来才能统一成 .default
    ("defalut", "default"), ("defualt", "default"),
]


def language_tag(label: str) -> str:
    return LANGUAGE_TAG.get(str(label or ""), "")


def subtitle_flags(name: str) -> str:
    low = str(name or "").lower()
    flags = []
    for token, flag in _DEFAULT_FLAGS:
        if re.search(rf"(?:^|[._\-\s]){re.escape(token)}(?=[._\-\s]|$)", low) and flag not in flags:
            flags.append(flag)
    return "".join(f".{flag}" for flag in flags)


def _clean_body(text: str) -> str:
    """去掉样式标签与行首 ASS 绘图指令，返回参与语言统计的正文。"""
    return _DRAWING_PREFIX_RE.sub("", _TAG_RE.sub("", text)).strip()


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
                body = _clean_body(parts[9])
                if body:
                    lines.append(body)
            continue
        if stripped.startswith("[") and stripped.endswith("]") and ":" in stripped:
            continue  # ASS Section，如 [Script Info]
        if re.match(r"^\d{1,2}:\d{2}:\d{2}[.,]\d{1,3}\s*-->\s*", stripped):
            continue  # SRT/VTT 时间轴
        if stripped.isdigit():
            continue  # SRT 序号
        if stripped.lower().startswith(("note:", "comment:", "title:", "script", "playres", "format:", "style:")):
            continue
        body = _clean_body(stripped)
        if body:
            lines.append(body)
    return lines


def from_content(path, max_bytes: int = _SAMPLE_BYTES) -> str:
    """读取字幕文件内容推断语言；无法判断返回空串。"""
    try:
        p = Path(path)
        stat = p.stat()
        if not stat.st_size:
            return ""
        if p.suffix.lower() == ".sup":
            return ""  # PGS 图形字幕没有文本，从二进制里只会读出乱码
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
