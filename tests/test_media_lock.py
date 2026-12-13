"""条目加锁：电影/节目/音乐完整性判定 + refresh_locks 只评估 scraped=1。"""
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import db as dbmod  # noqa: E402
import media_lock  # noqa: E402


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    conn = sqlite3.connect(tmp_path / "test.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(dbmod.SCHEMA)

    @contextmanager
    def fake_connect():
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    monkeypatch.setattr(media_lock, "connect", fake_connect)
    yield conn
    conn.close()


def _file(root: Path, name: str, content=b"x" * 64) -> str:
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return str(p)


def _insert_movie(conn, root, **overrides):
    poster = _file(root, "poster.jpg")
    fanart = _file(root, "fanart.jpg")
    video = _file(root, "video.mkv")
    base = {
        "source_id": 1, "media_key": "movie-1", "media_type": "movie",
        "title": "测试电影", "year": "2020", "overview": "这是一个足够长的剧情简介，用于通过完整性判定。",
        "runtime": 120, "genres": "动作", "scraped": 1, "tmdb_id": "tt123456",
        "poster_path": poster, "fanart_path": fanart, "updated_at": "2026-01-01T00:00:00",
    }
    base.update(overrides)
    cur = conn.execute(
        "INSERT INTO media_titles(" + ",".join(base) + ") VALUES("
        + ",".join("?" * len(base)) + ")",
        list(base.values()),
    )
    mid = cur.lastrowid
    conn.execute(
        "INSERT INTO movie_files(title_id, source_id, path, rel_path, mtime, size, updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (mid, 1, video, "video.mkv", 0, 1024, "2026-01-01T00:00:00"),
    )
    return mid


def _title(conn, mid):
    return dict(conn.execute("SELECT * FROM media_titles WHERE id=?", (mid,)).fetchone())


# ---------- 电影 ----------

def test_movie_full_locks(tmp_path, isolated_db):
    mid = _insert_movie(isolated_db, tmp_path)
    result = media_lock.refresh_lock(mid)
    assert result["locked"] == 1
    assert result["complete"] == 1
    row = _title(isolated_db, mid)
    assert row["locked"] == 1
    assert row["complete"] == 1


def test_movie_missing_fanart_unlocks(tmp_path, isolated_db):
    mid = _insert_movie(isolated_db, tmp_path, fanart_path="")
    result = media_lock.refresh_lock(mid)
    assert result["locked"] == 0
    assert "fanart" in result["reason"]
    row = _title(isolated_db, mid)
    assert row["locked"] == 0
    assert "fanart" in row["lock_reason"]


def test_movie_multiversion_unlocks(tmp_path, isolated_db):
    mid = _insert_movie(isolated_db, tmp_path)
    isolated_db.execute(
        "INSERT INTO movie_files(title_id, source_id, path, rel_path, mtime, size, updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (mid, 1, _file(tmp_path, "video2.mkv"), "video2.mkv", 0, 2048, "2026-01-01T00:00:00"),
    )
    result = media_lock.refresh_lock(mid)
    assert result["locked"] == 0
    assert "多版本" in result["reason"]


# ---------- 节目 ----------

def _insert_tv(conn, root, status="Ended", seasons=1, episode_count=1,
               has_nfo=True, thumbs=True, missing_episode=False):
    poster = _file(root, "show-poster.jpg")
    fanart = _file(root, "show-fanart.jpg")
    base = {
        "source_id": 1, "media_key": "tv-1", "media_type": "tv",
        "title": "测试剧集", "year": "2021", "scraped": 1, "tmdb_id": "tt999",
        "status": status, "poster_path": poster, "fanart_path": fanart,
        "updated_at": "2026-01-01T00:00:00",
    }
    cur = conn.execute(
        "INSERT INTO media_titles(" + ",".join(base) + ") VALUES("
        + ",".join("?" * len(base)) + ")",
        list(base.values()),
    )
    mid = cur.lastrowid
    for sn in range(1, seasons + 1):
        sposter = _file(root, f"season-{sn}.jpg")
        cur = conn.execute(
            "INSERT INTO tv_seasons(title_id, season_number, poster_path, episode_count, updated_at) "
            "VALUES(?,?,?,?,?)",
            (mid, sn, sposter, episode_count, "2026-01-01T00:00:00"),
        )
        sid = cur.lastrowid
        n = episode_count - 1 if missing_episode else episode_count
        for ep in range(1, n + 1):
            epath = _file(root, f"S{sn:02d}E{ep:02d}.mkv")
            if thumbs:
                _file(root, f"S{sn:02d}E{ep:02d}-thumb.jpg")
            conn.execute(
                "INSERT INTO tv_episodes(title_id, season_id, source_id, season_number, "
                "episode_number, path, rel_path, mtime, size, has_nfo, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (mid, sid, 1, sn, ep, epath, f"S{sn:02d}E{ep:02d}.mkv", 0, 1024,
                 1 if has_nfo else 0, "2026-01-01T00:00:00"),
            )
    return mid


