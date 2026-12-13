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


def _isolated_ingest_db(tmp_path, monkeypatch, dirs=None, roots=None):
    """把 ingest / media_roots 的读写重定向到临时库，避免测试污染真实媒体库。"""
    import contextlib
    import sqlite3

    import db as dbmod
    import media_roots

    path = tmp_path / "ingest-test.db"
    root_list = [Path(r) for r in (roots if roots is not None else [tmp_path])]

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
        for root in root_list:
            conn.execute(
                "INSERT INTO media_roots(path,name,created_at,download_dir,auto_categories) "
                "VALUES(?,?,?,?,1)",
                (str(root.resolve()), root.name, "2024-01-01T00:00:00",
                 str(root.resolve() / "待整理")),
            )
    monkeypatch.setattr(ingest, "connect", fake_connect)
    # 迁移目标由 media_roots 按根目录决定，同样必须指向临时库
    monkeypatch.setattr(media_roots, "connect", fake_connect)
    monkeypatch.setattr(ingest, "get_settings", lambda: {})
    monkeypatch.setattr(ingest, "get_config", lambda: {
        "dirs": [str(d) for d in (dirs if dirs is not None else [tmp_path])],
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


def test_prepare_scrape_without_candidate_allows_manual_match(tmp_path, monkeypatch):
    _isolated_ingest_db(tmp_path, monkeypatch)
    monkeypatch.setattr(ingest, "_identify_video",
                        lambda *args, **kwargs: ([], 0.0, ""))
    folder = tmp_path / "电影" / "未识别"
    _touch(folder / "a.mkv")
    fake_connect = ingest.connect
    with fake_connect() as conn:
        item_id = _add_item(conn, tmp_path, folder, "movie", {})
    # 没有候选也要能打开刮削窗口由用户人工比对，并且不能提前迁移源文件。
    result = ingest.prepare_scrape_entry(item_id)
    assert result["media_id"] > 0
    with fake_connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
    assert row["status"] == "confirmed" and not row["error"]
    assert (folder / "a.mkv").exists()  # 源文件仍在原目录，未被提前迁移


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


def test_split_movie_unit_creates_one_entry_per_video(tmp_path, monkeypatch):
    """钢铁侠 1/2/3 被人工指定为电影时，应生成 3 个可分别刮削的电影条目。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "钢铁侠 Iron Man 1 3 (2008)"
    for i in (1, 2, 3):
        _touch(folder / f"钢铁侠 {i}.mkv", 32)
        _touch(folder / f"钢铁侠 {i}.ass", 8)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "mtime,updated_at) VALUES(?,?,?,'tv','pending','钢铁侠',0,'')",
            (str(tmp_path), str(folder), folder.name),
        ).lastrowid
    result = ingest.update_item(item_id, {"kind": "movie", "status": "pending"})

    assert len(result["split"]["created"]) == 3
    with fake_connect() as conn:
        parent = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
        children = conn.execute(
            "SELECT * FROM intake_items WHERE parent_id=? ORDER BY id", (item_id,)).fetchall()
    assert parent["status"] == "skipped"
    assert [c["clean_title"] for c in children] == ["钢铁侠 1", "钢铁侠 2", "钢铁侠 3"]
    assert all(c["kind"] == "movie" and c["video_count"] == 1 for c in children)
    assert "拆分为 3 个电影条目" in parent["reason"]


def test_split_movie_collection_uses_folder_name_for_numeric_files(tmp_path, monkeypatch):
    """每部片子各占一个子文件夹、文件叫 00.mp4 时，片名取文件夹名而不是「00」。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "空之境界 1-10 影版"
    for sub, file in (("1 俯瞰风景", "00.mp4"), ("3 痛觉残留", "00.mp4"), ("10 未来福音", "10.mkv")):
        _touch(folder / sub / file, 32)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "mtime,updated_at) VALUES(?,?,?,'tv','pending','空之境界',0,'')",
            (str(tmp_path), str(folder), folder.name),
        ).lastrowid
    result = ingest.update_item(item_id, {"kind": "movie", "status": "pending"})

    assert len(result["split"]["created"]) == 3
    with fake_connect() as conn:
        children = conn.execute(
            "SELECT * FROM intake_items WHERE parent_id=? ORDER BY id", (item_id,)).fetchall()
    assert [c["clean_title"] for c in children] == ["俯瞰风景", "痛觉残留", "未来福音"]
    # 列表里同时保留子目录，避免三个「00.mp4」看起来一模一样
    assert [c["name"] for c in children] == [
        "1 俯瞰风景/00.mp4", "3 痛觉残留/00.mp4", "10 未来福音/10.mkv"]


def test_split_movie_collection_keeps_one_entry_per_folder(tmp_path, monkeypatch):
    """同一子文件夹里的多个文件（分卷）算一部片，不要拆成两条同名影片。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "空之境界 1-10 影版"
    _touch(folder / "1 俯瞰风景" / "00.mp4", 32)
    _touch(folder / "7 杀人考察 后" / "01.mp4", 32)
    _touch(folder / "7 杀人考察 后" / "02.mp4", 32)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "mtime,updated_at) VALUES(?,?,?,'tv','pending','空之境界',0,'')",
            (str(tmp_path), str(folder), folder.name),
        ).lastrowid
    result = ingest.update_item(item_id, {"kind": "movie", "status": "pending"})

    assert len(result["split"]["created"]) == 2
    with fake_connect() as conn:
        children = conn.execute(
            "SELECT * FROM intake_items WHERE parent_id=? ORDER BY id", (item_id,)).fetchall()
    assert [c["clean_title"] for c in children] == ["俯瞰风景", "杀人考察 后"]
    assert [c["video_count"] for c in children] == [1, 2]
    assert children[1]["is_dir"] == 1


def test_split_single_video_movie_is_noop(tmp_path, monkeypatch):
    """单部电影不应被拆分。"""
    _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "飞屋环游记 (2009)"
    _touch(folder / "飞屋环游记 (2009).mkv")
    with ingest.connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,"
            "mtime,updated_at) VALUES(?,?,?,'movie','pending',0,'')",
            (str(tmp_path), str(folder), folder.name),
        ).lastrowid
    result = ingest.update_item(item_id, {"kind": "movie"})
    assert result["split"]["created"] == []


def test_batch_scrape_expands_movie_collection(tmp_path, monkeypatch):
    """批量识别时勾选的是多视频合集，也要展开成多部影片分别刮削。"""
    import json

    import video_providers
    import video_scrape
    import video_write

    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "钢铁侠"
    for i in (1, 2, 3):
        _touch(folder / f"钢铁侠 {i}.mkv", 32)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "mtime,updated_at) VALUES(?,?,?,'movie','pending','钢铁侠',0,'')",
            (str(tmp_path), str(folder), folder.name),
        ).lastrowid

    monkeypatch.setattr(video_providers, "active_provider", lambda settings=None: object())
    monkeypatch.setattr(ingest, "_identify_video",
                        lambda unit, provider, settings: ([{"id": "1", "title": "钢铁侠", "year": "2008", "score": 90}], 0.9, ""))
    monkeypatch.setattr(ingest, "_register_intake_media", lambda *a, **k: 99)
    monkeypatch.setattr(video_scrape, "media_detail_diff",
                        lambda mid, provider, eid: {"incoming": {}, "detail": {}, "provider": "tmdb", "locked_fields": []})
    monkeypatch.setattr(video_write, "apply_scrape",
                        lambda mid, incoming, detail, options: {"fields_written": []})

    result = ingest.batch_scrape_intake([item_id])
    assert result["scraped"] == 3 and result["failed"] == 0
    with fake_connect() as conn:
        children = conn.execute("SELECT status FROM intake_items WHERE parent_id=?", (item_id,)).fetchall()
    assert [c["status"] for c in children] == ["confirmed"] * 3


def test_classify_mp4_as_video_not_audio(tmp_path):
    """.mp4 同时存在于音频/视频扩展名表，下载目录里必须按视频归类。"""
    unit = tmp_path / "狼与香辛料 系列"
    for i in range(1, 4):
        _touch(unit / f"狼与香辛料 - S01E{i:02d}.mp4", 32)
    stats = ingest._unit_files(unit)
    assert stats["video"] == 3 and stats["audio"] == 0
    assert ingest.classify_unit(unit)["kind"] == "tv"

    movie = tmp_path / "复仇者联盟 (2012)"
    _touch(movie / "复仇者联盟 (2012).mp4", 32)
    assert ingest.classify_unit(movie)["kind"] == "movie"


def test_scraped_item_is_excluded_from_migration_and_rescan(tmp_path, monkeypatch):
    """刮削成功后的条目留在「已完成」，不会被再次迁移或重扫回待办。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "飞屋环游记 (2009)"
    _touch(folder / "飞屋环游记 (2009).mkv", 64)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "mtime,updated_at) VALUES(?,?,?,'movie','confirmed','飞屋环游记',0,'')",
            (str(tmp_path), str(folder), folder.name),
        ).lastrowid

    ingest.update_item(item_id, {"status": "scraped"})
    with fake_connect() as conn:
        assert row_status(conn, item_id) == "scraped"
    assert ingest.apply_intake([item_id])["moved"] == 0
    assert ingest.batch_scrape_intake([item_id])["done"] == 0

    with fake_connect() as conn:
        conn.execute("UPDATE intake_items SET mtime=? WHERE id=?",
                     (folder.stat().st_mtime, item_id))
    ingest.scan_intake()
    with fake_connect() as conn:
        assert row_status(conn, item_id) == "scraped"


