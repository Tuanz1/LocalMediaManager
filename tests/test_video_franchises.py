"""系列电影海报墙：聚合、海报兜底、排序分页与 movie/movie_series 归类切换。"""
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import db as dbmod  # noqa: E402
import video_franchises  # noqa: E402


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

    monkeypatch.setattr(video_franchises, "connect", fake_connect)
    yield conn
    conn.close()


def _franchise(conn, name, poster_path="", tmdb_id=""):
    cur = conn.execute(
        "INSERT INTO movie_franchises(name, original_name, tmdb_collection_id, overview, "
        "first_release_year, poster_path, fanart_path, sort_mode, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (name, "", tmdb_id, "系列简介", "", poster_path, "", "release", "2026-01-01T00:00:00"),
    )
    return cur.lastrowid


def _movie(conn, title, year="", poster_path="", franchise_id=None, order=0,
           media_type="movie", collection_name=""):
    key = f"{title}-{year}-{media_type}-{order}"
    cur = conn.execute(
        "INSERT INTO media_titles(source_id, media_key, media_type, title, year, poster_path, "
        "franchise_id, franchise_order, collection_name, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (1, key, media_type, title, year, poster_path, franchise_id, order, collection_name,
         "2026-01-01T00:00:00"),
    )
    return cur.lastrowid


def test_empty_library_returns_empty_payload(isolated_db):
    assert video_franchises.list_franchises() == {"items": [], "total": 0}


def test_franchise_without_members_is_skipped(isolated_db):
    _franchise(isolated_db, "空系列")
    assert video_franchises.list_franchises()["total"] == 0


def test_aggregates_members_and_falls_back_to_member_poster(isolated_db):
    fid = _franchise(isolated_db, "测试系列")
    later = _movie(isolated_db, "第二部", "2011", poster_path="", franchise_id=fid, order=2)
    first = _movie(isolated_db, "第一部", "2001", poster_path="/tmp/p1.jpg",
                   franchise_id=fid, order=1)
    result = video_franchises.list_franchises(poster_ready=lambda m: bool(m.get("poster_path")))
    item = result["items"][0]
    assert result["total"] == 1
    assert item["name"] == "测试系列"
    assert item["movie_count"] == 2
    assert item["years"] == "2001-2011"
    assert item["poster_url"] == f"/api/media/{first}/poster"
    assert item["movie_ids"] == [first, later]
    assert [m["title"] for m in item["movies"]] == ["第一部", "第二部"]
    assert "overview" not in item


def test_franchise_own_poster_file_wins(tmp_path, isolated_db):
    poster = tmp_path / "collection.jpg"
    poster.write_bytes(b"jpeg")
    fid = _franchise(isolated_db, "自有海报系列", poster_path=str(poster))
    _movie(isolated_db, "成员", "2010", poster_path="/tmp/m.jpg", franchise_id=fid, order=1)
    item = video_franchises.list_franchises()["items"][0]
    assert item["poster_url"] == f"/api/media/franchises/{fid}/poster"


def test_poster_skips_unavailable_members(isolated_db):
    fid = _franchise(isolated_db, "兜底系列")
    _movie(isolated_db, "坏海报", "2010", poster_path="/nope/a.jpg", franchise_id=fid, order=1)
    good = _movie(isolated_db, "好海报", "2011", poster_path="/tmp/b.jpg", franchise_id=fid, order=2)
    item = video_franchises.list_franchises(
        poster_ready=lambda m: str(m.get("poster_path") or "").endswith("b.jpg"),
    )["items"][0]
    assert item["poster_url"] == f"/api/media/{good}/poster"
    # 所有成员都不可显示时返回空串，前端显示占位块
    item = video_franchises.list_franchises(poster_ready=lambda m: False)["items"][0]
    assert item["poster_url"] == ""


def test_sort_by_count_and_pagination(isolated_db):
    small = _franchise(isolated_db, "A 小系列")
    _movie(isolated_db, "A1", "2012", franchise_id=small, order=1)
    big = _franchise(isolated_db, "B 大系列")
    for i, year in enumerate(("2001", "2003", "2010"), 1):
        _movie(isolated_db, f"B{i}", year, franchise_id=big, order=i)
    mid = _franchise(isolated_db, "C 中系列")
    _movie(isolated_db, "C1", "2019", franchise_id=mid, order=1)
    _movie(isolated_db, "C2", "2020", franchise_id=mid, order=2)

    desc = video_franchises.list_franchises(sort="count", order="desc")
    assert [i["name"] for i in desc["items"]] == ["B 大系列", "C 中系列", "A 小系列"]
    assert desc["items"][0]["years"] == "2001-2010"

    page = video_franchises.list_franchises(sort="count", order="desc", page=2, size=2)
    assert page["total"] == 3
    assert [i["name"] for i in page["items"]] == ["A 小系列"]

    by_year = video_franchises.list_franchises(sort="year", order="asc")
    assert [i["name"] for i in by_year["items"]] == ["B 大系列", "A 小系列", "C 中系列"]


def test_set_media_kind_switches_and_clears_cache(isolated_db):
    mid = _movie(isolated_db, "系列一部", "2010")
    isolated_db.execute(
        "INSERT INTO media_list_cache(cache_key, fingerprint, result_json, updated_at) "
        "VALUES('k','f','{}','2026-01-01')"
    )
    result = video_franchises.set_media_kind(mid, "movie_series")
    assert result == {"id": mid, "media_type": "movie_series"}
    row = isolated_db.execute(
        "SELECT media_type, updated_at FROM media_titles WHERE id=?", (mid,)
    ).fetchone()
    assert row["media_type"] == "movie_series"
    assert row["updated_at"]
    assert isolated_db.execute("SELECT COUNT(*) FROM media_list_cache").fetchone()[0] == 0

    assert video_franchises.set_media_kind(mid, "movie")["media_type"] == "movie"


def test_set_media_kind_rejects_bad_input(isolated_db):
    tv = _movie(isolated_db, "某节目", "2010", media_type="tv")
    with pytest.raises(ValueError):
        video_franchises.set_media_kind(tv, "movie_series")
    with pytest.raises(ValueError):
        video_franchises.set_media_kind(tv, "tv")
    with pytest.raises(LookupError):
        video_franchises.set_media_kind(99999, "movie")
