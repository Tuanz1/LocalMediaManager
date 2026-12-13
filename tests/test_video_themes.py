"""主题曲刮削离线单测（不联网）。

网络层通过 monkeypatch 替换 _bangumi_search / _jikan_search 等 fetch 函数，
数据库用 tmp_path 里的隔离 SQLite，覆盖关系映射、Jikan 解析、匹配阈值、整体
替换与排序。
"""
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import video_themes  # noqa: E402


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    conn = sqlite3.connect(tmp_path / "test.db")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE media_themes ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, title_id INTEGER NOT NULL, "
        "kind TEXT NOT NULL, order_no INTEGER NOT NULL DEFAULT 1, "
        "song TEXT NOT NULL DEFAULT '', artist TEXT NOT NULL DEFAULT '', "
        "source TEXT DEFAULT '', external_id TEXT DEFAULT '', updated_at TEXT NOT NULL, "
        "local_path TEXT DEFAULT '', audio_source TEXT DEFAULT '', "
        "audio_updated_at TEXT DEFAULT '')"
    )

    @contextmanager
    def fake_connect():
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    monkeypatch.setattr(video_themes, "connect", fake_connect)
    yield conn
    conn.close()


# 1. Bangumi 关系文案映射 + 顺序编号
def test_bangumi_relation_mapping_and_numbering():
    assert video_themes.relation_to_kind("片头曲") == "op"
    assert video_themes.relation_to_kind("片尾曲") == "ed"
    assert video_themes.relation_to_kind("插入曲") == "in"
    assert video_themes.relation_to_kind("主题歌") == "theme"
    assert video_themes.relation_to_kind("角色") == ""

    items = video_themes.number_items([
        {"kind": "op", "song": "A"},
        {"kind": "op", "song": "B"},
        {"kind": "ed", "song": "C"},
        {"kind": "op", "song": "D"},
    ])
    assert [it["order_no"] for it in items] == [1, 2, 1, 3]


# 2. Jikan 解析
def test_parse_jikan_theme():
    parsed = video_themes.parse_jikan_theme('OP1: "勇者" by YOASOBI')
    assert parsed["song"] == "勇者"
    assert parsed["artist"] == "YOASOBI"
    assert parsed["order_no"] == 1
    assert parsed["kind"] == "op"

    ed = video_themes.parse_jikan_theme('ED2: "Anytime Anywhere" by milet', "ed")
    assert ed["kind"] == "ed"
    assert ed["order_no"] == 2
    assert ed["song"] == "Anytime Anywhere"
    assert ed["artist"] == "milet"

    # 解析不到时整条塞进 song、artist 留空
    fallback = video_themes.parse_jikan_theme('无格式的自由文本')
    assert fallback["song"] == "无格式的自由文本"
    assert fallback["artist"] == ""


# 3. 匹配分不足 0.6 → matched=False 且不写库
def test_match_score_below_threshold_no_write(isolated_db, monkeypatch):
    assert video_themes.match_score(
        {"title": "葬送的芙莉莲", "year": "2023"},
        {"name": "进击的巨人", "name_cn": "Attack on Titan", "date": "2013-04-07"},
    ) < 0.6

    monkeypatch.setattr(video_themes, "_bangumi_search", lambda p, q: [
        {"id": 1, "name": "進撃の巨人", "name_cn": "进击的巨人", "date": "2013-04-07"},
    ])
    monkeypatch.setattr(video_themes, "_jikan_search", lambda p, q: [])
    res = video_themes.fetch_themes({"title": "葬送的芙莉莲", "year": "2023"}, {})
    assert res["matched"] is False
    assert isolated_db.execute("SELECT COUNT(*) FROM media_themes").fetchone()[0] == 0


# 4. store_themes 整体替换而非累加
def test_store_themes_replaces(isolated_db):
    video_themes.store_themes(1, [
        {"kind": "op", "order_no": 1, "song": "A", "artist": "X"},
        {"kind": "op", "order_no": 2, "song": "B", "artist": "Y"},
    ], "bangumi", "42")
    assert isolated_db.execute(
        "SELECT COUNT(*) FROM media_themes WHERE title_id=1").fetchone()[0] == 2

    video_themes.store_themes(1, [
        {"kind": "ed", "order_no": 1, "song": "C", "artist": "Z"},
    ], "jikan", "99")
    rows = isolated_db.execute(
        "SELECT * FROM media_themes WHERE title_id=1").fetchall()
    assert len(rows) == 1
    assert rows[0]["song"] == "C"
    assert rows[0]["source"] == "jikan"