def row_status(conn, item_id):
    return conn.execute("SELECT status FROM intake_items WHERE id=?", (item_id,)).fetchone()["status"]


def test_scan_repairs_legacy_mp4_audio_stats(tmp_path, monkeypatch):
    """旧库里 mp4 被计成音频的已迁移条目，扫描时按目标目录修正统计。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    target = tmp_path / "节目" / "狼与香辛料 系列"
    for i in range(1, 4):
        _touch(target / f"S01E{i:02d}.mp4", 32)
    # 源路径仍存在（放在分类子目录里，不参与顶层扫描），记录才会保留下来修统计。
    source = tmp_path / "节目" / "旧下载源" / "狼与香辛料 系列"
    source.mkdir(parents=True)
    with fake_connect() as conn:
        conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,video_count,"
            "audio_count,file_count,target_name,reason,mtime,updated_at) "
            "VALUES(?,?,?,'tv','moved',0,3,3,?,'目录内只有音频文件（3 个）',0,'')",
            (str(tmp_path), str(source), "狼与香辛料 系列",
             str(target)),
        )
    ingest.scan_intake()
    with fake_connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE target_name=?", (str(target),)).fetchone()
    assert row["video_count"] == 3 and row["audio_count"] == 0
    assert row["status"] == "moved" and "mp4" in row["reason"]


def test_update_item_backfills_manual_match(tmp_path, monkeypatch):
    """人工比对后的候选与最终选择要写回条目，覆盖最初自动预刮削的结果。"""
    import json

    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    folder = tmp_path / "长得像某片的资源"
    _touch(folder / "a.mkv")
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,candidate_json,"
            "mtime,updated_at) VALUES(?,?,?,'movie','identified',?,0,'')",
            (str(tmp_path), str(folder), folder.name,
             json.dumps([{"id": "1", "title": "自动猜错"}], ensure_ascii=False)),
        ).lastrowid
    ingest.update_item(item_id, {
        "candidates": [{"external_id": "999", "title": "人工找到的片", "year": "2010",
                        "score": 88, "poster_url": "http://poster/999.jpg"}],
        "choice": {"title": "人工找到的片", "year": "2010", "external_id": "999", "score": 88},
        "confidence": 0.88, "status": "confirmed",
    })
    with fake_connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
    assert json.loads(row["candidate_json"])[0]["id"] == "999"
    assert json.loads(row["candidate_json"])[0]["poster"] == "http://poster/999.jpg"
    assert json.loads(row["choice_json"])["external_id"] == "999"
    assert row["confidence"] == 0.88 and row["status"] == "confirmed"


def test_migration_relinks_media_to_library_source(tmp_path, monkeypatch):
    """单条刮削登记在待整理里，批量迁移后媒体必须重挂到同盘的类目源。"""
    import json

    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch, dirs=[tmp_path / "待整理"])
    staging = tmp_path / "待整理"
    folder = staging / "钢铁侠 1"
    video = folder / "钢铁侠 1.mkv"
    _touch(video, 64)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "choice_json,mtime,updated_at) VALUES(?,?,?,'movie','confirmed','钢铁侠 1',?,0,'')",
            (str(staging), str(folder), folder.name,
             json.dumps({"title": "钢铁侠", "year": "2008", "external_id": "1726"},
                        ensure_ascii=False)),
        ).lastrowid
    prepared = ingest.prepare_scrape_entry(item_id)
    media_id = prepared["media_id"]
    with fake_connect() as conn:
        before = conn.execute(
            "SELECT path,source_id FROM movie_files WHERE title_id=?", (media_id,)).fetchone()
    assert before["path"] == str(video)

    result = ingest.apply_intake([item_id])
    assert result["failed"] == 0, result["errors"]
    with fake_connect() as conn:
        after = conn.execute(
            "SELECT path,rel_path,source_id FROM movie_files WHERE title_id=?",
            (media_id,)).fetchone()
        key = conn.execute(
            "SELECT media_key,source_id FROM media_titles WHERE id=?", (media_id,)).fetchone()
        source = conn.execute("SELECT * FROM sources WHERE id=?", (key["source_id"],)).fetchone()
    assert Path(after["path"]).exists()
    assert after["path"] != before["path"]
    assert Path(after["path"]).parent == tmp_path / "电影" / "钢铁侠 (2008)"
    assert after["rel_path"] in key["media_key"]
    # 迁移后条目挂在媒体库类目源上，而不是下载区那份源
    assert after["source_id"] == key["source_id"] == source["id"]
    assert (source["role"], source["category"]) == ("library", "movie")
    assert Path(source["path"]) == tmp_path / "电影"


def test_apply_intake_moves_staging_into_library_category(tmp_path, monkeypatch):
    """待整理里的资源确认后进入同盘类目目录，不在待整理里残留。"""
    import json

    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch, dirs=[tmp_path / "待整理"])
    staging = tmp_path / "待整理"
    folder = staging / "飞屋环游记 2009 1080p"
    _touch(folder / "飞屋环游记.2009.1080p.mkv", 64)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "choice_json,mtime,updated_at) VALUES(?,?,?,'movie','confirmed','飞屋环游记',?,0,'')",
            (str(staging), str(folder), folder.name,
             json.dumps({"title": "飞屋环游记", "year": "2009"}, ensure_ascii=False)),
        ).lastrowid

    result = ingest.apply_intake([item_id])

    assert result["moved"] == 1 and result["failed"] == 0, result["errors"]
    target = tmp_path / "电影" / "飞屋环游记 (2009)"
    assert (target / "飞屋环游记 (2009).mkv").exists()
    assert not folder.exists()
    with fake_connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
    assert row["status"] == "moved"
    assert Path(row["target_name"]) == target


def test_apply_intake_refuses_dir_outside_media_root(tmp_path, monkeypatch):
    """下载目录不在任何媒体根目录下时明确报错，绝不搬到别的根目录。"""
    media_root = tmp_path / "Media"
    media_root.mkdir()
    outside = tmp_path / "外部下载"
    outside.mkdir()
    fake_connect = _isolated_ingest_db(
        tmp_path, monkeypatch, dirs=[outside], roots=[media_root])
    folder = outside / "某电影 (2020)"
    _touch(folder / "某电影.mkv", 32)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "mtime,updated_at) VALUES(?,?,?,'movie','confirmed','某电影',0,'')",
            (str(outside), str(folder), folder.name),
        ).lastrowid

    result = ingest.apply_intake([item_id])

    assert result["moved"] == 0 and result["failed"] == 1
    assert "待整理目录未登记到媒体根目录" in result["errors"][0]
    # 源文件原地不动，也没有在媒体根目录里凭空建出目录
    assert (folder / "某电影.mkv").exists()
    assert not (media_root / "电影").exists()


def test_apply_intake_music_moves_into_library_music_dir(tmp_path, monkeypatch):
    """音乐同样归入同盘的「音乐」类目目录，并复用该类目的 library 源。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch, dirs=[tmp_path / "待整理"])
    staging = tmp_path / "待整理"
    album = staging / "某歌手 - 某专辑"
    for i in (1, 2):
        _touch(album / f"{i:02d} 歌名.flac", 16)
    seen = {}

    def fake_scrape(target, category_root, report=None, cancelled=None, source_id=None):
        seen.update({"target": str(target), "root": str(category_root),
                     "source_id": source_id})
        return "自动刮削已跳过"

    monkeypatch.setattr(ingest, "_scrape_intake_music", fake_scrape)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,clean_title,"
            "choice_json,mtime,updated_at) VALUES(?,?,?,'music','confirmed','某专辑','{}',0,'')",
            (str(staging), str(album), album.name),
        ).lastrowid

    result = ingest.apply_intake([item_id])

    assert result["moved"] == 1 and result["failed"] == 0, result["errors"]
    target = tmp_path / "音乐" / "某歌手" / "某专辑"
    assert (target / "01 歌名.flac").exists()
    assert not album.exists()
    assert Path(seen["root"]) == tmp_path / "音乐"
    assert Path(seen["target"]) == target
    with fake_connect() as conn:
        source = conn.execute("SELECT * FROM sources WHERE id=?", (seen["source_id"],)).fetchone()
    assert (source["role"], source["category"]) == ("library", "music")
    assert Path(source["path"]) == tmp_path / "音乐"


