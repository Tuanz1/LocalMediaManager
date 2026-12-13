"""媒体库根目录：自动建目录、登记 sources、修复、列表、解除登记。

用户只做一件事：添加一个根目录（如 /Volumes/Media4T）。之后的建目录、登记
数据源、扫描都由系统负责。目录创建只在「显式添加根目录」时发生。

新增根目录时总会生成 `<根目录>/待整理`（下载整理的暂存区），并自动纳入
下载整理的扫描目录；资源经人工确认后由 `target_library_root` 归入同一块
硬盘上对应的媒体类目目录（电影 / 电视剧 / 动漫 / 剧场版动画 / 音乐）。
"""
from __future__ import annotations

from pathlib import Path

from db import connect, now

# 下载整理的暂存目录：放在媒体根目录里，确认后直接归入同盘类目目录
STAGING_DIR = "待整理"
STAGING_NAME = "下载整理 · 待整理"

# (目录名, source.media_type, source.category)
CATEGORY_DIRS = (
    ("电影", "movie", "movie"),
    ("电视剧", "tv", "tv"),
    ("动漫", "tv", "anime"),
    ("剧场版动画", "movie", "anime_movie"),
    ("音乐", "music", "music"),
)
DOWNLOAD_DIRS = (
    ("节目", "tv", "tv"),
    ("电影", "movie", "movie"),
    ("音乐", "music", "music"),
)
DOWNLOAD_FOLDER = "下载"

# media_kind → 媒体类目（sources.category）。未知类型必须由人工指定。
LIBRARY_KIND_CATEGORY = {
    "movie": "movie",
    "movie_series": "movie",
    "anime_movie": "anime_movie",
    "tv": "tv",
    "anime": "anime",
    "music": "music",
}


def _resolve(path) -> Path:
    return Path(path).expanduser().resolve()