def test_tv_returning_series_never_locks(tmp_path, isolated_db):
    mid = _insert_tv(isolated_db, tmp_path, status="Returning Series")
    result = media_lock.refresh_lock(mid)
    assert result["locked"] == 0
    assert result["reason"] == "未完结"


def test_tv_ended_with_missing_episode_unlocks(tmp_path, isolated_db):
    mid = _insert_tv(isolated_db, tmp_path, status="Ended", episode_count=2,
                     missing_episode=True)
    result = media_lock.refresh_lock(mid)
    assert result["locked"] == 0
    assert "缺 1 集" in result["reason"]


def test_tv_ended_full_locks(tmp_path, isolated_db):
    mid = _insert_tv(isolated_db, tmp_path, status="Ended")
    result = media_lock.refresh_lock(mid)
    assert result["locked"] == 1
    assert result["complete"] == 1


# ---------- 音乐专辑 ----------

def _insert_tracks(conn, root, tracks):
    ids = []
    for i, t in enumerate(tracks, start=1):
        path = _file(root, f"t{i}.flac")
        cur = conn.execute(
            "INSERT INTO tracks(source_id, path, rel_path, mtime, size, title, artist, "
            "album, album_artist, track, has_cover, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (1, path, f"t{i}.flac", 0, 1024, t["title"], t["artist"], t["album"],
             t["artist"], t["track"], 1, "2026-01-01T00:00:00"),
        )
        ids.append(cur.lastrowid)
    return ids


def test_album_continuous_locks_whole(tmp_path, isolated_db):
    _insert_tracks(isolated_db, tmp_path, [
        {"title": "a", "artist": "X", "album": "Album", "track": "1"},
        {"title": "b", "artist": "X", "album": "Album", "track": "2"},
        {"title": "c", "artist": "X", "album": "Album", "track": "3"},
    ])
    result = media_lock.refresh_music_locks()
    assert result["locked"] == 3
    row = isolated_db.execute("SELECT COUNT(*) FROM tracks WHERE locked=1").fetchone()[0]
    assert row == 3


def test_album_gap_only_locks_singles(tmp_path, isolated_db):
    _insert_tracks(isolated_db, tmp_path, [
        {"title": "a", "artist": "X", "album": "Album", "track": "1"},
        {"title": "b", "artist": "X", "album": "Album", "track": "3"},
    ])
    result = media_lock.refresh_music_locks()
    # 轨号跳号 → 不整张锁，但每条单曲仍算完整
    assert result["locked"] == 2
    album_locked = isolated_db.execute(
        "SELECT locked FROM tracks WHERE album='Album'").fetchall()
    assert all(r["locked"] == 1 for r in album_locked)


# ---------- refresh_locks 只评估 scraped=1 ----------

def test_refresh_locks_only_scraped(tmp_path, isolated_db):
    # scraped=0 的电影即使字段齐全也不评估（不会被写 locked）
    mid = _insert_movie(isolated_db, tmp_path, scraped=0)
    result = media_lock.refresh_locks()
    assert result["evaluated"] == 0
    row = _title(isolated_db, mid)
    assert row["locked"] == 0


def test_manual_unlock_and_relock(tmp_path, isolated_db):
    mid = _insert_movie(isolated_db, tmp_path)
    assert media_lock.refresh_lock(mid)["locked"] == 1
    media_lock.set_lock(mid, locked=False)
    row = _title(isolated_db, mid)
    assert row["locked"] == 0
    assert row["lock_reason"] == "手动解锁"
    # 重新加锁需要满足条件
    assert media_lock.set_lock(mid, locked=True)["locked"] == 1
