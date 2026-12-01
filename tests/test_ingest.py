"""下载目录整理器：分类器与合并命名的基础单测（不触碰真实数据库）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import ingest  # noqa: E402


def _touch(path: Path, size: int = 16):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_classify_music_by_audio_only(tmp_path):
    unit = tmp_path / "某专辑"
    for i in range(3):
        _touch(unit / f"{i + 1:02d}.flac")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "music"
    assert result["confidence"] >= 0.9


def test_classify_movie_single_video(tmp_path):
    unit = tmp_path / "飞屋环游记 2009 1080p BluRay"
    _touch(unit / "飞屋环游记.2009.1080p.BluRay.x264.mkv")
    _touch(unit / "poster.jpg")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "movie"
    assert result["year"] == "2009"


def test_classify_tv_by_episode_tokens(tmp_path):
    unit = tmp_path / "某剧"
    for i in range(1, 4):
        _touch(unit / f"某剧 - S01E{i:02d} - 第{i}集.mkv")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "tv"
    assert result["season_count"] >= 1


def test_classify_tv_by_season_dirs(tmp_path):
    unit = tmp_path / "另一部剧"
    _touch(unit / "Season 01" / "剧 - S01E01.mkv")
    _touch(unit / "Season 02" / "剧 - S02E01.mkv")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "tv"


def test_classify_unknown_when_mixed(tmp_path):
    unit = tmp_path / "混装"
    _touch(unit / "a.mkv")
    _touch(unit / "b.mp3")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "unknown"


def test_classify_unknown_multi_video_without_tokens(tmp_path):
    unit = tmp_path / "合集"
    _touch(unit / "电影A.mkv")
    _touch(unit / "电影B.mkv")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "unknown"


def test_unit_files_flags_incomplete(tmp_path):
    unit = tmp_path / "未下完"
    _touch(unit / "abc.mkv.qkdownloading")
    stats = ingest._unit_files(unit)
    assert stats["incomplete"] is True


def test_unique_child_avoids_collision(tmp_path):
    (tmp_path / "Season 01").mkdir()
    target = ingest._unique_child(tmp_path, "Season 01")
    assert target.name == "Season 01 (2)"
    target.mkdir()
    assert ingest._unique_child(tmp_path, "Season 01").name == "Season 01 (3)"


def _isolated_ingest_db(tmp_path, monkeypatch):
    """把 ingest 的读写重定向到临时库，避免测试污染真实媒体库。"""
    import contextlib
    import sqlite3

    import db as dbmod

    path = tmp_path / "ingest-test.db"

    @contextlib.contextmanager
    def fake_connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    with fake_connect() as conn:
        conn.executescript(dbmod.SCHEMA)
    monkeypatch.setattr(ingest, "connect", fake_connect)
    monkeypatch.setattr(ingest, "get_config", lambda: {
        "dirs": [str(tmp_path)],
        "categories": {"movie": "电影", "tv": "节目", "music": "音乐"},
    })
    return fake_connect


def _add_item(conn, tmp_path, folder, kind, choice):
    path = str(folder)
    cur = conn.execute(
        "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
        "choice_json,target_name,mtime,updated_at) VALUES(?,?,?,?,?,?,?,?,0,'')",
        (str(tmp_path), path, folder.name, kind, "confirmed", folder.name,
         __import__("json").dumps(choice, ensure_ascii=False), path),
    )
    return cur.lastrowid


def test_prepare_scrape_movie_registers_media(tmp_path, monkeypatch):
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "电影" / "飞屋环游记 (2009)"
    _touch(folder / "飞屋环游记 (2009).mkv", 64)
    with fake_connect() as conn:
        item_id = _add_item(conn, tmp_path, folder, "movie",
                            {"title": "飞屋环游记", "year": "2009", "external_id": "12"})

    result = ingest.prepare_scrape_entry(item_id)
    assert result["media_type"] == "movie"
    assert result["title"] == "飞屋环游记"
    with fake_connect() as conn:
        title = conn.execute("SELECT * FROM media_titles WHERE id=?", (result["media_id"],)).fetchone()
        files = conn.execute("SELECT * FROM movie_files WHERE title_id=?", (result["media_id"],)).fetchall()
        source = conn.execute("SELECT * FROM sources WHERE id=?", (title["source_id"],)).fetchone()
    assert title["title"] == "飞屋环游记" and title["year"] == "2009"
    assert len(files) == 1 and files[0]["size"] == 64
    assert source["media_type"] == "movie"
    assert "下载整理" in source["name"]


def test_prepare_scrape_tv_registers_episodes(tmp_path, monkeypatch):
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "节目" / "某剧 (2024)"
    _touch(folder / "Season 01" / "某剧 - S01E01.mkv", 32)
    _touch(folder / "Season 01" / "某剧 - S01E02.mkv", 32)
    with fake_connect() as conn:
        item_id = _add_item(conn, tmp_path, folder, "tv",
                            {"title": "某剧", "year": "2024", "external_id": "88"})

    result = ingest.prepare_scrape_entry(item_id)
    with fake_connect() as conn:
        title = conn.execute("SELECT * FROM media_titles WHERE id=?", (result["media_id"],)).fetchone()
        episodes = conn.execute(
            "SELECT season_number,episode_number FROM tv_episodes WHERE title_id=? "
            "ORDER BY episode_number", (result["media_id"],)
        ).fetchall()
        seasons = conn.execute("SELECT * FROM tv_seasons WHERE title_id=?", (result["media_id"],)).fetchall()
    assert result["media_type"] == "tv"
    assert [(r["season_number"], r["episode_number"]) for r in episodes] == [(1, 1), (1, 2)]
    assert len(seasons) == 1
    assert title["episode_count"] == 2 and title["season_count"] == 1


def test_classify_tv_by_plain_number_sequence(tmp_path):
    """「一周的朋友 1…8」没有 SxxExx，也要按节目识别并提炼公共标题。"""
    unit = tmp_path / "一周的朋友"
    for i in range(1, 9):
        _touch(unit / f"一周的朋友 {i}.mkv")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "tv"
    assert result["title_guess"] == "一周的朋友"
    assert "连续编号" in result["reason"]


def test_classify_keeps_movie_with_unrelated_numbers(tmp_path):
    unit = tmp_path / "合集"
    _touch(unit / "电影A 3.mkv")
    _touch(unit / "电影B 99.mkv")
    assert ingest.classify_unit(unit)["kind"] == "unknown"


def test_normalize_plain_number_episode_names(tmp_path):
    folder = tmp_path / "节目" / "一周的朋友"
    for i in range(1, 4):
        _touch(folder / f"一周的朋友 {i}.mkv")
    _touch(folder / "一周的朋友 1.ass")
    ingest._normalize_tv_episode_names(folder, "一周的朋友")
    ingest._organize_tv_seasons(folder)
    season = folder / "Season 01"
    assert (season / "一周的朋友 - S01E01.mkv").exists()
    assert (season / "一周的朋友 - S01E01.ass").exists()
    assert (season / "一周的朋友 - S01E03.mkv").exists()


def test_update_item_manual_title_resets_candidates(tmp_path, monkeypatch):
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "candidate_json,choice_json,mtime,updated_at) "
            "VALUES('','/x','一周的朋友','tv','identified','旧名字','[{}]','{}',0,'')"
        ).lastrowid
    ingest.update_item(item_id, {
        "title_guess": "一周的朋友", "clean_title": "一周的朋友",
        "reset_identification": True,
    })
    with fake_connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
    assert row["manual_title"] == 1
    assert row["status"] == "pending" and row["candidate_json"] == "[]"
    assert row["clean_title"] == "一周的朋友"


def test_prepare_scrape_without_candidate_reports_error(tmp_path, monkeypatch):
    _isolated_ingest_db(tmp_path, monkeypatch)
    monkeypatch.setattr(ingest, "_identify_video",
                        lambda *args, **kwargs: ([], 0.0, ""))
    folder = tmp_path / "电影" / "未识别"
    _touch(folder / "a.mkv")
    fake_connect = ingest.connect
    with fake_connect() as conn:
        item_id = _add_item(conn, tmp_path, folder, "movie", {})
    try:
        ingest.prepare_scrape_entry(item_id)
        assert False, "没有候选时应报错"
    except ValueError as exc:
        assert "候选" in str(exc)


def test_batch_scrape_uses_manual_name(tmp_path, monkeypatch):
    import json

    import video_providers
    import video_scrape
    import video_write

    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "一周的朋友"
    _touch(folder / "一周的朋友 1.mkv")
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "manual_title,candidate_json,choice_json,mtime,updated_at) "
            "VALUES(?,?,?,'tv','pending','一周的朋友',1,'[]','{}',0,'')",
            (str(tmp_path), str(folder), folder.name),
        ).lastrowid

    monkeypatch.setattr(video_providers, "active_provider", lambda settings=None: object())
    seen = {}

    def fake_identify(unit, provider, settings):
        seen["query"] = unit.get("clean_title")
        return ([{"id": "999", "title": "一周的朋友", "year": "2016", "score": 90}], 0.9, "")

    monkeypatch.setattr(ingest, "_identify_video", fake_identify)
    monkeypatch.setattr(ingest, "prepare_scrape_entry",
                        lambda item_id, report=None: {"media_id": 42})
    monkeypatch.setattr(video_scrape, "media_detail_diff",
                        lambda mid, provider, eid: {
                            "incoming": {}, "detail": {}, "provider": "tmdb",
                            "locked_fields": []})
    monkeypatch.setattr(video_write, "apply_scrape",
                        lambda mid, incoming, detail, options: {"fields_written": ["title"]})

    result = ingest.batch_scrape_intake([item_id])
    assert result["scraped"] == 1 and result["failed"] == 0
    assert seen["query"] == "一周的朋友"
    with fake_connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
    assert row["status"] == "confirmed" and row["media_id"] == 42
    assert json.loads(row["choice_json"])["external_id"] == "999"