# 5. load_themes 排序 op→ed→in→theme、同组按 order_no
def test_load_themes_sorting(isolated_db):
    video_themes.store_themes(1, [
        {"kind": "theme", "order_no": 1, "song": "TM", "artist": ""},
        {"kind": "ed", "order_no": 2, "song": "ED2", "artist": ""},
        {"kind": "op", "order_no": 2, "song": "OP2", "artist": ""},
        {"kind": "in", "order_no": 1, "song": "IN1", "artist": ""},
        {"kind": "op", "order_no": 1, "song": "OP1", "artist": ""},
        {"kind": "ed", "order_no": 1, "song": "ED1", "artist": ""},
    ], "bangumi", "42")
    items = video_themes.load_themes(1)
    assert [it["kind"] for it in items] == ["op", "op", "ed", "ed", "in", "theme"]
    assert [it["song"] for it in items[:2]] == ["OP1", "OP2"]
    assert [it["song"] for it in items[2:4]] == ["ED1", "ED2"]


# 6. Bangumi 失败时 Jikan 兜底（JIKAN_DETAIL_URL 曾被引用但未定义）
def test_jikan_fallback_when_bangumi_fails(isolated_db, monkeypatch):
    def bangumi_down(provider, query):
        raise RuntimeError("bangumi down")

    monkeypatch.setattr(video_themes, "_bangumi_search", bangumi_down)
    monkeypatch.setattr(video_themes, "_jikan_search", lambda p, q: [
        {"mal_id": 52991, "title": "Sousou no Frieren",
         "title_english": "Frieren: Beyond Journey's End",
         "title_japanese": "葬送のフリーレン", "year": 2023},
    ])
    monkeypatch.setattr(video_themes, "_jikan_detail", lambda p, mal_id: {"data": {"theme": {
        "openings": ['OP1: "The Brave" by YOASOBI'],
        "endings": ['ED1: "Anytime Anywhere" by milet'],
    }}})
    monkeypatch.setattr(video_themes, "_cache_get", lambda key: None)
    monkeypatch.setattr(video_themes, "_cache_set", lambda key, value: None)

    res = video_themes.fetch_themes(
        {"title": "葬送的芙莉莲", "original_title": "葬送のフリーレン", "year": "2023"},
        {}, force=True,
    )
    assert res["matched"] is True
    assert res["source"] == "jikan"
    parsed = {(it["kind"], it["song"]) for it in res["items"]}
    assert ("op", "The Brave") in parsed
    assert ("ed", "Anytime Anywhere") in parsed


# 7. 重新刮元数据时继承已有音频路径（曲目名不变才继承）
def test_store_themes_keeps_audio_when_song_unchanged(isolated_db):
    video_themes.store_themes(1, [
        {"kind": "op", "order_no": 1, "song": "The Brave", "artist": "YOASOBI"},
    ], "jikan", "52991")
    isolated_db.execute(
        "UPDATE media_themes SET local_path='/media/show/theme.mp3', "
        "audio_source='televisiontunes', audio_updated_at='2026-01-01T00:00:00' "
        "WHERE title_id=1"
    )
    isolated_db.commit()

    video_themes.store_themes(1, [
        {"kind": "op", "order_no": 1, "song": "The Brave", "artist": "YOASOBI"},
    ], "bangumi", "400602")
    row = isolated_db.execute("SELECT * FROM media_themes WHERE title_id=1").fetchone()
    assert row["local_path"] == "/media/show/theme.mp3"
    assert row["audio_source"] == "televisiontunes"

    # 曲目名变化则新行不再继承旧音频
    video_themes.store_themes(1, [
        {"kind": "op", "order_no": 1, "song": "Another Song", "artist": ""},
    ], "bangumi", "400602")
    row = isolated_db.execute("SELECT * FROM media_themes WHERE title_id=1").fetchone()
    assert row["song"] == "Another Song"
    assert (row["local_path"] or "") == ""
