"""核心纯函数回归测试。

只覆盖不依赖数据库/网络的函数，重点锁住两个曾经出过 bug 的点：
1. 搜索词清洗（带方括号标签的资源匹配不到 TMDB）
2. 同内容文件判定（重命名时把「同内容副本」误判为冲突）
"""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from video_scrape import clean_search_title  # noqa: E402
from video_scanner import _rate  # noqa: E402
from video_naming import _same_file_content  # noqa: E402


# ---------- 搜索词清洗 ----------
@pytest.mark.parametrize("raw,expected", [
    ("[1080p][WEB-DL] 海贼王 (1999)", "海贼王"),
    ("【国粤双语】寄生虫 (2019)", "寄生虫"),
    ("[VCB-Studio] 葬送的芙莉莲 [1080p][简中]", "葬送的芙莉莲"),
    ("我不是药神（2018）【蓝光原盘REMUX】", "我不是药神"),
    ("V字仇杀队 (2006)", "V字仇杀队"),
    ("", ""),
    ("   ", ""),
])
def test_clean_search_title(raw, expected):
    assert clean_search_title(raw) == expected


# ---------- ffprobe 帧率换算 ----------
@pytest.mark.parametrize("raw,expected", [
    ("24000/1001", "23.976"),
    ("30000/1001", "29.97"),
    ("25/1", "25.0"),
    ("", ""),
    ("abc", ""),
    ("0/0", ""),
])
def test_rate(raw, expected):
    assert _rate(raw) == expected


# ---------- 同内容文件判定 ----------
def _write(path: Path, data: bytes):
    path.write_bytes(data)
    return path


def test_same_file_content_identical(tmp_path):
    head = b"x" * 4096
    a = _write(tmp_path / "a.mkv", head + b"middle" + head)
    b = _write(tmp_path / "b.mkv", head + b"middle" + head)
    assert _same_file_content(a, b) is True


def test_same_file_content_differs(tmp_path):
    a = _write(tmp_path / "a.mkv", b"x" * 8192)
    b = _write(tmp_path / "b.mkv", b"y" * 8192)
    assert _same_file_content(a, b) is False


def test_same_file_content_size_mismatch(tmp_path):
    a = _write(tmp_path / "a.mkv", b"x" * 8192)
    b = _write(tmp_path / "b.mkv", b"x" * 4096)
    assert _same_file_content(a, b) is False


def test_same_file_content_missing_target(tmp_path):
    a = _write(tmp_path / "a.mkv", b"x" * 1024)
    assert _same_file_content(a, tmp_path / "nope.mkv") is False


