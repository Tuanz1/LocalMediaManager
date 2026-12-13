"""外挂字幕语言识别：文件名变体、编码容错与接入点回归。

覆盖用户反馈的《日常》`.defalut.ass`（无语言标记）以及 GB18030/Big5/UTF-16
混用导致的误判与转码损坏。只构造简化样本，不依赖外部媒体盘。
"""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import subtitle_lang  # noqa: E402
from subtitle_lang import detect, from_filename, language_tag, subtitle_flags  # noqa: E402

ASS_HEAD = "[Script Info]\nScriptType: v4.00+\n[Events]\n"


def _ass(lines, lang_body):
    return ASS_HEAD + "".join(
        f"Dialogue: 0,0:00:0{i}.00,0:00:0{i}.50,Default,,0,0,0,,{lang_body}\n"
        for i in range(1, lines + 1)
    )


def _srt(body):
    return f"1\n00:00:01,000 --> 00:00:02,000\n{body}\n"


# ---------- 文件名变体 ----------
@pytest.mark.parametrize("name,expected", [
    ("Show.zh-Hans.ass", "简体中文"),
    ("Show.zh-Hant.ass", "繁体中文"),
    ("Show.zh-CN.ass", "简体中文"),
    ("Show.zh_TW.ass", "繁体中文"),
    ("Show.zh CN.ass", "简体中文"),
    ("Show.sc.ass", "简体中文"),
    ("Show.tc.ass", "繁体中文"),
    ("Show.chs&eng.srt", "简体中文"),
    ("[CHS].ass", "简体中文"),
    ("[CHT].ass", "繁体中文"),
    ("Show.简体.ass", "简体中文"),
    ("Show.繁體.ass", "繁体中文"),
    ("Show.Simplified.srt", "简体中文"),
    ("Show.Traditional.srt", "繁体中文"),
    ("Show.ja.ass", "日语"),
    ("Show.ko.ass", "韩语"),
    ("Show.zh.srt", "中文"),
    ("Show.zho.srt", "中文"),
])
def test_filename_language_variants(name, expected):
    assert from_filename(name) == expected


def test_defalut_is_not_a_language_marker():
    """`defalut` 是 default 的错拼，不含语言信息，只能靠正文判断。"""
    name = "日常 - S01E02 - 日常的第二话.defalut.ass"
    assert from_filename(name) == ""


def test_defalut_spelling_maps_to_default_flag():
    name = "日常 - S01E02 - 日常的第二话.defalut.ass"
    assert subtitle_flags(name) == ".default"


def test_filename_without_marker_falls_back_to_content(tmp_path):
    sub = tmp_path / "日常 - S01E02 - 日常的第二话.defalut.ass"
    sub.write_text(_ass(4, "这是简体中文字幕，我们今天在学校见面"), encoding="utf-8")
    assert detect(sub) == "简体中文"
    assert language_tag(detect(sub)) == "zh-Hans"


# ---------- 编码 ----------
def test_utf16le_ass_with_bom(tmp_path):
    sub = tmp_path / "no_lang_tag.ass"
    text = _ass(4, "这是简体中文字幕")
    sub.write_bytes(b"\xff\xfe" + text.encode("utf-16-le"))
    assert detect(sub) == "简体中文"
    assert subtitle_lang.ensure_utf8(sub) is True
    assert not sub.read_bytes().startswith(b"\xff\xfe")
    assert "简体中文字幕" in sub.read_text(encoding="utf-8")


def test_utf16le_ass_without_bom(tmp_path):
    sub = tmp_path / "no_lang_tag.ass"
    sub.write_bytes(_ass(4, "这是简体中文字幕").encode("utf-16-le"))
    assert subtitle_lang.detect_encoding(sub.read_bytes()) == "utf-16-le"
    assert detect(sub) == "简体中文"


def _even_length_gbk_srt(body: str) -> bytes:
    """构造字节数为偶数的 GB18030 字幕：旧实现会把它误判成 UTF-16 并转坏。"""
    text = _srt(body)
    if len(text.encode("gb18030")) % 2:
        text = _srt(body + "A")
    raw = text.encode("gb18030")
    assert len(raw) % 2 == 0
    return raw


def test_even_length_gbk_is_not_misread_as_utf16(tmp_path):
    raw = _even_length_gbk_srt("简体中文对话")
    assert subtitle_lang.detect_encoding(raw) == "gb18030"
    sub = tmp_path / "show.chs.srt"
    sub.write_bytes(raw)
    assert detect(sub) == "简体中文"
    assert subtitle_lang.ensure_utf8(sub) is True
    assert "简体中文对话" in sub.read_text(encoding="utf-8")


def test_truncated_utf8_sample_is_not_misread_as_utf16():
    """from_content 只读文件头，截断处可能是半个汉字，不能因此判成 UTF-16。"""
    text = _srt("这是简体中文字幕").rstrip("\n") * 200
    raw = text.encode("utf-8")
    truncated = raw[:-1]  # 切在最后一个汉字中间
    with pytest.raises(UnicodeDecodeError):
        truncated.decode("utf-8")
    assert subtitle_lang.detect_encoding(truncated) == "utf-8"
    assert "简体中文字幕" in subtitle_lang._decode(truncated)


def test_traditional_content(tmp_path):
    sub = tmp_path / "no_lang.ass"
    sub.write_text(_ass(4, "我們明天在學校見面，這裡很有趣"), encoding="utf-8")
    assert detect(sub) == "繁体中文"