def test_scan_drops_empty_shell_directory_record(tmp_path, monkeypatch):
    """空目录（多部影片归集后剩下的空壳）不留历史记录，也不再生成 skipped。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    shell = tmp_path / "钢铁侠 三部曲"
    shell.mkdir()
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,mtime,updated_at) "
            "VALUES(?,?,?,'unknown','pending',?, '')",
            (str(tmp_path), str(shell), shell.name, shell.stat().st_mtime),
        ).lastrowid
    ingest.scan_intake()
    with fake_connect() as conn:
        rows = conn.execute("SELECT * FROM intake_items").fetchall()
    assert rows == []
    assert item_id  # 旧记录确实存在过，只是扫描后被清掉


def test_scan_removes_records_for_missing_sources(tmp_path, monkeypatch):
    """源路径已消失的 moved / skipped 历史记录，扫描后必须全部清掉。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    gone_dir = tmp_path / "已迁移走的本片"
    gone_file = tmp_path / "已跳过.mkv"
    with fake_connect() as conn:
        conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,target_name,mtime,updated_at) "
            "VALUES(?,?,?,'movie','moved',?,0,'')",
            (str(tmp_path), str(gone_dir), gone_dir.name, str(tmp_path / "电影" / gone_dir.name)),
        )
        conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,mtime,updated_at) "
            "VALUES(?,?,?,'unknown','skipped',0,'')",
            (str(tmp_path), str(gone_file), gone_file.name),
        )
    ingest.scan_intake()
    with fake_connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM intake_items").fetchone()[0] == 0


