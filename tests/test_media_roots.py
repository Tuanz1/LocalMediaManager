"""媒体库根目录：建目录、待整理暂存区、幂等、修复、解除登记、同盘类目定位。"""
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import db as dbmod  # noqa: E402
import ingest  # noqa: E402
import media_roots  # noqa: E402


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

    monkeypatch.setattr(media_roots, "connect", fake_connect)
    yield conn
    conn.close()


@pytest.fixture
def intake_dirs(monkeypatch):
    """把下载整理扫描目录换成内存状态，避免写入真实 settings。"""
    state = {"dirs": []}

    monkeypatch.setattr(
        ingest, "get_config",
        lambda: {"dirs": list(state["dirs"]), "categories": {}},
    )

    def fake_save(dirs=None, categories=None):
        if dirs is not None:
            state["dirs"] = [str(d) for d in dirs]
        return {"dirs": list(state["dirs"]), "categories": {}}

    monkeypatch.setattr(ingest, "save_config", fake_save)
    return state


def test_create_root_creates_dirs_and_sources(tmp_path, isolated_db, intake_dirs):
    root = tmp_path / "Media"
    root.mkdir()
    result = media_roots.create_root(str(root), "Media")

    assert result["existing"] is False
    assert result["root"]["id"] == 1
    # 待整理 + 5 类目 + 下载/节目|电影|音乐 = 9 条 source
    assert len(result["sources"]) == 9
    by_category = {(s["role"], s["category"]) for s in result["sources"]}
    assert ("download", "staging") in by_category
    assert ("library", "movie") in by_category
    assert ("library", "tv") in by_category
    assert ("library", "anime") in by_category
    assert ("library", "anime_movie") in by_category
    assert ("library", "music") in by_category
    assert ("download", "tv") in by_category
    assert ("download", "movie") in by_category
    assert ("download", "music") in by_category
    staging = [s for s in result["sources"] if s["category"] == "staging"][0]
    assert staging["name"] == "下载整理 · 待整理"
    assert staging["path"] == str(root.resolve() / "待整理")
    # 磁盘目录确实创建
    assert (root / "待整理").is_dir()
    assert (root / "电影").is_dir()
    assert (root / "下载" / "节目").is_dir()
    # download_dir 指向待整理，并自动纳入下载整理扫描清单
    assert result["root"]["download_dir"] == str(root.resolve() / "待整理")
    assert intake_dirs["dirs"] == [str(root.resolve() / "待整理")]


def test_create_root_without_legacy_download_keeps_staging(tmp_path, isolated_db, intake_dirs):
    root = tmp_path / "Media"
    root.mkdir()
    result = media_roots.create_root(str(root), create_download=False)

    assert (root / "待整理").is_dir()
    assert not (root / "下载").exists()
    categories = {(s["role"], s["category"]) for s in result["sources"]}
    assert ("download", "staging") in categories
    assert ("download", "tv") not in categories
    assert len(result["sources"]) == 6


def test_create_root_is_idempotent(tmp_path, isolated_db, intake_dirs):
    """重复添加已登记的老根目录：不重复建源，但补齐待整理与扫描清单。"""
    root = tmp_path / "Media"
    root.mkdir()
    with isolated_db as conn:
        root_id = conn.execute(
            "INSERT INTO media_roots(path,name,created_at,download_dir,auto_categories) "
            "VALUES(?,?,?,?,1)", (str(root.resolve()), "Media", "2024-01-01T00:00:00", ""),
        ).lastrowid

    result = media_roots.create_root(str(root))

    assert result["existing"] is True
    assert result["root"]["id"] == root_id
    assert result["root"]["download_dir"] == str(root.resolve() / "待整理")
    assert (root / "待整理").is_dir()
    assert intake_dirs["dirs"] == [str(root.resolve() / "待整理")]
    staging = [s for s in result["sources"] if s["category"] == "staging"]
    assert len(staging) == 1 and staging[0]["role"] == "download"
    # 幂等：再添加一次不会多出新的源
    again = media_roots.create_root(str(root))
    assert len(again["sources"]) == len(result["sources"])


def test_create_root_dry_run_writes_nothing(tmp_path, isolated_db, intake_dirs):
    root = tmp_path / "Media"
    root.mkdir()
    result = media_roots.create_root(str(root), dry_run=True)

    assert result["existing"] is False
    assert str(root.resolve() / "待整理") in result["created_dirs"]
    assert not (root / "待整理").exists()
    assert isolated_db.execute("SELECT COUNT(*) FROM media_roots").fetchone()[0] == 0
    assert intake_dirs["dirs"] == []


def test_repair_root_backfills_staging(tmp_path, isolated_db, intake_dirs):
    root = tmp_path / "Media"
    root.mkdir()
    with isolated_db as conn:
        root_id = conn.execute(
            "INSERT INTO media_roots(path,name,created_at,download_dir,auto_categories) "
            "VALUES(?,?,?,?,1)", (str(root.resolve()), "Media", "2024-01-01T00:00:00", ""),
        ).lastrowid
        # 旧版：只有类目源和下载源，没有待整理
        conn.execute(
            "INSERT INTO sources(path,name,media_type,created_at,root_id,role,category) "
            "VALUES(?,?,?,?,?,?,?)",
            (str(root / "下载" / "电影"), "电影", "movie", "", root_id, "download", "movie"),
        )

    result = media_roots.repair_root(root_id)

    assert str(root / "待整理") in result["created_dirs"]
    assert (root / "待整理").is_dir()
    roles = {(s["role"], s["category"]) for s in result["sources"]}
    assert ("download", "staging") in roles
    assert ("library", "movie") in roles
    assert ("download", "movie") in roles
    assert intake_dirs["dirs"] == [str(root.resolve() / "待整理")]