def test_graphic_subtitle_has_no_text_language(tmp_path):
    """PGS（.sup）是图形字幕，不能从二进制里猜出语言。"""
    sub = tmp_path / "Show.S01E01.sup"
    sub.write_bytes(b"PG" + b"\x00\x01" * 64 + b"\xff\x00" * 16)
    assert detect(sub) == ""


# ---------- ASS 特效绘图行 ----------
def test_ass_drawing_lines_do_not_pollute_votes(tmp_path):
    """矢量绘图行里的 m/l/b 不能被算成拉丁字母票，否则中文歌词会被判成英语。"""
    drawing = (r"{\p1}m 0 0 l 0 10 l 10 10 l 10 0 "
               r"b 20 5 30 15 40 25 b 50 35 60 45 70 55 b 80 65 90 75 100 85 s 110 90 120 95")
    body = "".join(
        f"Dialogue: 0,0:00:0{i}.00,0:00:0{i}.50,Default,,0,0,0,,{drawing}\n"
        for i in range(1, 21)
    ) + "".join(
        f"Dialogue: 0,0:01:0{i}.00,0:01:0{i}.50,Default,,0,0,0,,我们的明天会很美好\n"
        for i in range(1, 4)
    )
    sub = tmp_path / "想要成为影之实力者.defalut.ass"
    sub.write_text(ASS_HEAD + body, encoding="utf-8")
    assert detect(sub) == "简体中文"
    # 绘图行没有自然语言，清洗后应被丢弃
    assert all("m 0 -250" not in line for line in subtitle_lang._dialogue_lines(sub.read_text(encoding="utf-8")))


# ---------- 中日双语轨 ----------
def test_bilingual_japanese_chinese_track_is_chinese(tmp_path):
    """每句都有日文原文与中文翻译：假名不能把整体判定拉成日语。"""
    body = []
    for i in range(1, 9):
        body.append(f"Dialogue: 0,0:00:0{i}.00,0:00:0{i}.50,Default,,0,0,0,,"
                    f"おはようございます、今日もいい天気ですね\n")
        body.append(f"Dialogue: 0,0:00:0{i}.60,0:00:0{i}.90,Default,,0,0,0,,"
                    f"早上好，今天天气真不错呢\n")
    sub = tmp_path / "bilingual.ass"
    sub.write_text(ASS_HEAD + "".join(body), encoding="utf-8")
    label = detect(sub)
    assert label in ("中文", "简体中文")
    assert language_tag(label) in ("zh", "zh-Hans")


def test_japanese_only_track(tmp_path):
    sub = tmp_path / "jp.ass"
    sub.write_text(_ass(4, "そうだね、ありがとう"), encoding="utf-8")
    assert detect(sub) == "日语"


# ---------- 扫描入库：外挂字幕发现 ----------
def test_scanner_counts_sup_and_subtitle_subdir(tmp_path):
    import video_scanner

    (tmp_path / "Show - S01E01.mkv").write_bytes(b"video")
    subs = tmp_path / "外挂字幕"
    subs.mkdir()
    (subs / "Show - S01E01.sup").write_bytes(b"pgs")
    _, _, has_subtitle = video_scanner._dir_artifacts(str(tmp_path), {})
    assert has_subtitle is True


def test_scanner_without_subtitle(tmp_path):
    import video_scanner

    (tmp_path / "Show - S01E01.mkv").write_bytes(b"video")
    _, _, has_subtitle = video_scanner._dir_artifacts(str(tmp_path), {})
    assert has_subtitle is False


# ---------- 整理改名：语言码补全 ----------
def test_naming_accepts_zh_hans_tail():
    import video_naming

    assert video_naming._sidecar_tail("Show.zh-Hans.ass", "Show") == ".zh-Hans.ass"
    assert video_naming._sidecar_tail("Show.zh-Hans.forced.ass", "Show") == ".zh-Hans.forced.ass"


def test_naming_fills_missing_language_code(tmp_path):
    import video_naming

    sub = tmp_path / "Show.S01E01.defalut.ass"
    sub.write_text(_ass(4, "这是简体中文字幕"), encoding="utf-8")
    assert video_naming._localized_sub_tail(sub, ".defalut.ass") == ".zh-Hans.default.ass"
    assert video_naming._localized_sub_tail(sub, ".ass") == ".zh-Hans.ass"
    # 已带语言码或自定义标记时保持原样
    assert video_naming._localized_sub_tail(sub, ".zh-Hans.ass") == ".zh-Hans.ass"
    assert video_naming._localized_sub_tail(sub, ".commentary.ass") == ".commentary.ass"


def test_plan_tv_sidecars_adds_language_to_prefix_subtitle(tmp_path):
    import video_naming

    video = tmp_path / "Show.S01E01.mkv"
    video.write_bytes(b"video")
    sub = tmp_path / "Show.S01E01.defalut.ass"
    sub.write_text(_ass(4, "这是简体中文字幕"), encoding="utf-8")
    target_dir = tmp_path / "Season 01"
    rows = [{
        "path": str(video), "target_dir": str(target_dir),
        "new_name": "Show - S01E01 - Pilot.mkv",
        "season": 1, "episode": 1, "unknown": False,
    }]
    items = video_naming._plan_tv_sidecars(rows, {}, None)
    assert len(items) == 1
    assert items[0]["target_name"].endswith("Show - S01E01 - Pilot.zh-Hans.default.ass")
