"""下载整理自动分类：4 类目录 + 混装 + user_kind 不被覆盖。"""
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import db as dbmod  # noqa: E402
import ingest  # noqa: E402
import intake_classify  # noqa: E402


def _touch(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 64)
    return path


def test_music_album_classified(tmp_path):
    album = tmp_path / "专辑"
    _touch(album / "01 - 歌.flac")
    _touch(album / "02 - 歌.flac")
    result = ingest.classify_unit(album)
    assert result["media_kind"] == "music"
    assert result["kind"] == "music"


def test_movie_series_classified(tmp_path):
    unit = tmp_path / "系列"
    _touch(unit / "指环王 (2001).mkv")
    _touch(unit / "指环王 (2002).mkv")
    _touch(unit / "指环王 (2003).mkv")
    result = ingest.classify_unit(unit)
    assert result["media_kind"] == "movie_series"


def test_tv_episodes_classified(tmp_path):
    show = tmp_path / "动漫"
    for i in range(1, 25):
        _touch(show / f"动漫 {i:02d}.mkv")
    result = ingest.classify_unit(show)
    assert result["media_kind"] == "tv"


def test_mixed_classified(tmp_path):
    unit = tmp_path / "混合"
    for i in range(1, 3):
        _touch(unit / "Season 1" / f"ep{i:02d}.mkv")
    _touch(unit / "剧场版 名侦探柯南 (2020).mkv")
    result = ingest.classify_unit(unit)
    assert result["media_kind"] == "mixed"
    kinds = {c["media_kind"] for c in result["children"]}
    assert "tv" in kinds and "movie" in kinds


# ---------- 混装：按占比分流 ----------

def test_audio_dominant_is_music():
    unit = {"name": "mix", "video": 1, "audio": 4, "season_dirs": [],
            "videos": ["/a.mkv"], "episodes": 0, "numeric": None,
            "parsed": [("/a.mkv", {"title": "x", "year": "", "season": 0, "episode": 0})],
            "sizes": {}, "durations": {}}
    assert intake_classify.classify(unit)["media_kind"] == "music"


def test_video_dominant_goes_video_rules():
    unit = {"name": "mix", "video": 8, "audio": 2, "season_dirs": [],
            "videos": ["/a.mkv"], "episodes": 0, "numeric": None,
            "parsed": [("/a.mkv", {"title": "x", "year": "", "season": 0, "episode": 0})],
            "sizes": {}, "durations": {}}
    # 8 个视频（7-11 无集号）→ unknown，交给人工，而非 music
    assert intake_classify.classify(unit)["media_kind"] == "unknown"


def test_balanced_mix_is_mixed():
    unit = {"name": "mix", "video": 5, "audio": 5, "season_dirs": [],
            "videos": ["/a.mkv"], "episodes": 0, "numeric": None,
            "parsed": [("/a.mkv", {"title": "x", "year": "", "season": 0, "episode": 0})],
            "sizes": {}, "durations": {}}
    assert intake_classify.classify(unit)["media_kind"] == "mixed"


# ---------- user_kind 不被自动分类覆盖 ----------

@pytest.fixture
def fake_conn(tmp_path, monkeypatch):
    conn = sqlite3.connect(tmp_path / "test.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(dbmod.SCHEMA)

    @contextmanager
    def _connect():
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    monkeypatch.setattr(ingest, "connect", _connect)
    yield conn
    conn.close()


def _insert_item(conn, path, media_kind="unknown", user_kind=""):
    cur = conn.execute(
        "INSERT INTO intake_items(download_dir, path, name, kind, status, media_kind, "
        "user_kind, mtime, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (str(Path(path).parent), str(path), Path(path).name, "unknown",
         "pending", media_kind, user_kind, 0, "2026-01-01T00:00:00"),
    )
    return cur.lastrowid


def test_user_kind_not_overwritten(tmp_path, fake_conn):
    album = tmp_path / "专辑"
    _touch(album / "01.flac")
    item_id = _insert_item(fake_conn, album, media_kind="music")

    # 人工标记为 movie，之后 reclassify 不得覆盖
    ingest.set_item_kind(item_id, "movie")
    row = dict(fake_conn.execute(
        "SELECT media_kind, user_kind FROM intake_items WHERE id=?", (item_id,)).fetchone())
    assert row["media_kind"] == "movie"
    assert row["user_kind"] == "movie"

    changed = ingest.reclassify(ids=[item_id])
    assert changed["count"] == 0  # user_kind 非空，被跳过
    row = dict(fake_conn.execute(
        "SELECT media_kind FROM intake_items WHERE id=?", (item_id,)).fetchone())
    assert row["media_kind"] == "movie"


def test_reclassify_updates_auto_items(tmp_path, fake_conn):
    show = tmp_path / "动漫"
    for i in range(1, 4):
        _touch(show / f"动漫 {i:02d}.mkv")
    item_id = _insert_item(fake_conn, show, media_kind="unknown")

    result = ingest.reclassify(ids=[item_id])
    assert result["count"] == 1
    assert result["changed"][0]["to"] == "tv"
    row = dict(fake_conn.execute(
        "SELECT media_kind FROM intake_items WHERE id=?", (item_id,)).fetchone())
    assert row["media_kind"] == "tv"