def test_unregister_removes_staging_from_intake_dirs(tmp_path, isolated_db, intake_dirs):
    root = tmp_path / "Media"
    root.mkdir()
    created = media_roots.create_root(str(root))
    rid = created["root"]["id"]
    marker = root / "电影" / "x.mkv"
    marker.write_bytes(b"x")
    other = str(tmp_path / "别处的下载目录")
    intake_dirs["dirs"] = [str(root.resolve() / "待整理"), other]

    result = media_roots.unregister_root(rid)
    assert result["ok"] is True
    assert result["note"] == "未删除任何磁盘文件"
    # 文件仍在，只是解除登记
    assert marker.exists()
    assert intake_dirs["dirs"] == [other]
    cur = isolated_db.execute("SELECT COUNT(*) FROM sources WHERE root_id=?", (rid,)).fetchone()[0]
    assert cur == 0


def test_unregister_with_purge_also_clears_staging(tmp_path, isolated_db, intake_dirs):
    root = tmp_path / "Media"
    root.mkdir()
    rid = media_roots.create_root(str(root))["root"]["id"]
    assert intake_dirs["dirs"] == [str(root.resolve() / "待整理")]

    media_roots.unregister_root(rid, purge=True)
    assert intake_dirs["dirs"] == []


@pytest.mark.parametrize("media_kind,folder", [
    ("movie", "电影"),
    ("movie_series", "电影"),
    ("tv", "电视剧"),
    ("anime", "动漫"),
    ("anime_movie", "剧场版动画"),
    ("music", "音乐"),
])
def test_target_library_root_maps_kind_to_category(tmp_path, isolated_db, intake_dirs,
                                                   media_kind, folder):
    root = tmp_path / "Media"
    root.mkdir()
    created = media_roots.create_root(str(root))
    staging = root / "待整理"
    (staging / "某资源").mkdir(parents=True)

    target, source_id = media_roots.target_library_root(staging / "某资源", media_kind)

    assert target == (root.resolve() / folder)
    with isolated_db as conn:
        row = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
    assert row["role"] == "library"
    assert row["root_id"] == created["root"]["id"]
    assert Path(row["path"]) == target


def test_target_library_root_creates_missing_category_source(tmp_path, isolated_db, intake_dirs):
    """旧根目录没有该类目源时，按需建目录并登记为 library 源。"""
    root = tmp_path / "Media"
    root.mkdir()
    with isolated_db as conn:
        rid = conn.execute(
            "INSERT INTO media_roots(path,name,created_at,download_dir,auto_categories) "
            "VALUES(?,?,?,?,1)",
            (str(root.resolve()), "Media", "2024-01-01T00:00:00", str(root.resolve() / "待整理")),
        ).lastrowid

    target, source_id = media_roots.target_library_root(root / "待整理", "anime")

    assert target == root.resolve() / "动漫"
    assert target.is_dir()
    with isolated_db as conn:
        row = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
    assert (row["role"], row["category"], row["root_id"]) == ("library", "anime", rid)


def test_target_library_root_rejects_path_outside_roots(tmp_path, isolated_db, intake_dirs):
    root = tmp_path / "Media"
    root.mkdir()
    media_roots.create_root(str(root))
    outside = tmp_path / "随便一个下载目录" / "某资源"
    outside.mkdir(parents=True)

    with pytest.raises(ValueError) as exc:
        media_roots.target_library_root(outside, "movie")
    assert "待整理目录未登记到媒体根目录" in str(exc.value)


def test_target_library_root_rejects_unknown_kind(tmp_path, isolated_db, intake_dirs):
    root = tmp_path / "Media"
    root.mkdir()
    media_roots.create_root(str(root))

    with pytest.raises(ValueError):
        media_roots.target_library_root(root / "待整理", "unknown")


def test_target_library_root_never_crosses_roots(tmp_path, isolated_db, intake_dirs):
    """资源在 A 盘的待整理里，就只能落到 A 盘的类目目录。"""
    disk_a = tmp_path / "DiskA"
    disk_b = tmp_path / "DiskB"
    disk_a.mkdir()
    disk_b.mkdir()
    media_roots.create_root(str(disk_a), "DiskA")
    media_roots.create_root(str(disk_b), "DiskB")

    target, _ = media_roots.target_library_root(disk_a / "待整理" / "某片", "movie")

    assert target == disk_a.resolve() / "电影"
    assert target != disk_b.resolve() / "电影"


def test_startup_backfill_keeps_staging_source(tmp_path):
    """启动回填不能把「待整理」staging 源重新归类成媒体库目录。"""
    conn = sqlite3.connect(tmp_path / "backfill.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(dbmod.SCHEMA)
    root = tmp_path / "Media"
    root.mkdir()
    root_id = conn.execute(
        "INSERT INTO media_roots(path,name,created_at,download_dir,auto_categories) "
        "VALUES(?,?,?,?,1)",
        (str(root.resolve()), "Media", "2024-01-01T00:00:00", str(root.resolve() / "待整理")),
    ).lastrowid
    conn.execute(
        "INSERT INTO sources(path,name,media_type,created_at,root_id,role,category) "
        "VALUES(?,?,?,?,?,?,?)",
        (str(root.resolve() / "待整理"), "下载整理 · 待整理", "", "", root_id,
         "download", "staging"),
    )

    dbmod._backfill_media_roots(conn)

    row = conn.execute(
        "SELECT * FROM sources WHERE name='下载整理 · 待整理'").fetchone()
    assert (row["role"], row["category"], row["root_id"]) == ("download", "staging", root_id)
    conn.close()
