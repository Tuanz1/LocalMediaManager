"""已锁定条目在扫描删除 / 命名计划 / 自动刮削 / 去重删除中被跳过。"""
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import db as dbmod  # noqa: E402
import video_auto  # noqa: E402
import video_duplicates as vd  # noqa: E402
import video_naming  # noqa: E402
import video_scanner  # noqa: E402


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

    for mod in (video_naming, video_auto, vd, video_scanner):
        monkeypatch.setattr(mod, "connect", fake_connect)
    yield conn
    conn.close()


def _insert_movie_title(conn, title, year="1986", locked=0, source_id=1, file_count=0):
    cur = conn.execute(
        "INSERT INTO media_titles(source_id, media_key, media_type, title, year, "
        "scraped, locked, file_count, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (source_id, f"key-{title}-{locked}", "movie", title, year, 0, locked, file_count,
         "2026-01-01T00:00:00"),
    )
    return cur.lastrowid


# ---------- 扫描删除：locked 条目不删记录 ----------

def test_scan_delete_skips_locked(tmp_path, isolated_db, monkeypatch):
    monkeypatch.setattr(video_scanner, "get_settings", lambda: {})
    monkeypatch.setattr(video_scanner, "remote_fs_type", lambda path: None)
    src = tmp_path / "src"
    src.mkdir()
    isolated_db.execute(
        "INSERT INTO sources(id, path, name, media_type, created_at) VALUES(1,?,?,?,?)",
        (str(src), "src", "movie", "2026-01-01T00:00:00"),
    )
    locked_id = _insert_movie_title(isolated_db, "锁定片", locked=1, file_count=0)
    unlocked_id = _insert_movie_title(isolated_db, "普通片", locked=0, file_count=0)

    result = video_scanner.scan_video_source(1, str(src))

    remaining = {r["id"] for r in isolated_db.execute(
        "SELECT id FROM media_titles WHERE source_id=1").fetchall()}
    assert locked_id in remaining          # 锁定条目保留
    assert unlocked_id not in remaining    # 未锁定条目被清理
    assert result["skipped"] is False


# ---------- 去重删除：锁定副本优先保留 ----------

def test_dedupe_keeps_locked_copy():
    # 同集两份文件：一份属于锁定条目（路径在 locked_paths），一份画质更好
    locked = "/m/S01E01.mkv"
    better = "/m/S01E01-4K.mkv"
    items = [
        (locked, {"season": 1, "episode": 1, "resolution": "1080p",
                  "_stat": type("S", (), {"st_size": 1024})()}),
        (better, {"season": 1, "episode": 1, "resolution": "2160p",
                  "_stat": type("S", (), {"st_size": 4096})()}),
    ]
    dropped = video_scanner._dedupe_episodes(items, locked_paths={locked})
    assert dropped == {better: locked}  # 被丢弃的是未锁定副本，锁定副本被保留


# ---------- 命名计划：locked 条目不进计划 ----------

def test_naming_plan_skips_locked(tmp_path, isolated_db):
    src = tmp_path / "src"
    src.mkdir()
    isolated_db.execute(
        "INSERT INTO sources(id, path, name, media_type, created_at) VALUES(1,?,?,?,?)",
        (str(src), "src", "movie", "2026-01-01T00:00:00"),
    )
    mid = _insert_movie_title(isolated_db, "锁定片", locked=1, file_count=1)

    plan = video_naming.build_plan(mid)
    assert plan["items"] == []
    assert plan["reason"] == "已锁定"
    assert any("已锁定" in w for w in plan["warnings"])


# ---------- 自动刮削：locked 条目被排除，不触发网络 ----------

def test_auto_scrape_skips_locked(tmp_path, isolated_db, monkeypatch):
    _insert_movie_title(isolated_db, "锁定片", locked=1, file_count=1)
    monkeypatch.setattr(video_auto, "get_settings", lambda: {})

    reached_provider = {"hit": False}

    def boom_provider(settings):
        reached_provider["hit"] = True
        raise AssertionError("不应触达 provider")

    monkeypatch.setattr(video_auto.vp, "active_provider", boom_provider)

    result = video_auto.auto_scrape_video("movie")
    assert result["results"]["total"] == 0
    assert result["message"] == "没有需要处理的影视条目"
    assert reached_provider["hit"] is False


# ---------- 去重删除推荐：locked 条目为 keep_id ----------

def test_duplicates_keep_locked(tmp_path, isolated_db):
    locked_id = _insert_movie_title(isolated_db, "天空之城", locked=1)
    unlocked_id = _insert_movie_title(isolated_db, "天空之城", locked=0)

    groups = vd.detect("movie")
    assert len(groups) == 1
    group = groups[0]
    assert group["keep_id"] == locked_id
    by_id = {i["id"]: i for i in group["items"]}
    assert by_id[locked_id]["locked"] == 1
    assert by_id[locked_id]["recommended"] is True