def test_scan_keeps_records_for_existing_sources(tmp_path, monkeypatch):
    """源文件仍在的记录照常保留（这里用未变化的 moved 记录验证不会被误删）。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    unit = tmp_path / "钢铁侠 (2008)"
    _touch(unit / "钢铁侠 (2008).mkv", 32)
    with fake_connect() as conn:
        item_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,mtime,updated_at) "
            "VALUES(?,?,?,'movie','moved',?, '')",
            (str(tmp_path), str(unit), unit.name, unit.stat().st_mtime),
        ).lastrowid
    ingest.scan_intake()
    with fake_connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
    assert row is not None and row["status"] == "moved"


def test_scan_removes_children_with_missing_parent_source(tmp_path, monkeypatch):
    """父记录源路径消失时，parent_id 指向它的子记录一并清理。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    parent_dir = tmp_path / "钢铁侠 1-3 合集"
    with fake_connect() as conn:
        parent_id = conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,mtime,updated_at) "
            "VALUES(?,?,?,'movie','skipped',0,'')",
            (str(tmp_path), str(parent_dir), parent_dir.name),
        ).lastrowid
        for i in (1, 2):
            conn.execute(
                "INSERT INTO intake_items(download_dir,path,name,kind,status,parent_id,mtime,updated_at) "
                "VALUES(?,?,?,'movie','moved',?,0,'')",
                (str(tmp_path), str(parent_dir / f"钢铁侠 {i}.mkv"), f"钢铁侠 {i}.mkv", parent_id),
            )
    ingest.scan_intake()
    with fake_connect() as conn:
        rows = conn.execute("SELECT * FROM intake_items").fetchall()
    assert rows == []


def test_scan_ignores_hidden_directories(tmp_path, monkeypatch):
    """隐藏目录（.subtitle-backups）不参与扫描，历史记录也不保留。"""
    fake_connect = _isolated_ingest_db(tmp_path, monkeypatch)
    hidden = tmp_path / ".subtitle-backups"
    _touch(hidden / "某片.sup", 16)
    with fake_connect() as conn:
        conn.execute(
            "INSERT INTO intake_items(download_dir,path,name,kind,status,mtime,updated_at) "
            "VALUES(?,?,?,'unknown','pending',0,'')",
            (str(tmp_path), str(hidden), hidden.name),
        )
    ingest.scan_intake()
    with fake_connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM intake_items").fetchone()[0] == 0