# ---------- 同名目标目录：并入而不是阻断全部重命名 ----------
def test_apply_media_merges_into_existing_folder(tmp_path, monkeypatch):
    """目标「片名 (年份)/」已存在（只有海报/NFO）时，应把视频并入而不是拒绝。"""
    import sqlite3
    import sys

    backend = str(Path(__file__).resolve().parents[1] / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    import video_naming
    import nfo

    root = tmp_path / "movies"
    root.mkdir()
    src = root / "收集层" / "合集"
    src.mkdir(parents=True)
    dst = root / "神偷奶爸 (2010)"
    dst.mkdir()
    (dst / "poster.jpg").write_bytes(b"poster")  # 已有的封面必须保留
    video = src / "卑鄙的我.Despicable.Me.2010.mp4"
    video.write_bytes(b"movie")

    target_video = dst / "神偷奶爸 (2010).mp4"
    plan = {
        "title": {"id": 1, "title": "神偷奶爸", "year": 2010,
                  "media_type": "movie", "source_path": str(root)},
        "items": [
            {"kind": "folder", "current": str(src), "target": str(dst),
             "current_name": src.name, "target_name": dst.name, "reason": ""},
            {"kind": "file", "current": str(video), "target": str(target_video),
             "current_name": video.name, "target_name": target_video.name, "reason": ""},
        ],
        "show_dir": str(src), "folder_target": str(dst),
        "season_dirs": {}, "warnings": [],
    }

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE movie_files (id INTEGER PRIMARY KEY, title_id INTEGER, path TEXT, "
                 "rel_path TEXT, has_nfo INTEGER, updated_at TEXT)")
    conn.execute("INSERT INTO movie_files (id, title_id, path, rel_path, has_nfo, updated_at) "
                 "VALUES (1, 1, ?, ?, 0, '')", (str(video), str(video.relative_to(root))))
    conn.execute("CREATE TABLE media_images (id INTEGER PRIMARY KEY, local_path TEXT, "
                 "owner_type TEXT, owner_id INTEGER)")
    conn.execute("CREATE TABLE media_titles (id INTEGER PRIMARY KEY, poster_path TEXT, "
                 "fanart_path TEXT, banner_path TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO media_titles (id, poster_path, fanart_path, banner_path, updated_at) "
                 "VALUES (1, '', '', '', '')")

    monkeypatch.setattr(video_naming, "build_plan", lambda _media_id: plan)
    monkeypatch.setattr(video_naming, "_remote_write_blocked", lambda _path: "")
    monkeypatch.setattr(video_naming, "connect", lambda: conn)
    monkeypatch.setattr(nfo, "sync_existing_nfo_title", lambda *a, **kw: None)

    result = video_naming.apply_media(1)
    assert result["ok"] is True, result
    assert target_video.is_file(), "视频应搬入已存在的目标目录"
    assert (dst / "poster.jpg").is_file(), "已有封面不能被覆盖或删除"
    assert not src.exists(), "搬空后的源目录应被清理"
    assert conn.execute("SELECT path FROM movie_files WHERE id=1").fetchone()["path"] == str(target_video)
    assert any("已存在" in s for s in result["skipped"])


# ---------- 带剧名的季目录：三季必须归一为同一部剧 ----------
def test_named_season_dir_number():
    from video_scanner import _season_dir_number, _dir_episode_info

    assert _season_dir_number("碧藍之海 S1") == 1
    assert _season_dir_number("Grand Blue Season 2") == 2
    assert _season_dir_number("某剧 第3季") == 3
    # 发布组目录名中间的 S2 不能当季目录
    assert _season_dir_number("[Moozzi2] Grand Blue S2 (BD 1920x1080 x265-10Bit Flac)") is None
    assert _dir_episode_info("碧藍之海 S3") == (3, None)


def test_parse_tv_path_groups_three_seasons():
    from video_scanner import parse_tv_path

    base = Path("/Volumes/Media4T/download/节目/碧蓝之海 (2018)")
    paths = [
        base / "碧藍之海 S1" / "[VCB-Studio] Grand Blue 10-bit 1080p HEVC BDRip [Fin]"
        / "[VCB-Studio] Grand Blue [01][Ma10p_1080p][x265_flac_aac].mkv",
        base / "碧藍之海 S2" / "[Moozzi2] Grand Blue S2 (BD 1920x1080)"
        / "[Moozzi2] Grand Blue S2 - 01.mkv",
        base / "碧藍之海 S3" / "[LoliHouse][01-12][1080p][简繁内封字幕]"
        / "[LoliHouse] Grand Blue S3 - 01.mkv",
    ]
    results = [parse_tv_path(str(p)) for p in paths]
    assert [(r["title"], r["year"], r["season"]) for r in results] == [
        ("碧蓝之海", "2018", 1),
        ("碧蓝之海", "2018", 2),
        ("碧蓝之海", "2018", 3),
    ]


# ---------- 外挂字幕：子目录 + 裸集号 + 内容语言 ----------
def test_subtitle_recursive_match_by_bare_episode(tmp_path):
    import app

    (tmp_path / "外挂字幕").mkdir()
    (tmp_path / "[01].mkv").write_bytes(b"video")
    sub = tmp_path / "外挂字幕" / "[UHA-WINGS][Grand Blue][01].sc.ass"
    sub.write_text(
        "[Script Info]\nScriptType: v4.00+\n[Events]\n"
        "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,这是一个中文字幕测试\n",
        encoding="utf-8",
    )
    (tmp_path / "外挂字幕" / "[02].sc.ass").write_text("Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,另一集\n",
                                                     encoding="utf-8")

    found = app._sidecar_subtitles(str(tmp_path / "[01].mkv"))
    assert len(found) == 1
    assert found[0]["file"] == sub.name
    assert found[0]["language"] == "简体中文"


def test_subtitle_language_from_content(tmp_path):
    import subtitle_lang

    sc = tmp_path / "no_lang_tag.ass"
    sc.write_text(
        "[Events]\nDialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,本字幕由手抄组制作\n"
        "Dialogue: 0,0:00:04.00,0:00:06.00,Default,,0,0,0,,我们明天在学校见\n",
        encoding="utf-8",
    )
    assert subtitle_lang.detect(sc) == "简体中文"

    jp = tmp_path / "japanese.srt"
    jp.write_text("1\n00:00:01,000 --> 00:00:03,000\nおはようございます\n", encoding="utf-8")
    assert subtitle_lang.detect(jp) == "日语"