def _source_rows(conn, root_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT id, path, name, media_type, role, category, created_at "
        "FROM sources WHERE root_id=? ORDER BY id", (root_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _root_counts(conn, root_id: int) -> dict:
    row = conn.execute(
        "SELECT "
        "(SELECT COUNT(*) FROM movie_files mf JOIN sources s ON mf.source_id=s.id WHERE s.root_id=?) AS movie_count, "
        "(SELECT COUNT(*) FROM tv_episodes te JOIN sources s ON te.source_id=s.id WHERE s.root_id=?) AS episode_count, "
        "(SELECT COUNT(*) FROM tracks t JOIN sources s ON t.source_id=s.id WHERE s.root_id=?) AS track_count, "
        "(SELECT MAX(last_scan_at) FROM sources WHERE root_id=?) AS last_scan_at",
        (root_id, root_id, root_id, root_id),
    ).fetchone()
    return dict(row) if row else {}


def _validate_not_nested(path: Path, exclude_root_id: int = 0) -> None:
    with connect() as conn:
        rows = conn.execute("SELECT id, path FROM media_roots").fetchall()
    for r in rows:
        if exclude_root_id and r["id"] == exclude_root_id:
            continue
        other = Path(r["path"]).resolve()
        if path == other:
            continue
        try:
            if path in other.parents:
                raise ValueError(f"该目录包含已登记的根目录「{other}」")
            if other in path.parents:
                raise ValueError(f"该目录位于已登记的根目录「{other}」之内")
        except ValueError:
            raise
        except Exception:
            pass


def _legacy_download_enabled(conn, root_id: int) -> bool:
    """是否保留了旧版 `下载/节目|电影|音乐` 兼容目录（按已登记的下载源判断）。"""
    row = conn.execute(
        "SELECT 1 FROM sources WHERE root_id=? AND role='download' "
        "AND category IN ('tv','movie','music') LIMIT 1", (root_id,),
    ).fetchone()
    return bool(row)


def _intake_dirs_add(paths) -> None:
    """把目录并入下载整理的扫描清单（去重，保留用户手动添加的目录）。"""
    import ingest  # 延迟导入：ingest 依赖 db/settings，避免模块级循环依赖

    dirs = list(ingest.get_config().get("dirs") or [])
    added = [str(p) for p in paths if str(p) and str(p) not in dirs]
    if added:
        ingest.save_config(dirs=dirs + added)


def _intake_dirs_remove(paths) -> None:
    """从下载整理的扫描清单里移除目录（不删除磁盘文件）。"""
    import ingest

    dirs = list(ingest.get_config().get("dirs") or [])
    drop = {str(p) for p in paths}
    kept = [d for d in dirs if d not in drop]
    if len(kept) != len(dirs):
        ingest.save_config(dirs=kept)


def create_root(path: str, name: str = "", create_download: bool = True,
                dry_run: bool = False) -> dict:
    root = _resolve(path)
    if not root.is_dir():
        raise ValueError("目录不存在")

    staging = root / STAGING_DIR
    download_base = root / DOWNLOAD_FOLDER

    with connect() as conn:
        existing = conn.execute(
            "SELECT * FROM media_roots WHERE path=?", (str(root),)
        ).fetchone()
    if existing:
        # 已登记的根目录重复添加：幂等补齐 staging 目录与扫描清单
        root_id = existing["id"]
        if dry_run:
            with connect() as conn:
                sources = _source_rows(conn, root_id)
            return {
                "root": dict(existing), "sources": sources,
                "created_dirs": [], "existing": True,
            }
        created_dirs: list[str] = []
        with connect() as conn:
            if not staging.is_dir():
                staging.mkdir(parents=True, exist_ok=True)
                created_dirs.append(str(staging))
            _register_dir(conn, root_id, staging, "", "staging", "download", STAGING_NAME)
            conn.execute(
                "UPDATE media_roots SET download_dir=? WHERE id=? AND download_dir<>?",
                (str(staging), root_id, str(staging)),
            )
            sources = _source_rows(conn, root_id)
            root_row = conn.execute(
                "SELECT * FROM media_roots WHERE id=?", (root_id,)).fetchone()
        _intake_dirs_add([staging])
        return {
            "root": dict(root_row), "sources": sources,
            "created_dirs": created_dirs, "existing": True,
        }

    _validate_not_nested(root)

    planned_dirs = [staging] + [root / d for d, _, _ in CATEGORY_DIRS]
    if create_download:
        planned_dirs += [download_base / d for d, _, _ in DOWNLOAD_DIRS]

    if dry_run:
        return {
            "root": {
                "id": 0, "path": str(root), "name": name or root.name,
                "download_dir": str(staging), "is_cloud": 0,
                "auto_categories": 1, "created_at": now(),
            },
            "sources": [],
            "created_dirs": [str(d) for d in planned_dirs if not d.is_dir()],
            "existing": False,
        }

    created_dirs = []
    for d in planned_dirs:
        if not d.is_dir():
            d.mkdir(parents=True, exist_ok=True)
            created_dirs.append(str(d))

    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO media_roots(path, name, created_at, download_dir, auto_categories) "
            "VALUES(?,?,?,?,1)",
            (str(root), name or root.name, now(), str(staging)),
        )
        root_id = cur.lastrowid

        # 待整理目录用 role='download' 登记，默认的 /api/sources 查询继续排除它
        _register_dir(conn, root_id, staging, "", "staging", "download", STAGING_NAME)
        for d, media_type, category in CATEGORY_DIRS:
            _register_dir(conn, root_id, root / d, media_type, category, "library")
        if create_download:
            for d, media_type, category in DOWNLOAD_DIRS:
                _register_dir(conn, root_id, download_base / d, media_type, category, "download")
        sources = _source_rows(conn, root_id)
        root_row = conn.execute("SELECT * FROM media_roots WHERE id=?", (root_id,)).fetchone()

    # 新增根目录后自动纳入下载整理扫描清单
    _intake_dirs_add([staging])

    return {
        "root": dict(root_row),
        "sources": sources,
        "created_dirs": created_dirs,
        "existing": False,
    }


def _register_dir(conn, root_id: int, path: Path, media_type: str, category: str,
                  role: str, name: str = "") -> None:
    conn.execute(
        "INSERT INTO sources(path, name, media_type, created_at, root_id, role, category) "
        "VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(path) DO UPDATE SET root_id=excluded.root_id, role=excluded.role, "
        "category=excluded.category",
        (str(path), name or path.name, media_type, now(), root_id, role, category),
    )


def list_roots() -> list[dict]:
    with connect() as conn:
        roots = conn.execute("SELECT * FROM media_roots ORDER BY id").fetchall()
        result = []
        for r in roots:
            rid = r["id"]
            item = dict(r)
            item["sources"] = _source_rows(conn, rid)
            item["counts"] = _root_counts(conn, rid)
            item["missing_dirs"] = _missing_dirs(
                Path(r["path"]), _legacy_download_enabled(conn, rid))
            result.append(item)
    return result


def _missing_dirs(root: Path, legacy_download: bool = False) -> list[str]:
    missing = []
    if not (root / STAGING_DIR).is_dir():
        missing.append(str(root / STAGING_DIR))
    for d, _, _ in CATEGORY_DIRS:
        if not (root / d).is_dir():
            missing.append(str(root / d))
    if legacy_download:
        base = root / DOWNLOAD_FOLDER
        for d, _, _ in DOWNLOAD_DIRS:
            if not (base / d).is_dir():
                missing.append(str(base / d))
    return missing


def repair_root(root_id: int) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_roots WHERE id=?", (root_id,)).fetchone()
    if not row:
        raise ValueError("根目录不存在")
    root = Path(row["path"])
    staging = root / STAGING_DIR
    created = []
    for target in [staging] + [root / d for d, _, _ in CATEGORY_DIRS]:
        if not target.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            created.append(str(target))
    with connect() as conn:
        # 旧版 `下载/节目|电影|音乐` 只在原来就登记过时补齐，避免凭空多出目录
        legacy = _legacy_download_enabled(conn, root_id)
        base = root / DOWNLOAD_FOLDER
        if legacy:
            for d, _, _ in DOWNLOAD_DIRS:
                target = base / d
                if not target.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    created.append(str(target))
        _register_dir(conn, root_id, staging, "", "staging", "download", STAGING_NAME)
        for d, media_type, category in CATEGORY_DIRS:
            _register_dir(conn, root_id, root / d, media_type, category, "library")
        if legacy:
            for d, media_type, category in DOWNLOAD_DIRS:
                _register_dir(conn, root_id, base / d, media_type, category, "download")
        conn.execute(
            "UPDATE media_roots SET download_dir=? WHERE id=?", (str(staging), root_id))
        sources = _source_rows(conn, root_id)
    _intake_dirs_add([staging])
    return {"created_dirs": created, "sources": sources}


def unregister_root(root_id: int, purge: bool = False) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_roots WHERE id=?", (root_id,)).fetchone()
        if not row:
            raise ValueError("根目录不存在")
        if purge:
            title_ids = [r["id"] for r in conn.execute(
                "SELECT mt.id FROM media_titles mt JOIN sources s ON mt.source_id=s.id "
                "WHERE s.root_id=?", (root_id,),
            ).fetchall()]
            conn.execute(
                "DELETE FROM tracks WHERE source_id IN (SELECT id FROM sources WHERE root_id=?)",
                (root_id,))
            conn.execute(
                "DELETE FROM movie_files WHERE source_id IN (SELECT id FROM sources WHERE root_id=?)",
                (root_id,))
            conn.execute(
                "DELETE FROM tv_episodes WHERE source_id IN (SELECT id FROM sources WHERE root_id=?)",
                (root_id,))
            for table in ("media_credits", "media_images", "media_subtitles", "media_match_logs"):
                for tid in title_ids:
                    conn.execute(
                        f"DELETE FROM {table} WHERE owner_type='title' AND owner_id=?", (tid,))
            conn.executemany("DELETE FROM media_themes WHERE title_id=?", [(i,) for i in title_ids])
            conn.executemany("DELETE FROM media_titles WHERE id=?", [(i,) for i in title_ids])
            conn.execute("DELETE FROM sources WHERE root_id=?", (root_id,))
        else:
            conn.execute("UPDATE sources SET root_id=0 WHERE root_id=?", (root_id,))
        conn.execute("DELETE FROM media_roots WHERE id=?", (root_id,))
    # 无论是否清理媒体记录，都要把该根目录的待整理路径移出扫描清单
    _intake_dirs_remove([Path(row["path"]) / STAGING_DIR])
    return {"ok": True, "purged": bool(purge), "note": "未删除任何磁盘文件"}


# ---------------------------------------------------------------- 待整理 → 媒体类目

def _category_dir(category: str) -> tuple[str, str, str]:
    """类目 → (目录名, media_type, category)。"""
    for dirname, media_type, cat in CATEGORY_DIRS:
        if cat == category:
            return dirname, media_type, cat
    raise ValueError(f"未知的媒体类目：{category}")


def _root_for_path(path) -> tuple[int, Path] | None:
    """定位路径所属的媒体根目录（只认已登记的根，取最具体的那个）。"""
    target = _resolve(path)
    best: tuple[int, Path] | None = None
    with connect() as conn:
        rows = conn.execute("SELECT id, path FROM media_roots").fetchall()
    for row in rows:
        try:
            root = Path(row["path"]).expanduser()
            if not root.is_absolute():
                continue
            root = root.resolve()
        except OSError:
            continue
        if target == root or root in target.parents:
            if best is None or len(root.parts) > len(best[1].parts):
                best = (row["id"], root)
    return best


def target_library_root(staging_path, media_kind: str) -> tuple[Path, int]:
    """资源当前路径 → 同一根目录下的媒体类目目录与对应 library source。

    只能落在资源所属的那一个媒体根目录里，绝不跨盘/跨根；找不到所属根目录
    或类型未知时直接抛错，交给人工处理。
    """
    category = LIBRARY_KIND_CATEGORY.get(str(media_kind or "").strip().lower())
    if not category:
        raise ValueError(
            f"未知的媒体类型「{media_kind}」，请先在清单里指定 "
            "电影 / 电视剧 / 动漫 / 剧场版动画 / 音乐")
    found = _root_for_path(staging_path)
    if not found:
        raise ValueError("待整理目录未登记到媒体根目录")
    root_id, root = found
    dirname, media_type, category = _category_dir(category)
    target = root / dirname
    with connect() as conn:
        source = conn.execute(
            "SELECT id FROM sources WHERE root_id=? AND role='library' AND category=? "
            "ORDER BY id LIMIT 1", (root_id, category),
        ).fetchone()
        if source:
            return target, source["id"]
        # 类目源缺失（旧根目录没登记全）时补建目录并登记，后续扫描才看得见
        if not target.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        _register_dir(conn, root_id, target, media_type, category, "library")
        source = conn.execute(
            "SELECT id FROM sources WHERE root_id=? AND role='library' AND category=? "
            "ORDER BY id LIMIT 1", (root_id, category),
        ).fetchone()
    if not source:
        raise ValueError(f"无法把「{target}」登记为媒体类目数据源")
    return target, source["id"]
