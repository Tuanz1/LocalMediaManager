"""Local Emby Media Manager - music module API."""
import json
import os
import re
import shutil
import sqlite3
import urllib.parse
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse, Response, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import dialog
import emby
import playlists
import services
import video_duplicates
import video_franchises
from config import DATA_DIR
from db import connect, get_settings, init_db, now, row_to_dict, set_setting
from metadata import field_snapshot, read_metadata
import organizer
from organizer import plan as organize_plan
from scanner import scan_source
from video_scanner import scan_video_source, regroup_tv_titles, remote_fs_type, source_tree_signature
from scrapers import get_scraper, list_providers
from tasks import manager

init_db()
app = FastAPI(title="Emby Media Manager", version="0.5.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def cache_policy(request: Request, call_next):
    """入口 HTML 必须每次校验，避免浏览器复用旧页面引用已删除的构建资源；
    带哈希的构建产物可长期强缓存。"""
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/assets/"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    else:
        response.headers["Cache-Control"] = "no-store, must-revalidate"
    return response

# Electron 打包态用 EMBY_FRONTEND_DIST 指向 resources 里的前端产物；开发态用仓库路径
FRONTEND_DIST = Path(os.environ.get("EMBY_FRONTEND_DIST")
                     or Path(__file__).resolve().parent.parent / "frontend" / "dist")


class SourceIn(BaseModel):
    path: str
    name: str = ""
    media_type: str = "music"
    min_size_mb: float = 0
    exclude_patterns: str = ""
    # 云盘/网络挂载标记：None=未指定（自动识别），True/False=用户显式确认
    is_cloud: bool | None = None


class SourceCloudIn(BaseModel):
    """用户手动确认某个数据源是否为云盘/网络挂载。"""
    is_cloud: bool


class SourceRefIn(BaseModel):
    """只带一个可选 source_id 的请求体（扫描 / 重新归类）。"""
    source_id: int | None = None


class TrackUpdate(BaseModel):
    updates: dict = {}
    options: dict = {}


class BatchUpdate(BaseModel):
    ids: list[int]
    updates: dict = {}
    options: dict = {}


class DeleteTracks(BaseModel):
    ids: list[int]


class MarkScraped(BaseModel):
    ids: list[int] = []
    scraped: int = 1
    all_complete: bool = False


class PlaylistCreate(BaseModel):
    name: str = ""
    track_ids: list[int] = []


class PlaylistRename(BaseModel):
    name: str


class PlaylistTracks(BaseModel):
    track_ids: list[int] = []


class ScrapeSearch(BaseModel):
    provider: str = ""
    query: str
    kind: str = "album"


class ScrapeDetail(BaseModel):
    provider: str
    candidate: dict
    track_id: int | None = None


class ScrapeApply(BaseModel):
    track_id: int
    provider: str
    candidate: dict
    detail: dict
    matched: dict
    options: dict = {}


class ScrapeApplyBatch(BaseModel):
    ids: list[int]
    provider: str
    candidate: dict
    detail: dict
    options: dict = {}


class BatchScrape(BaseModel):
    ids: list[int]
    options: dict = {}


class AutoScrape(BaseModel):
    options: dict = {}


class ArtistArtwork(BaseModel):
    ids: list[int]
    options: dict = {}


class OrganizePreview(BaseModel):
    ids: list[int] = []
    source_id: int | None = None
    template: str = ""
    target_root: str = ""
    collision_policy: str = "skip"


class OrganizeExecute(BaseModel):
    plans: list[dict]


class CleanEmptyDirs(BaseModel):
    roots: list[str]
    exclude: list[str] = []


class SettingsIn(BaseModel):
    settings: dict


class FolderDialogIn(BaseModel):
    title: str = "选择音乐目录"


@app.post("/api/dialog/folder")
def pick_folder(body: FolderDialogIn | None = None):
    try:
        return {"path": dialog.pick_folder((body or FolderDialogIn()).title), "error": ""}
    except dialog.PickerUnavailable as exc:
        return {"path": None, "error": str(exc)}
    except Exception as exc:
        return {"path": None, "error": f"打开目录选择器失败：{exc}"}


@app.get("/api/sources")
def sources(include_download: int = 0):
    where = "" if include_download else "WHERE s.role != 'download'"
    with connect() as conn:
        rows = conn.execute(
            "SELECT s.*, "
            "(SELECT COUNT(*) FROM tracks t WHERE t.source_id=s.id) AS track_count, "
            "(SELECT COUNT(*) FROM movie_files mf WHERE mf.source_id=s.id) AS movie_count, "
            "(SELECT COUNT(*) FROM tv_episodes te WHERE te.source_id=s.id) AS episode_count, "
            "(SELECT COUNT(*) FROM media_titles mt WHERE mt.source_id=s.id) AS title_count "
            f"FROM sources s {where} ORDER BY s.id"
        ).fetchall()
    return [row_to_dict(r) for r in rows]


@app.get("/api/roots")
def media_roots_list():
    import media_roots
    return media_roots.list_roots()


@app.post("/api/roots")
def media_roots_add(body: dict):
    import media_roots
    try:
        return media_roots.create_root(
            body.get("path") or "", body.get("name") or "",
            create_download=bool(body.get("create_download", True)),
            dry_run=bool(body.get("dry_run", False)),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/roots/{root_id}/repair")
def media_roots_repair(root_id: int):
    import media_roots
    try:
        return media_roots.repair_root(root_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.delete("/api/roots/{root_id}")
def media_roots_delete(root_id: int, purge: int = 0):
    import media_roots
    try:
        return media_roots.unregister_root(root_id, bool(purge))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/sources/probe-cloud")
def probe_cloud(path: str = ""):
    """探测路径是否位于云盘/网络挂载。自动识别失败时返回 detected=False，交给用户确认。"""
    if not path:
        raise HTTPException(400, "缺少路径")
    target = Path(path).expanduser().resolve()
    fs_type = remote_fs_type(target)
    return {"path": str(target), "detected": bool(fs_type), "fs_type": fs_type}


@app.post("/api/sources")
def add_source(body: SourceIn):
    path = Path(body.path).expanduser().resolve()
    if not path.is_dir():
        raise HTTPException(400, "目录不存在")
    media_type = body.media_type if body.media_type in ("music", "movie", "tv") else "music"
    # 云盘识别：用户显式指定优先；否则自动探测 mount 表。
    auto_fs = remote_fs_type(path)
    if body.is_cloud is None:
        is_cloud = 1 if auto_fs else 0
        cloud_auto = 1 if auto_fs else 0
    else:
        is_cloud = 1 if body.is_cloud else 0
        cloud_auto = 0
    with connect() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO sources(path, name, media_type, min_size_mb, exclude_patterns, created_at, is_cloud, cloud_auto) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (str(path), body.name or path.name, media_type, body.min_size_mb,
                 body.exclude_patterns, now(), is_cloud, cloud_auto),
            )
        except Exception:
            raise HTTPException(400, "该目录已添加")
        source_id = cur.lastrowid
    scan_fn = scan_source if media_type == "music" else scan_video_source
    task_id = manager.run(
        "scan",
        lambda report, cancelled: scan_fn(source_id, str(path), report, cancelled),
    )
    return {
        "id": source_id, "task_id": task_id, "path": str(path),
        "name": body.name or path.name, "media_type": media_type,
        "is_cloud": bool(is_cloud), "cloud_auto": bool(cloud_auto),
    }


@app.patch("/api/sources/{source_id}/cloud")
def set_source_cloud(source_id: int, body: SourceCloudIn):
    """用户手动确认/取消数据源的云盘标记。"""
    with connect() as conn:
        cur = conn.execute(
            "UPDATE sources SET is_cloud=?, cloud_auto=0 WHERE id=?",
            (1 if body.is_cloud else 0, source_id),
        )
        if not cur.rowcount:
            raise HTTPException(404, "数据源不存在")
    return {"ok": True, "id": source_id, "is_cloud": body.is_cloud}


@app.delete("/api/sources/{source_id}")
def delete_source(source_id: int):
    with connect() as conn:
        title_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM media_titles WHERE source_id=?", (source_id,)
        ).fetchall()]
        conn.execute("DELETE FROM tracks WHERE source_id=?", (source_id,))
        conn.execute("DELETE FROM movie_files WHERE source_id=?", (source_id,))
        conn.execute("DELETE FROM tv_episodes WHERE source_id=?", (source_id,))
        for table in ("media_credits", "media_images", "media_subtitles", "media_match_logs"):
            for title_id in title_ids:
                conn.execute(
                    f"DELETE FROM {table} WHERE owner_type='title' AND owner_id=?", (title_id,)
                )
        conn.executemany("DELETE FROM media_themes WHERE title_id=?", [(i,) for i in title_ids])
        conn.executemany("DELETE FROM media_titles WHERE id=?", [(i,) for i in title_ids])
        conn.execute("DELETE FROM sources WHERE id=?", (source_id,))
    return {"ok": True}


def _flow_on(settings, key):
    return str(settings.get(key) or "0") == "1"


def _auto_organize_music_source(source, settings, report, cancelled):
    """Organize freshly scraped tracks in one source using the saved template."""
    template = settings.get("organize_template") or ""
    if not template:
        return {"skipped": True, "message": "未设置整理模板"}
    tracks = services.get_tracks(
        "WHERE source_id=? AND scraped=1", (source["id"],), limit=100000
    )
    if not tracks:
        return {"skipped": True, "message": "没有已刮削曲目"}
    plans = organize_plan(
        tracks, template, source["path"], settings.get("collision_policy") or "skip"
    )
    return services.execute_organize(plans, None, report, cancelled)


def _run_scan_automation(source, settings, report, cancelled):
    """Run the configured post-scan pipeline for one source.

    Stage 1 (scan) is always enabled. Stage 2/3 are independent switches but
    stage 3 implies stage 2, enforced by both the settings UI and this guard.
    """
    media_type = source["media_type"] or "music"
    if media_type not in ("music", "movie", "tv"):
        media_type = "music"
    if cancelled and cancelled():
        return {}
    scrape = _flow_on(settings, f"auto_{media_type}_scrape")
    organize = _flow_on(settings, f"auto_{media_type}_organize") and scrape
    if not scrape:
        return {}
    try:
        if media_type == "music":
            result = services.auto_scrape(
                {"source_id": source["id"]}, report, cancelled
            )
            org = _auto_organize_music_source(source, settings, report, cancelled) if organize else None
        else:
            from video_auto import auto_scrape_video

            options = {"source_id": source["id"]}
            if organize:
                options["organize"] = "1"
            result = auto_scrape_video(media_type, options, report, cancelled)
            org = None
    except Exception as exc:  # noqa: BLE001 自动化失败不能回滚已完成的扫描
        return {"error": str(exc), "message": f"自动化失败：{str(exc)[:80]}"}
    message = str(result.get("message") or "自动刮削完成")
    if org and not org.get("skipped"):
        done = org.get("done") or org.get("applied") or 0
        message += f"；自动整理 {done} 项"
    return {"message": message, "result": result, "organize": org}


@app.post("/api/scan")
def scan(source_id: int | None = None, body: SourceRefIn | None = None):
    # source_id 既可走查询参数，也可放在请求体里（前端按媒体类型传体）
    sid = body.source_id if body and body.source_id else source_id
    with connect() as conn:
        if sid:
            rows = conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM sources").fetchall()
    if not rows:
        raise HTTPException(404, "没有可扫描的数据源")
    # 下载暂存目录不参与媒体库扫描，需走「下载整理」。
    download_rows = [r for r in rows if r["role"] == "download"]
    if sid and download_rows:
        raise HTTPException(400, "下载暂存目录不参与媒体库扫描，请在「下载整理」中处理")
    rows = [r for r in rows if r["role"] != "download"]
    if not rows:
        raise HTTPException(404, "没有可扫描的数据源")

    def worker(report, cancelled):
        errors, added, updated, removed, duplicates = [], 0, 0, 0, 0
        settings = get_settings()
        automation = []
        skipped = 0
        for i, source in enumerate(rows, 1):
            if report:
                report(message=f"扫描数据源 {i}/{len(rows)}：{source['name']}")
            scan_fn = scan_source if (source["media_type"] or "music") == "music" else scan_video_source
            signature = ""
            cached_result = None
            if scan_fn is scan_source:
                # Music sources do not have their own fingerprint cache; do it
                # here so an unchanged folder skips parsing just like video.
                signature = source_tree_signature(Path(source["path"]))
                with connect() as conn:
                    cached = conn.execute(
                        "SELECT signature,result_json FROM scan_source_cache WHERE source_id=?",
                        (source["id"],),
                    ).fetchone()
                if cached and cached["signature"] == signature and cached["result_json"]:
                    try:
                        cached_result = json.loads(cached["result_json"])
                    except (ValueError, TypeError):
                        cached_result = None
            if cached_result is not None:
                if report:
                    report(message=f"{source['name']}：目录未变更，跳过扫描")
                result = {**cached_result, "skipped": True}
            else:
                result = scan_fn(source["id"], source["path"], report, cancelled)
                if scan_fn is scan_source and signature:
                    with connect() as conn:
                        conn.execute(
                            "INSERT INTO scan_source_cache(source_id,signature,result_json,updated_at) "
                            "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
                            "signature=excluded.signature, result_json=excluded.result_json, "
                            "updated_at=excluded.updated_at",
                            (source["id"], signature, json.dumps(result, ensure_ascii=False), now()),
                        )
            added += result["added"]
            updated += result["updated"]
            removed += result["removed"]
            duplicates += int(result.get("duplicates") or 0)
            skipped += (int(result.get("total") or 0) if result.get("skipped")
                        else int(result.get("unchanged") or 0))
            errors.extend(result["errors"])
            if source["media_type"] == "tv":
                regroup_tv_titles(source["id"])
            auto = _run_scan_automation(source, settings, report, cancelled)
            if auto:
                automation.append(f"{source['name']}：{auto.get('message') or '已完成'}")
        message = f"扫描完成：新增 {added}，更新 {updated}，移除 {removed}"
        if duplicates:
            message += f"，同集重复 {duplicates}（已保留画质最好的一份，文件未删除）"
        if skipped and not (added or updated or removed):
            message += f"；{skipped} 个文件未变更，已跳过"
        if automation:
            message += "；自动化：" + "；".join(automation)
        return {"errors": errors, "message": message, "automation": automation}

    return {"task_id": manager.run("scan", worker)}


@app.get("/api/tasks")
def recent_tasks(limit: int = 100):
    """任务历史（供设置里的「任务记录」查看；任务中心只展示进行中/刚完成的任务）。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (max(1, min(limit, 500)),)
        ).fetchall()
    return [row_to_dict(r) for r in rows]


@app.get("/api/tasks/{task_id}")
def task(task_id: int):
    with connect() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise HTTPException(404, "任务不存在")
    data = row_to_dict(row)
    data["result"] = json.loads(data.pop("result_json", "") or "[]")
    return data


@app.post("/api/tasks/{task_id}/cancel")
def cancel_task(task_id: int):
    return {"ok": manager.cancel(task_id)}


SORT_COLUMNS = {
    "title": "title", "artist": "artist", "album": "album",
    "year": "year", "format": "format", "duration": "duration",
    "rel_path": "rel_path", "has_lyrics": "has_lyrics",
}


@app.get("/api/tracks")
def tracks(
    source_id: int | None = None,
    artist: str = "",
    album: str = "",
    genre: str = "",
    q: str = "",
    scraped: str = "",
    lyrics: str = "",
    page: int = 1,
    size: int = 50,
    sort: str = "title",
    order: str = "asc",
):
    clauses, params = [], []
    for column, value in (("source_id", source_id), ("artist", artist), ("album", album), ("genre", genre)):
        if value:
            clauses.append(f"{column}=?" if column == "source_id" else f"{column} LIKE ?")
            params.append(value if column == "source_id" else f"%{value}%")
    if q:
        clauses.append("(title LIKE ? OR artist LIKE ? OR album LIKE ? OR path LIKE ?)")
        params.extend([f"%{q}%"] * 4)
    if scraped in ("0", "1"):
        clauses.append("scraped=?")
        params.append(int(scraped))
    if lyrics == "0":
        clauses.append("(lyrics IS NULL OR TRIM(lyrics)='')")
    elif lyrics == "1":
        clauses.append("(lyrics IS NOT NULL AND TRIM(lyrics)!='')")
    elif lyrics == "short":
        clauses.append("(lyrics IS NOT NULL AND TRIM(lyrics)!='' AND LENGTH(TRIM(lyrics)) < 100)")
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    limit = 10**9 if size <= 0 else size
    offset = 0 if size <= 0 else (page - 1) * size
    column = SORT_COLUMNS.get(sort, "title")
    direction = "DESC" if order.lower() == "desc" else "ASC"
    order_by = f"{column} COLLATE NOCASE {direction}"
    return {
        "total": services.count_tracks(where, tuple(params)),
        "items": services.get_tracks(where, tuple(params), limit, offset, order_by),
    }


@app.get("/api/duplicates")
def duplicates(mode: str = "meta"):
    if mode not in ("meta", "file"):
        raise HTTPException(400, "mode 只能是 meta 或 file")
    groups = services.find_duplicates(mode)
    return {"mode": mode, "groups": groups, "total": len(groups)}


class VideoDuplicateSelection(BaseModel):
    key: str
    keep_id: int
    delete_ids: list[int] = []


class VideoDuplicateDeleteIn(BaseModel):
    selections: list[VideoDuplicateSelection] = []


@app.get("/api/duplicates/video")
@app.get("/api/video/duplicates")
def video_duplicates_api(media_type: str = ""):
    """影视重复候选：展示各版本清晰度 / 集数等，供用户选择保留项。"""
    groups = video_duplicates.detect(media_type or None)
    return {"groups": groups, "total": len(groups)}


@app.post("/api/duplicates/video/delete")
@app.post("/api/video/duplicates/delete")
def delete_video_duplicates_api(body: VideoDuplicateDeleteIn):
    # 校验在任务启动前同步完成：重复组变化 / 删掉保留项 / 删空一组一律整批拒绝。
    try:
        ids = video_duplicates.validate_selection([s.model_dump() for s in body.selections])
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    task_id = manager.run(
        "delete",
        lambda report, cancelled: video_duplicates.delete_titles(ids, None, report, cancelled),
        total=len(ids),
    )
    return {"task_id": task_id, "ids": ids}


@app.get("/api/filters")
def filters():
    with connect() as conn:
        result = {}
        for key in ("artist", "album_artist", "album", "genre", "year", "format"):
            result[key] = [
                {"value": r[0], "count": r[1]}
                for r in conn.execute(
                    f"SELECT {key}, COUNT(*) FROM tracks WHERE {key} IS NOT NULL AND {key}!='' "
                    f"GROUP BY {key} ORDER BY COUNT(*) DESC, {key} LIMIT 200"
                ).fetchall()
            ]
        result["scraped"] = [
            {"value": str(r[0]), "count": r[1]}
            for r in conn.execute(
                "SELECT scraped, COUNT(*) FROM tracks GROUP BY scraped ORDER BY scraped"
            ).fetchall()
        ]
        lyric_row = conn.execute(
            "SELECT "
            "SUM(CASE WHEN lyrics IS NULL OR TRIM(lyrics)='' THEN 1 ELSE 0 END) AS missing, "
            "SUM(CASE WHEN lyrics IS NOT NULL AND TRIM(lyrics)!='' THEN 1 ELSE 0 END) AS has, "
            "SUM(CASE WHEN lyrics IS NOT NULL AND TRIM(lyrics)!='' AND LENGTH(TRIM(lyrics)) < 100 "
            "THEN 1 ELSE 0 END) AS short "
            "FROM tracks"
        ).fetchone()
        result["lyrics"] = [
            {"value": "0", "count": lyric_row["missing"]},
            {"value": "1", "count": lyric_row["has"]},
            {"value": "short", "count": lyric_row["short"]},
        ]
    return result


MEDIA_SORT_COLUMNS = {
    "title": "mt.title",
    "year": "mt.year",
    "rating": "mt.rating",
    "added": "mt.id",
    "updated": "mt.updated_at",
    "file_count": "mt.file_count",
}


def _media_list(media_type, source_id=None, q="", year="", scraped="", locked="",
                page=1, size=50, sort="title", order="asc"):
    clauses, params = ["mt.media_type=?"], [media_type]
    if source_id:
        clauses.append("mt.source_id=?")
        params.append(source_id)
    if q:
        clauses.append("(mt.title LIKE ? OR mt.original_title LIKE ? OR mt.overview LIKE ?)")
        params.extend([f"%{q}%"] * 3)
    if year:
        clauses.append("mt.year=?")
        params.append(year)
    if scraped in ("0", "1"):
        clauses.append("mt.scraped=?")
        params.append(int(scraped))
    if locked in ("0", "1"):
        clauses.append("mt.locked=?")
        params.append(int(locked))
    where = "WHERE " + " AND ".join(clauses)
    column = MEDIA_SORT_COLUMNS.get(sort, "mt.title")
    direction = "DESC" if order.lower() == "desc" else "ASC"
    offset = 0 if size <= 0 else (page - 1) * size
    limit = 10**9 if size <= 0 else size
    cache_key = json.dumps(
        [media_type, source_id, q, year, scraped, locked, page, size, sort, order],
        ensure_ascii=False,
    )
    with connect() as conn:
        # Cache fingerprint = underlying row counts + newest modification time.
        # Scrape/scan/refresh all touch one of these, so the cache invalidates
        # naturally without a hand-maintained list of invalidation call sites.
        fp = conn.execute(
            "SELECT "
            "(SELECT COUNT(*) FROM media_titles WHERE media_type=?), "
            "(SELECT COALESCE(MAX(updated_at),'') FROM media_titles WHERE media_type=?), "
            "(SELECT COALESCE(MAX(locked_at),'') FROM media_titles WHERE media_type=?), "
            "(SELECT COUNT(*) FROM movie_files), "
            "(SELECT COALESCE(MAX(updated_at),'') FROM movie_files), "
            "(SELECT COUNT(*) FROM tv_episodes), "
            "(SELECT COALESCE(MAX(updated_at),'') FROM tv_episodes), "
            "(SELECT COALESCE(MAX(last_scan_at),'') FROM sources)",
            (media_type, media_type, media_type),
        ).fetchone()
        fingerprint = "|".join(str(v) for v in fp)
        hit = conn.execute(
            "SELECT result_json FROM media_list_cache WHERE cache_key=? AND fingerprint=?",
            (cache_key, fingerprint),
        ).fetchone()
        if hit:
            try:
                return json.loads(hit["result_json"])
            except (ValueError, TypeError):
                pass

        total = conn.execute(
            f"SELECT COUNT(*) FROM media_titles mt {where}", tuple(params)
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT mt.*,
              (SELECT COUNT(*) FROM movie_files mf WHERE mf.title_id=mt.id) AS movie_file_count,
              (SELECT COUNT(*) FROM tv_episodes te WHERE te.title_id=mt.id) AS episode_count,
              (SELECT COUNT(*) FROM tv_seasons ts WHERE ts.title_id=mt.id) AS season_count,
              (SELECT mf.resolution FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS resolution,
              (SELECT mf.format FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS format,
              (SELECT mf.codec FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS codec,
              (SELECT mf.hdr FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS hdr,
              (SELECT mf.audio_codec FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS audio_codec,
              (SELECT mf.audio_channels FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS audio_channels,
              (SELECT mf.frame_rate FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS frame_rate,
              (SELECT mf.bitrate FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS bitrate,
              (SELECT mf.rel_path FROM movie_files mf WHERE mf.title_id=mt.id ORDER BY mf.id LIMIT 1) AS sample_path,
              (SELECT te.rel_path FROM tv_episodes te WHERE te.title_id=mt.id ORDER BY te.id LIMIT 1) AS episode_path
            FROM media_titles mt {where}
            ORDER BY {column} COLLATE NOCASE {direction}
            LIMIT ? OFFSET ?
            """,
            tuple(params) + (limit, offset),
        ).fetchall()
    items = []
    for row in rows:
        data = row_to_dict(row)
        data["has_poster"] = _poster_ready(data)
        items.append(data)
    result = {"total": total, "items": items}
    try:
        with connect() as conn:
            conn.execute(
                "INSERT INTO media_list_cache(cache_key,fingerprint,result_json,updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET "
                "fingerprint=excluded.fingerprint, result_json=excluded.result_json, "
                "updated_at=excluded.updated_at",
                (cache_key, fingerprint, json.dumps(result, ensure_ascii=False, default=str), now()),
            )
    except Exception:  # noqa: BLE001 缓存失败不影响本次响应
        pass
    return result


@app.get("/api/media/filters")
def media_filters(media_type: str = "movie"):
    if media_type not in ("movie", "tv"):
        raise HTTPException(400, "media_type 只能是 movie 或 tv")
    result = {}
    with connect() as conn:
        for key in ("year", "genres", "countries", "languages"):
            result[key] = [
                {"value": r[0], "count": r[1]}
                for r in conn.execute(
                    f"SELECT {key}, COUNT(*) FROM media_titles WHERE media_type=? AND {key}!='' "
                    f"GROUP BY {key} ORDER BY COUNT(*) DESC LIMIT 200", (media_type,)
                ).fetchall()
            ]
        result["scraped"] = [
            {"value": str(r[0]), "count": r[1]}
            for r in conn.execute(
                "SELECT scraped, COUNT(*) FROM media_titles WHERE media_type=? GROUP BY scraped",
                (media_type,),
            ).fetchall()
        ]
    return result


@app.get("/api/media/franchises")
def media_franchises(page: int = 1, size: int = 0, sort: str = "name", order: str = "asc"):
    """系列电影海报墙：按 franchise 聚合成员电影，海报缺失时回退到成员海报。

    必须在 /api/media/{media_id} 之前注册，否则 "franchises" 会被当成整数 id。
    """
    return video_franchises.list_franchises(
        page=page, size=size, sort=sort, order=order, poster_ready=_poster_ready,
    )


@app.get("/api/media/franchises/{franchise_id}/poster")
def franchise_poster(franchise_id: int):
    """系列自身落盘的海报；文件缺失时回退到第一部成员电影的海报。"""
    with connect() as conn:
        row = conn.execute(
            "SELECT poster_path FROM movie_franchises WHERE id=?", (franchise_id,)
        ).fetchone()
        member = conn.execute(
            "SELECT id, poster_path, tmdb_id, media_type FROM media_titles "
            "WHERE franchise_id=? AND media_type IN ('movie','movie_series') "
            "ORDER BY CASE WHEN COALESCE(franchise_order, 0) > 0 THEN 0 ELSE 1 END, "
            "franchise_order, year, id LIMIT 1",
            (franchise_id,),
        ).fetchone()
    raw = row["poster_path"] if row else ""
    path = Path(raw) if raw else None
    if path and path.is_file():
        return FileResponse(path, media_type="image/jpeg", headers=IMAGE_HEADERS)
    if member:
        return media_poster(member["id"])
    return Response(content=_PLACEHOLDER_PNG, media_type="image/png", headers=IMAGE_HEADERS)


@app.post("/api/media/{media_id}/kind")
def media_kind(media_id: int, body: dict):
    """在 movie / movie_series 之间切换电影归类（媒体库 media_titles 侧）。"""
    try:
        return video_franchises.set_media_kind(media_id, (body or {}).get("kind"))
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/movies")
def movies(source_id: int | None = None, q: str = "", year: str = "", scraped: str = "",
           locked: str = "", page: int = 1, size: int = 50, sort: str = "title", order: str = "asc"):
    return _media_list("movie", source_id, q, year, scraped, locked, page, size, sort, order)


@app.get("/api/tv/shows")
def tv_shows(source_id: int | None = None, q: str = "", year: str = "", scraped: str = "",
             locked: str = "", page: int = 1, size: int = 50, sort: str = "title", order: str = "asc"):
    return _media_list("tv", source_id, q, year, scraped, locked, page, size, sort, order)


def _season_rows_with_counts(conn, show_id):
    """季列表：集数必须以 tv_episodes 实际行数为准。

    不能写 `SELECT ts.*, (...) AS episode_count`——ts.* 已含 episode_count，
    两个同名列转 dict 时前一个会把真实 COUNT 覆盖，导致刚迁移进来的季显示 0 集。
    """
    rows = conn.execute(
        "SELECT ts.*, (SELECT COUNT(*) FROM tv_episodes te WHERE te.season_id=ts.id) AS _ep_count "
        "FROM tv_seasons ts WHERE ts.title_id=? ORDER BY ts.season_number", (show_id,)
    ).fetchall()
    out = []
    for r in rows:
        d = row_to_dict(r)
        d["episode_count"] = int(d.pop("_ep_count", 0) or 0)
        out.append(d)
    return out


@app.get("/api/tv/shows/{show_id}/seasons")
def tv_seasons(show_id: int):
    with connect() as conn:
        return _season_rows_with_counts(conn, show_id)


@app.get("/api/tv/seasons/{season_id}/episodes")
def tv_episodes(season_id: int):
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM tv_episodes WHERE season_id=? ORDER BY episode_number, id", (season_id,)
        ).fetchall()
    return [row_to_dict(r) for r in rows]


@app.get("/api/tv/shows/{show_id}/tree")
def tv_tree(show_id: int):
    import json
    with connect() as conn:
        seasons = _season_rows_with_counts(conn, show_id)
        for season in seasons:
            season["episodes"] = [row_to_dict(r) for r in conn.execute(
                "SELECT id, title_id, season_id, season_number, episode_number, title, rel_path, "
                "resolution, format, codec, duration, scraped, has_nfo, has_subtitle "
                "FROM tv_episodes WHERE season_id=? ORDER BY episode_number, id", (season["id"],)
            ).fetchall()]
        # 把最近一次缺集检测的缺失集作为占位行并入树，让缺集在树形结构里可见。
        # 数据源为 episode_audit 快照（全库缺集检测写入），无网络开销。
        audit = conn.execute(
            "SELECT missing_json FROM episode_audit WHERE title_id=?", (show_id,)
        ).fetchone()
    if audit:
        try:
            missing = json.loads(audit["missing_json"] or "[]")
        except (ValueError, TypeError):
            missing = []
        by_season = {}
        for m in missing:
            try:
                sn, en = int(m.get("season") or 0), int(m.get("episode") or 0)
            except (ValueError, TypeError):
                continue
            if sn <= 0 or en <= 0:
                continue
            by_season.setdefault(sn, []).append({
                "id": None, "title_id": show_id, "season_id": None,
                "season_number": sn, "episode_number": en,
                "title": m.get("title") or f"第 {en} 集",
                "rel_path": "", "resolution": "", "format": "", "codec": "",
                "air_date": m.get("air_date") or "",
                "duration": 0, "scraped": 0, "has_nfo": 0, "has_subtitle": 0,
                "missing": True,
            })
        season_map = {int(s["season_number"]): s for s in seasons}
        for sn, episodes in by_season.items():
            if sn in season_map:
                season = season_map[sn]
                existing = {(e.get("season_number"), e.get("episode_number")) for e in season["episodes"]}
                for ep in episodes:
                    if (sn, ep["episode_number"]) not in existing:
                        season["episodes"].append(ep)
                season["episodes"].sort(key=lambda e: (e.get("episode_number") or 0))
                season["missing_count"] = len([e for e in season["episodes"] if e.get("missing")])
            else:
                seasons.append({
                    "id": None, "title_id": show_id, "season_number": sn,
                    "season": sn, "episode_count": 0, "missing": True,
                    "missing_count": len(episodes), "episodes": sorted(episodes, key=lambda e: e["episode_number"]),
                })
        seasons.sort(key=lambda s: (int(s.get("season_number") or 0), s.get("id") or 0))
    return seasons


def _first_existing(paths):
    for raw in paths:
        if not raw:
            continue
        try:
            path = Path(raw)
            if path.is_file():
                return path
        except (OSError, TypeError, ValueError):
            continue
    return None


def _season_poster_file(data):
    """Local season poster: DB path first, then seasonNN-poster.jpg from scraping."""
    candidates = [data.get("poster_path")]
    try:
        import video_artwork
        root, _ = video_artwork._media_root("tv", data.get("title_id"))
        if root:
            num = int(data.get("season_number") or 0)
            candidates += [
                root / f"season{num:02d}-poster.jpg",
                root / f"season{num:02d}-poster.png",
                root / f"Season{num:02d}.jpg",
            ]
    except (OSError, ImportError, TypeError, ValueError):
        pass
    return _first_existing(candidates)


def _episode_still_file(data):
    """Local episode thumb: Emby 命名（与视频同名 -thumb）优先，再退回 SxxExx 旧式，最后查 DB。"""
    sn = int(data.get("season_number") or 0)
    en = int(data.get("episode_number") or 0)
    candidates = []
    # 分集归入 Season 目录后，剧照与视频同放，先查所在目录。
    ep_path = data.get("path")
    if ep_path:
        stem = Path(ep_path).stem
        candidates += [
            Path(ep_path).parent / f"{stem}-thumb.jpg",
            Path(ep_path).parent / f"{stem}-thumb.png",
        ]
    names = (
        f"S{sn:02d}E{en:02d}-thumb.jpg",
        f"S{sn:02d}E{en:02d}-thumb.png",
        f"S{sn:02d}E{en:02d}.jpg",
    )
    if ep_path:
        candidates += [Path(ep_path).parent / name for name in names]
    candidates.append(data.get("still_path"))
    try:
        import video_artwork
        root, _ = video_artwork._media_root("tv", data.get("title_id"))
        if root:
            candidates += [root / name for name in names]
    except (OSError, ImportError, TypeError, ValueError):
        pass
    return _first_existing(candidates)


@app.get("/api/tv/seasons/{season_id}")
def tv_season_detail(season_id: int):
    """Single season with its full episode list (for the detail panel)."""
    with connect() as conn:
        row = conn.execute(
            "SELECT ts.*, mt.title AS show_title, mt.year AS show_year, mt.id AS show_id "
            "FROM tv_seasons ts JOIN media_titles mt ON mt.id=ts.title_id WHERE ts.id=?",
            (season_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404, "季不存在")
        data = row_to_dict(row)
        data["episodes"] = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM tv_episodes WHERE season_id=? ORDER BY episode_number, id",
            (season_id,),
        ).fetchall()]
    data["episode_count"] = len(data["episodes"]) or data.get("episode_count") or 0
    data["has_poster"] = bool(_season_poster_file(data))
    return data


@app.get("/api/tv/episodes/{episode_id}")
def tv_episode_detail(episode_id: int):
    """Single episode with parent show info (for the detail panel)."""
    with connect() as conn:
        row = conn.execute(
            "SELECT te.*, mt.title AS show_title, mt.year AS show_year, mt.id AS show_id, "
            "ts.title AS season_title "
            "FROM tv_episodes te JOIN media_titles mt ON mt.id=te.title_id "
            "LEFT JOIN tv_seasons ts ON ts.id=te.season_id WHERE te.id=?",
            (episode_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "分集不存在")
    data = row_to_dict(row)
    data["has_still"] = bool(_episode_still_file(data))
    return data


@app.post("/api/tv/regroup")
def tv_regroup(source_id: int | None = None, body: SourceRefIn | None = None):
    sid = body.source_id if body and body.source_id else source_id
    task_id = manager.run(
        "scan",
        lambda report, cancelled: regroup_tv_titles(sid, report),
    )
    return {"task_id": task_id}


def _lazy_stream_info(item):
    """补探单个文件的音轨/字幕轨明细并写回，返回解析后的 dict；失败返回 None。

    只在详情页打开、且该文件还没探测过时调用，成本一次 ffprobe。
    """
    from video_scanner import probe_video

    path = item.get("path") or ""
    if not path or not Path(path).exists():
        return None
    settings = get_settings()
    # 与扫描一致：网盘/网络挂载默认不探，避免整库拉取触发限流。
    if remote_fs_type(path) and str(settings.get("probe_remote") or "0") != "1":
        return None
    probe = probe_video(path)
    if not probe:
        return None
    raw = probe.get("stream_info") or "{}"
    # 顺手补全其它技术字段（时长/码率等历史上没探过的），一次 ffprobe 不浪费。
    from video_technical import TECH_FIELDS
    values = {k: probe[k] for k in TECH_FIELDS if probe.get(k)}
    if probe.get("duration"):
        values["duration"] = probe["duration"]
    values["stream_info"] = raw
    sets = ", ".join(f"{k}=?" for k in values)
    with connect() as conn:
        conn.execute(
            f"UPDATE movie_files SET {sets}, updated_at=? WHERE id=?",
            (*values.values(), now(), item.get("id")),
        )
        for key in values:
            item[key] = values[key]
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return {}


# 详情首次打开时的惰性补探：放到后台线程，避免 4K 文件 ffprobe 阻塞响应。
# 用集合去重，防止快速切换栏目反复点开同一条目时重复起线程探同一个文件。
_lazy_probe_scheduled = set()
_lazy_probe_lock = __import__("threading").Lock()


def _schedule_lazy_probe(item):
    file_id = item.get("id")
    if not file_id:
        return
    with _lazy_probe_lock:
        if file_id in _lazy_probe_scheduled:
            return
        _lazy_probe_scheduled.add(file_id)

    def worker():
        try:
            _lazy_stream_info(dict(item))
        except Exception:  # noqa: BLE001 后台补探失败不影响详情
            pass
        finally:
            with _lazy_probe_lock:
                _lazy_probe_scheduled.discard(file_id)

    __import__("threading").Thread(target=worker, daemon=True,
                                   name=f"lazy-probe-{file_id}").start()


@app.get("/api/media/{media_id}")
def media_detail(media_id: int):
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
        if not row:
            raise HTTPException(404, "影视条目不存在")
        data = row_to_dict(row)
        data["files"] = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM movie_files WHERE title_id=? ORDER BY id", (media_id,)
        ).fetchall()]
        data["seasons"] = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM tv_seasons WHERE title_id=? ORDER BY season_number", (media_id,)
        ).fetchall()]
        data["episodes"] = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM tv_episodes WHERE title_id=? ORDER BY season_number, episode_number, id",
            (media_id,),
        ).fetchall()]
    # 逐文件挂上本地/内嵌字幕信息：同目录只扫一次，避免整部剧重复 listdir。
    dir_cache = {}
    for group in ("files", "episodes"):
        for item in data[group]:
            item["subtitles"] = _sidecar_subtitles(item.get("path") or "", dir_cache)

    # 音轨/字幕轨明细：库里存 JSON 字符串，这里解析成结构；stream_probed 标记是否
    # 已探测过（"{}" 也算已探测，表示文件里既无音轨也无字幕轨）。
    for group in ("files", "episodes"):
        for item in data[group]:
            raw = item.get("stream_info") or ""
            try:
                parsed_info = json.loads(raw) if raw else {}
            except (ValueError, TypeError):
                parsed_info = {}
            item["stream_info"] = parsed_info
            item["stream_probed"] = bool(raw)

    # 电影首次打开未探测过的文件：交给后台线程补探并写库，详情接口立即返回。
    # 4K 文件单次 ffprobe 可达数秒，同步探会明显卡住详情；后台探完下次打开即为完整信息。
    if data.get("media_type") == "movie":
        pending = [f for f in data["files"]
                   if not f.get("stream_probed") or not f.get("duration")]
        if pending:
            _schedule_lazy_probe(pending[0])
    with connect() as conn:
        data["images"] = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM media_images WHERE owner_type='title' AND owner_id=?", (media_id,)
        ).fetchall()]
        data["credits"] = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM media_credits WHERE owner_type='title' AND owner_id=? ORDER BY order_index",
            (media_id,),
        ).fetchall()]
    data["has_poster"] = _poster_ready(data)
    return data


# 字幕识别统一交给 subtitle_lang：文件名后缀 + 文件正文字符集。
from subtitle_lang import SUBTITLE_EXT as _SUB_EXT, detect as _detect_sub_lang  # noqa: E402


_EP_TOKEN = re.compile(r"[Ss](\d{1,3})[\s._-]*[Ee](\d{1,4})")
# 动画字幕常用「[01]」裸集号，与视频文件名前缀完全不同（不同压制组），
# 必须能按集号配对，否则《碧蓝之海》这类外挂字幕一律匹配不到。
_BARE_EP = re.compile(r"[\[\(]\s*0*(\d{1,4})(?:v\d+)?\s*[\]\)]")
_EP_ONLY = re.compile(r"(?:^|[\s._\-])(?:EP|Episode|第)\s*0*(\d{1,4})(?:集)?(?=$|[\s._\-\]])", re.I)
# 文件名里的分辨率/年份不能当集号
_EP_SKIP = {0, 480, 576, 720, 1080, 1440, 2160, 4320}


def _ep_token(name):
    """从文件名提取 (季, 集)，用于让字幕与视频按集号配对。"""
    match = _EP_TOKEN.search(name or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def _bare_episode(name):
    """提取 [01] / EP01 / 第01集 这类没有季号的集号。"""
    text = name or ""
    for pattern in (_BARE_EP, _EP_ONLY):
        for match in pattern.finditer(text):
            value = int(match.group(1))
            if value in _EP_SKIP or 1900 <= value <= 2099:
                continue
            return value
    return None


def _subtitle_entries(folder, cache=None):
    """收集目录及子目录（外挂字幕/subs/字幕等）里的字幕文件。

    视频与字幕经常被分在不同压制组的目录或专门的「外挂字幕」子目录，
    因此向下递归两层；缓存按顶层目录去重，避免整部剧重复 listdir。
    """
    cache = cache if cache is not None else {}
    key = str(folder)
    if key in cache:
        return cache[key]
    entries = []

    def walk(base, depth):
        try:
            children = list(base.iterdir())
        except OSError:
            return
        for child in children:
            if child.name.startswith("."):
                continue
            if child.is_dir():
                if depth < 2 and child.name.lower() not in ("extras", "specials", "封面", "海报"):
                    walk(child, depth + 1)
            elif child.is_file() and child.suffix.lower() in _SUB_EXT:
                entries.append(child)

    walk(folder, 0)
    cache[key] = entries
    return entries


def _subtitle_belongs(video, sub, video_ep, video_bare, video_stem):
    """判定字幕是否属于该视频：SxxExx > 裸集号 > 同名前缀。"""
    sub_low = sub.stem.lower()
    sub_ep = _ep_token(sub_low)
    sub_bare = _bare_episode(sub_low)
    if video_ep and sub_ep:
        return sub_ep == video_ep
    if video_bare and sub_bare:
        return sub_bare == video_bare
    if video_stem and (sub_low.startswith(video_stem) or video_stem.startswith(sub_low)):
        return True
    if video_ep or sub_ep or video_bare or sub_bare:
        return False
    return False


def _sidecar_subtitles(path_str, cache=None, entry_cache=None):
    """列出与视频对应的外挂字幕：语言、格式、是否强制/听障。"""
    if not path_str:
        return []
    video = Path(path_str)
    folder = video.parent
    cache = cache if cache is not None else {}
    entries = _subtitle_entries(folder, cache)
    stem = video.stem.lower()
    video_ep = _ep_token(stem)
    video_bare = _bare_episode(stem)
    out = []
    for sub in entries:
        if not _subtitle_belongs(video, sub, video_ep, video_bare, stem):
            continue
        low = sub.stem.lower()
        out.append({
            "file": sub.name,
            "path": str(sub),
            "format": sub.suffix.lower().lstrip("."),
            "language": _detect_sub_lang(sub) or "未知",
            "forced": bool(re.search(r"forced|强制", low)),
            "sdh": bool(re.search(r"sdh|听障", low)),
        })
    return out


# 1x1 transparent PNG — returned instead of 404 so <img> requests never
# surface as "resource failed to load" in the browser console.
_PLACEHOLDER_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6360000000020001e221bc330000000049454e44ae426082"
)

# 图片随刮削/重命名变化，禁用浏览器强缓存：每次请求重新校验，
# 前端还会用 ?v=<版本号> 主动换 URL，避免旧海报/剧照残留。
IMAGE_HEADERS = {"Cache-Control": "no-cache, max-age=0"}


def _cached_poster_url(title):
    """从本地 provider 缓存取海报直链（只读、不联网）。

    远程/云盘条目无法把海报写进媒体目录，DB 的 poster_path 因此为空；
    但条目已经刮削过，TMDB 详情缓存在本地。列表和详情可以据此走
    /api/image-proxy 显示远端海报，而不必重新联网刮削或写远端文件。
    """
    if not title:
        return ""
    tmdb_id = str(title.get("tmdb_id") or "").strip()
    if not tmdb_id:
        return ""
    kind = "movie" if title.get("media_type") == "movie" else "tv"
    try:
        from video_providers.cache import CACHE_DIR
        candidates = sorted(CACHE_DIR.glob(f"tmdb_{kind}_{tmdb_id}_*.json"), reverse=True)
        for path in candidates:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                data = payload.get("data") or payload
                url = data.get("poster_url") or ""
                if not url and data.get("poster_path"):
                    raw = str(data["poster_path"])
                    url = (raw if raw.startswith("http")
                           else "https://image.tmdb.org/t/p/w780/" + raw.lstrip("/"))
                if url and "image.tmdb.org" in url:
                    return url
            except (OSError, ValueError, TypeError):
                continue
    except Exception:  # noqa: BLE001 缓存不可读时静默回退到占位图
        pass
    return ""


def _poster_ready(title):
    """条目是否有可显示的海报：本地已落盘，或能从本地缓存拿到远端直链。"""
    raw = (title or {}).get("poster_path")
    if raw:
        try:
            if Path(raw).is_file():
                return True
        except (OSError, TypeError):
            pass
    return bool(_cached_poster_url(title))


@app.get("/api/media/{media_id}/poster")
def media_poster(media_id: int):
    """Serve the poster for list/thumbnail display.

    优先本地文件；云盘/远程条目本地写不进海报时，回退到已缓存的 TMDB
    海报直链并走 /api/image-proxy，避免「刮削过却显示不出图片」。
    """
    try:
        with connect() as conn:
            row = conn.execute(
                "SELECT * FROM media_titles WHERE id=?", (media_id,)
            ).fetchone()
        data = row_to_dict(row) if row else {}
        path = Path(data["poster_path"]) if data.get("poster_path") else None
        if path and path.is_file():
            return FileResponse(path, media_type="image/jpeg", headers=IMAGE_HEADERS)
        url = _cached_poster_url(data)
        if url:
            return RedirectResponse(
                f"/api/image-proxy?url={urllib.parse.quote(url, safe='')}"
            )
    except (sqlite3.Error, OSError):
        # Transient DB/IO contention must not surface as a broken <img>.
        pass
    return Response(content=_PLACEHOLDER_PNG, media_type="image/png", headers=IMAGE_HEADERS)


@app.post("/api/media/{media_id}/open-folder")
def media_open_folder(media_id: int):
    """用系统文件管理器打开该条目第一个文件所在的目录。"""
    with connect() as conn:
        row = conn.execute(
            "SELECT media_type FROM media_titles WHERE id=?", (media_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "影视条目不存在")
        if row["media_type"] == "movie":
            frow = conn.execute(
                "SELECT path FROM movie_files WHERE title_id=? ORDER BY id LIMIT 1",
                (media_id,),
            ).fetchone()
        else:
            frow = conn.execute(
                "SELECT path FROM tv_episodes WHERE title_id=? "
                "ORDER BY season_number, episode_number, id LIMIT 1",
                (media_id,),
            ).fetchone()
        roots = [r["path"] for r in conn.execute("SELECT path FROM sources").fetchall()]
    if not frow or not frow["path"]:
        raise HTTPException(400, "该条目没有可用的文件路径")
    # 用刮削侧同一套规则定位剧集/电影根目录（跨过 Season NN 与网盘分区目录），
    # 否则「打开节目所在目录」会落进 Specials / Season 01 这种季子目录。
    import video_artwork
    root, _sample = video_artwork._media_root(row["media_type"], media_id)
    folder = Path(root) if root else Path(frow["path"]).parent
    if not folder.is_dir():
        folder = Path(frow["path"]).parent
    try:
        import system_open
        system_open.open_in_file_manager(folder, roots)
    except Exception as exc:  # noqa: BLE001 系统差异统一转成可读错误
        raise HTTPException(500, f"打开目录失败：{exc}")
    return {"ok": True, "path": str(folder)}


@app.get("/api/media/credits/{credit_id}/photo")
def credit_photo(credit_id: int):
    """演员/导演头像：本地已下载的走文件，TMDB 相对路径走图片代理。"""
    try:
        with connect() as conn:
            row = conn.execute(
                "SELECT profile_path FROM media_credits WHERE id=?", (credit_id,)
            ).fetchone()
        raw = str((row["profile_path"] if row else "") or "")
        if raw.startswith("http://") or raw.startswith("https://"):
            return RedirectResponse(f"/api/image-proxy?url={urllib.parse.quote(raw, safe='')}")
        if raw:
            local = Path(raw)
            if local.is_absolute() and local.is_file():
                # 只允许读取应用数据目录或已登记资源目录里的头像文件
                allowed = [DATA_DIR.resolve()]
                with connect() as conn:
                    allowed += [Path(r["path"]).resolve() for r in conn.execute("SELECT path FROM sources")]
                try:
                    resolved = local.resolve()
                    if any(resolved == root or root in resolved.parents for root in allowed):
                        return FileResponse(local, media_type="image/jpeg", headers=IMAGE_HEADERS)
                except (OSError, ValueError):
                    pass
            elif not local.is_absolute():
                url = "https://image.tmdb.org/t/p/w185/" + raw.lstrip("/")
                return RedirectResponse(f"/api/image-proxy?url={urllib.parse.quote(url, safe='')}")
    except (sqlite3.Error, OSError):
        pass
    return Response(content=_PLACEHOLDER_PNG, media_type="image/png", headers=IMAGE_HEADERS)


@app.get("/api/media/{media_id}/image/{image_id}")
def media_image(media_id: int, image_id: int):
    """Serve a locally stored artwork file (fanart / thumbnails) by image id."""
    try:
        with connect() as conn:
            row = conn.execute(
                "SELECT local_path, source_url FROM media_images WHERE id=? AND owner_id=?",
                (image_id, media_id),
            ).fetchone()
        if row and row["local_path"]:
            path = Path(row["local_path"])
            if path.is_file():
                return FileResponse(path, headers=IMAGE_HEADERS)
    except (sqlite3.Error, OSError):
        pass
    return Response(content=_PLACEHOLDER_PNG, media_type="image/png", headers=IMAGE_HEADERS)


@app.get("/api/tv/seasons/{season_id}/poster")
def tv_season_poster(season_id: int):
    """Season poster from the DB path or the seasonNN-poster.jpg written by scraping."""
    try:
        with connect() as conn:
            row = conn.execute("SELECT * FROM tv_seasons WHERE id=?", (season_id,)).fetchone()
        if row:
            path = _season_poster_file(row_to_dict(row))
            if path:
                return FileResponse(path, headers=IMAGE_HEADERS)
    except (sqlite3.Error, OSError, ValueError):
        pass
    return Response(content=_PLACEHOLDER_PNG, media_type="image/png", headers=IMAGE_HEADERS)


@app.get("/api/tv/episodes/{episode_id}/still")
def tv_episode_still(episode_id: int):
    """Episode still：优先 {视频文件名}-thumb.jpg（Emby 规则），再退回 SxxExx 旧式与 DB 路径。"""
    try:
        with connect() as conn:
            row = conn.execute("SELECT * FROM tv_episodes WHERE id=?", (episode_id,)).fetchone()
        if row:
            path = _episode_still_file(row_to_dict(row))
            if path:
                return FileResponse(path, headers=IMAGE_HEADERS)
    except (sqlite3.Error, OSError, ValueError):
        pass
    return Response(content=_PLACEHOLDER_PNG, media_type="image/png", headers=IMAGE_HEADERS)


@app.get("/api/media/{media_id}/technical")
def media_technical(media_id: int):
    with connect() as conn:
        files = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM movie_files WHERE title_id=? ORDER BY id", (media_id,)
        ).fetchall()]
        episodes = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM tv_episodes WHERE title_id=? ORDER BY season_number, episode_number, id",
            (media_id,),
        ).fetchall()]
    return {"files": files, "episodes": episodes}


# ---- 影视刮削（M2-2：搜索候选与详情差异，均不写库）----
class VideoSearchIn(BaseModel):
    media_id: int
    query: str = ""
    provider: str = ""
    limit: int = 20


class VideoDetailIn(BaseModel):
    media_id: int
    provider: str
    external_id: str


class VideoApplyIn(BaseModel):
    media_id: int
    provider: str = ""
    external_id: str = ""
    incoming: dict = {}
    detail: dict = {}
    selected_fields: list | None = None
    force_fields: list = []
    images: dict = {}
    query: str = ""
    score: float = 0
    download_images: bool | None = None
    generate_nfo: bool | None = None
    overwrite_artwork: bool | None = None  # 手动刮削默认覆盖已有海报（None 视为 True）
    as_task: bool = False  # True = 后台任务，返回 task_id 供右下角进度浮层跟踪
    fetch_detail: bool = False  # True = 后端在任务内自行取详情并全量写入；前端选完候选即可确定，不必等详情加载
    auto_organize: bool = True  # 整理目录里单条刮削/人工比对传 False：只写元数据，文件留到批量整理再迁移


class VideoEditIn(BaseModel):
    updates: dict = {}


class VideoBatchEditIn(BaseModel):
    ids: list[int] = []
    updates: dict = {}


class TvCompareIn(BaseModel):
    media_id: int
    provider: str = "tmdb"
    external_id: str = ""
    refresh: bool = False


class TvCompareApplyIn(BaseModel):
    media_id: int
    mappings: list = []


class EpisodeMappingIn(BaseModel):
    items: list = []


@app.post("/api/scrape/video/search")
def video_search(body: VideoSearchIn):
    try:
        import video_scrape
        return video_scrape.search_media(
            body.media_id, query=body.query,
            provider_name=body.provider or None, limit=body.limit,
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"搜索失败：{exc}")


@app.post("/api/scrape/video/detail")
def video_detail(body: VideoDetailIn):
    try:
        import video_scrape
        return video_scrape.media_detail_diff(
            body.media_id, body.provider, body.external_id
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"获取详情失败：{exc}")


def _auto_organize_after_scrape(media_id):
    """刮削写入完成后按设置自动整理（只改名/归位，删除项留给人工确认）。"""
    if not media_id:
        return {"ok": True, "applied": 0, "skipped": True, "deferred_deletes": 0,
                "message": "未开启自动整理", "errors": []}
    try:
        import video_naming
        return video_naming.auto_organize(media_id)
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
            raise
        return {
            "ok": False, "applied": 0, "deferred_deletes": 0,
            "message": f"自动整理失败：{type(exc).__name__}",
            "errors": [str(exc)],
        }


def _organize_suffix(organize):
    """把自动整理结果压成一句提示后缀。"""
    if not organize or organize.get("skipped"):
        return ""
    if organize.get("applied"):
        return f"；已自动整理 {organize['applied']} 项"
    if organize.get("deferred_deletes"):
        return f"；另有 {organize['deferred_deletes']} 项待确认删除"
    if organize.get("errors"):
        return "；自动整理未完成（可手动检查命名）"
    return ""


@app.post("/api/scrape/video/apply")
def video_apply(body: VideoApplyIn):
    try:
        import video_write
        options = {
            "provider": body.provider,
            "external_id": body.external_id,
            "selected_fields": body.selected_fields,
            "force_fields": body.force_fields,
            "images": body.images,
            "query": body.query,
            "score": body.score,
            # 手动刮削默认覆盖已有海报/背景图：用户点「重新刮削」就是为了让
            # 磁盘上那张错的图被换掉；后台自动刮削仍按设置里的 overwrite_artwork 走。
            "overwrite_artwork": True if body.overwrite_artwork is None else body.overwrite_artwork,
            # 手动刮削即「重新刮削」，主题曲也一并重取。
            "overwrite_themes": True,
        }
        if body.download_images is not None:
            options["download_images"] = body.download_images
        if body.generate_nfo is not None:
            options["generate_nfo"] = body.generate_nfo
        if body.as_task:
            # 手动刮削也走任务队列：弹窗可立即关闭，进度由右下角浮层展示。
            def worker(report, cancelled):
                def progress(**kwargs):
                    if not cancelled():
                        report(**kwargs)

                if cancelled():
                    return {"done": 0, "message": "已取消"}
                incoming, detail = body.incoming, body.detail or None
                # 前端选中候选后立即确定，不等待详情加载完成：详情改为在后台任务内获取。
                # 全量写入：selected_fields=None（写全部字段）、images={}（下全部图片）、
                # force_fields 取锁定字段，行为与默认「刮削所有内容」一致。
                if body.fetch_detail or not (incoming or detail):
                    import video_scrape
                    report(done=0, message="正在后台获取影片详情…")
                    diff = video_scrape.media_detail_diff(
                        body.media_id, body.provider, body.external_id)
                    incoming, detail = diff["incoming"], diff["detail"]
                    options["selected_fields"] = None
                    options["images"] = {}
                    options["force_fields"] = diff.get("locked_fields") or []
                result = video_write.apply_scrape(
                    body.media_id, incoming, detail,
                    {**options, "progress": progress},
                )
                fields_n = len(result.get("fields_written") or [])
                credits_n = result.get("credits_written") or 0
                images_n = len((result.get("artwork") or {}).get("written") or [])
                message = (
                    f"刮削完成：{fields_n} 个字段、{credits_n} 位演职员、{images_n} 张图片"
                )
                organize = (_auto_organize_after_scrape(body.media_id)
                            if body.auto_organize else
                            {"ok": True, "applied": 0, "skipped": True,
                             "deferred_deletes": 0, "errors": [], "message": "已跳过自动整理"})
                message += _organize_suffix(organize)
                report(done=4, message=message)
                return {"done": 4, "message": message,
                        "results": {**result, "organize": organize}}

            return {"task_id": manager.run("scrape_video_apply", worker, total=4)}
        incoming, detail = body.incoming, body.detail or None
        if body.fetch_detail or not (incoming or detail):
            import video_scrape
            diff = video_scrape.media_detail_diff(
                body.media_id, body.provider, body.external_id)
            incoming, detail = diff["incoming"], diff["detail"]
            options["selected_fields"] = None
            options["images"] = {}
            options["force_fields"] = diff.get("locked_fields") or []
        result = video_write.apply_scrape(body.media_id, incoming, detail, options)
        organize = (_auto_organize_after_scrape(body.media_id) if body.auto_organize
                    else {"ok": True, "applied": 0, "skipped": True,
                          "deferred_deletes": 0, "errors": [], "message": "已跳过自动整理"})
        if isinstance(result, dict):
            result = {**result, "organize": organize}
        return result
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"写入失败：{exc}")


@app.post("/api/scrape/tv/compare")
def tv_compare(body: TvCompareIn):
    """Compare local episode files against the provider's episode list.

    搜索页只需要「有无缺集」这个结论，因此把完整比较结果按指纹缓存进 SQLite；
    只有媒体元数据、分集文件或数据源扫描时间变化时才重算。刷新按钮走
    ``refresh=true``，会先增量重扫本剧目录再覆盖缓存。
    """
    with connect() as conn:
        row = conn.execute(
            "SELECT mt.*, s.last_scan_at, "
            " (SELECT MAX(updated_at) FROM tv_episodes WHERE title_id=mt.id) AS ep_updated, "
            " (SELECT COUNT(*) FROM tv_episodes WHERE title_id=mt.id) AS ep_count "
            "FROM media_titles mt JOIN sources s ON s.id=mt.source_id "
            "WHERE mt.id=?", (body.media_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "影视条目不存在")
        fingerprint = "|".join(str(row[k] or "") for k in (
            "updated_at", "last_scan_at", "tmdb_id", "episode_order",
            "episode_count", "ep_updated", "ep_count",
        ))
        if not body.refresh:
            hit = conn.execute(
                "SELECT result_json FROM media_tv_compare_cache "
                "WHERE media_id=? AND fingerprint=?", (body.media_id, fingerprint)
            ).fetchone()
            if hit:
                try:
                    return json.loads(hit["result_json"])
                except (ValueError, TypeError):
                    pass

    try:
        import video_scrape
        # refresh 时先增量重扫该剧目录：补录的某一季若还没入库，比较会误报为缺集。
        refreshed = None
        if body.refresh:
            try:
                from video_scanner import refresh_title_episodes
                refreshed = refresh_title_episodes(body.media_id)
            except Exception:
                refreshed = None  # 重扫失败不阻断比较，仍用现有索引
        result = video_scrape.tv_compare(
            body.media_id, body.provider or "tmdb", body.external_id
        )
        if refreshed is not None:
            result["refreshed"] = refreshed
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"剧集比较失败：{exc}")

    try:
        payload = json.dumps(result, ensure_ascii=False, default=str)
        with connect() as conn:
            conn.execute(
                "INSERT INTO media_tv_compare_cache(media_id,fingerprint,result_json,updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(media_id) DO UPDATE SET "
                "fingerprint=excluded.fingerprint, result_json=excluded.result_json, "
                "updated_at=excluded.updated_at",
                (body.media_id, fingerprint, payload, now()),
            )
    except Exception:  # noqa: BLE001 缓存失败不影响本次比较结果
        pass
    return result


@app.get("/api/media/{media_id}/episode-mapping")
def episode_mapping_list(
    media_id: int, provider: str = "tmdb", external_id: str = ""
):
    """TMDB 分集 ↔ 本地分集映射，含置信度、证据与人工确认状态。"""
    try:
        import video_scrape
        return video_scrape.tv_mapping_report(media_id, provider, external_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"映射报告失败：{exc}")


@app.post("/api/media/{media_id}/episode-mapping")
def episode_mapping_save(media_id: int, body: EpisodeMappingIn):
    """保存用户对映射的确认/否决；status=auto 表示清除人工覆盖。

    body.items 每项：tmdb_season, tmdb_episode, local_season, local_episode,
    status(confirmed|rejected|auto), confidence, evidence。
    """
    saved = 0
    with connect() as conn:
        for item in body.items or []:
            try:
                ts, te = int(item.get("tmdb_season")), int(item.get("tmdb_episode"))
            except (TypeError, ValueError):
                continue
            if not ts or not te:
                continue
            status = str(item.get("status") or "confirmed")
            if status not in ("auto", "confirmed", "rejected"):
                status = "confirmed"
            if status == "auto":
                conn.execute(
                    "DELETE FROM episode_mapping_overrides "
                    "WHERE media_id=? AND tmdb_season=? AND tmdb_episode=?",
                    (media_id, ts, te),
                )
            else:
                conn.execute(
                    "INSERT INTO episode_mapping_overrides("
                    "media_id,tmdb_season,tmdb_episode,local_season,local_episode,"
                    "status,confidence,evidence,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(media_id,tmdb_season,tmdb_episode) DO UPDATE SET "
                    "local_season=excluded.local_season,local_episode=excluded.local_episode,"
                    "status=excluded.status,confidence=excluded.confidence,"
                    "evidence=excluded.evidence,updated_at=excluded.updated_at",
                    (media_id, ts, te, item.get("local_season"), item.get("local_episode"),
                     status, float(item.get("confidence") or 0),
                     str(item.get("evidence") or ""), now()),
                )
            saved += 1
    return {"saved": saved, "media_id": media_id}


@app.post("/api/scrape/tv/compare/apply")
def tv_compare_apply(body: TvCompareApplyIn):
    """Write confirmed 季/集 mappings back to local episodes."""
    try:
        import tv_compare_write
        result = tv_compare_write.apply_compare(body.media_id, body.mappings)
        # 季集映射写完后，文件名里的 SxxExx 往往也需要跟着改，按设置一并整理
        organize = _auto_organize_after_scrape(body.media_id)
        if isinstance(result, dict):
            result = {**result, "organize": organize}
            if organize.get("applied"):
                result["message"] = (result.get("message") or "") + \
                    f"；已自动整理 {organize['applied']} 项"
        return result
    except Exception as exc:
        raise HTTPException(500, f"写入剧集映射失败：{exc}")


@app.put("/api/media/{media_id}")
def video_edit(media_id: int, body: VideoEditIn):
    try:
        import video_write
        return video_write.edit_media(media_id, body.updates)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"编辑失败：{exc}")


@app.put("/api/media/{media_id}/lock")
def media_lock_toggle(media_id: int, body: dict):
    """条目级加锁/解锁；加锁需要当前满足完整性条件，解锁写 lock_reason='手动解锁'。"""
    import media_lock
    try:
        return media_lock.set_lock(
            media_id, bool(body.get("locked")), bool(body.get("force")))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/maintenance/locks/refresh")
def maintenance_locks_refresh(body: dict):
    """后台全量/按源复检加锁状态（只评估 scraped=1 的条目）。"""
    import media_lock
    source_id = body.get("source_id")
    force = bool(body.get("force"))
    task_id = manager.run(
        "locks_refresh",
        lambda report, cancelled: media_lock.refresh_locks(
            int(source_id) if source_id else None, force=force),
    )
    return {"task_id": task_id}


@app.post("/api/media/batch-edit")
def video_batch_edit(body: VideoBatchEditIn):
    """Write the same field values to several movie/tv titles at once."""
    ids = [int(i) for i in (body.ids or []) if i is not None]
    updates = {k: v for k, v in (body.updates or {}).items()}
    if not ids:
        raise HTTPException(400, "请先选择要编辑的条目")
    if not updates:
        raise HTTPException(400, "没有需要写入的字段")
    import video_write
    updated = []
    failed = []
    for media_id in ids:
        try:
            res = video_write.edit_media(media_id, updates)
            updated.append(media_id)
        except Exception as exc:  # keep going, report per-item failure
            failed.append({"id": media_id, "error": str(exc)[:160]})
    return {
        "ok": bool(updated),
        "requested": len(ids),
        "updated": len(updated),
        "updated_ids": updated,
        "failed": failed,
        "fields": sorted(updates.keys()),
    }


class VideoAutoIn(BaseModel):
    media_type: str = ""
    ids: list[int] = []  # 非空 = 只刮削选中条目（含已刮削的，按需重刮）
    min_score: float = 0  # 0 = use settings.video_match_threshold
    download_images: bool = True
    generate_nfo: bool = True
    organize: str = ""  # '1' = 整理后强制按 Emby 规则改名归位（不受设置开关限制）
    organize_existing: str = ""  # '1' = 已刮削条目也纳入，只整理不重刮


@app.get("/api/video/providers/config")
def video_providers_config():
    """Provider availability + masked config status (no secrets)."""
    import video_providers as vp
    s = get_settings()
    return {
        "providers": vp.list_providers(),
        "available": [p for p in ("tmdb", "imdb", "mock")],
        "tmdb_configured": bool((s.get("tmdb_api_key") or "").strip()),
        "omdb_configured": bool((s.get("omdb_api_key") or "").strip()),
        "active": "tmdb" if (s.get("tmdb_api_key") or "").strip() else "mock",
        "language": s.get("tmdb_language", "zh-CN"),
        "region": s.get("tmdb_region", "CN"),
        "order": s.get("video_provider_order", "tmdb,imdb"),
        "generate_nfo": s.get("generate_nfo", "1"),
    }


@app.post("/api/scrape/video/auto")
def video_auto_scrape(body: VideoAutoIn = VideoAutoIn()):
    import video_auto
    options = {
        "ids": [int(i) for i in (body.ids or [])],
        "min_score": body.min_score,
        "download_images": body.download_images,
        "generate_nfo": body.generate_nfo,
        "organize": body.organize,
        "organize_existing": body.organize_existing,
    }
    media_type = body.media_type if body.media_type in ("movie", "tv") else None
    task_id = manager.run(
        "scrape_video",
        lambda report, cancelled: video_auto.auto_scrape_video(
            media_type, options, report, cancelled
        ),
    )
    return {"task_id": task_id}


@app.get("/api/video/episode-audit")
@app.get("/api/tv/episode-audit")
def episode_audit_latest():
    """P2-1：全库缺集总览（最近一次快照，离线时仍可查看）。"""
    import video_audit
    return video_audit.latest()


@app.post("/api/video/episode-audit")
def episode_audit_run():
    """启动全库缺集检测后台任务；TMDB 并发限制在 video_audit.MAX_WORKERS。"""
    import video_audit
    return {"task_id": manager.run(
        "episode_audit",
        lambda report, cancelled: video_audit.audit_tv_episodes(report, cancelled),
    )}


class MediaArtworkIn(BaseModel):
    kind: str  # cast=演员照片 / art=海报、艺术图、季海报与剧照


class MediaDeleteIn(BaseModel):
    confirm: str = ""
    force: bool = False


class MediaRefreshBatchIn(BaseModel):
    ids: list[int]


class OpenPathIn(BaseModel):
    path: str


def _open_registered_file_folder(raw_path, roots):
    """打开某个已入库文件所在目录；路径必须在媒体库表中存在。"""
    raw = (raw_path or "").strip()
    if not raw:
        raise HTTPException(400, "缺少文件路径")
    with connect() as conn:
        actual = None
        for table in ("movie_files", "tv_episodes", "tracks"):
            row = conn.execute(
                f"SELECT path FROM {table} WHERE path=? OR rel_path=? LIMIT 1",
                (raw, raw),
            ).fetchone()
            if row and row["path"]:
                actual = row["path"]
                break
    if not actual:
        raise HTTPException(404, "该路径不在媒体库中")
    folder = Path(actual).parent
    if not folder.is_dir():
        raise HTTPException(400, "目录不存在")
    try:
        import system_open
        system_open.open_in_file_manager(folder, roots)
    except Exception as exc:  # noqa: BLE001 系统差异统一转成可读错误
        raise HTTPException(500, f"打开目录失败：{exc}")
    return {"ok": True, "path": str(folder)}


@app.post("/api/media/open-path")
def media_open_path(body: OpenPathIn):
    """按详情里的文件路径打开其所在目录。"""
    with connect() as conn:
        roots = [r["path"] for r in conn.execute("SELECT path FROM sources").fetchall()]
    return _open_registered_file_folder(body.path, roots)


@app.post("/api/media/{media_id}/open-file-folder")
def media_open_file_folder(media_id: int):
    """打开该条目第一个视频文件所在目录（与详情路径点击行为一致）。"""
    with connect() as conn:
        title = conn.execute(
            "SELECT media_type FROM media_titles WHERE id=?", (media_id,)
        ).fetchone()
        if not title:
            raise HTTPException(404, "影视条目不存在")
        table = "movie_files" if title["media_type"] == "movie" else "tv_episodes"
        frow = conn.execute(
            f"SELECT path FROM {table} WHERE title_id=? ORDER BY id LIMIT 1",
            (media_id,),
        ).fetchone()
        roots = [r["path"] for r in conn.execute("SELECT path FROM sources").fetchall()]
    if not frow or not frow["path"]:
        raise HTTPException(400, "该条目没有可用的文件路径")
    return _open_registered_file_folder(frow["path"], roots)


@app.post("/api/media/refresh-batch")
def media_refresh_batch(body: MediaRefreshBatchIn):
    """批量刷新选中的影视条目：一个后台任务内逐条更新目录与技术信息。"""
    import media_actions

    ids = list(dict.fromkeys(int(i) for i in body.ids if int(i) > 0))
    if not ids:
        raise HTTPException(400, "请至少选择一个影视条目")
    if len(ids) > 200:
        raise HTTPException(400, "单次最多更新 200 个条目")

    def worker(report, cancelled):
        errors = []
        for index, media_id in enumerate(ids, 1):
            if cancelled and cancelled():
                break
            try:
                media_actions.refresh_title(media_id, None, cancelled)
            except Exception as exc:  # noqa: BLE001 单条失败不影响其余条目
                errors.append(f"条目 {media_id}：{exc}")
            report(done=index, message=f"已更新 {index}/{len(ids)} 个条目")
        message = f"已更新 {len(ids)} 个条目"
        if errors:
            message += f"，{len(errors)} 个失败"
        return {"message": message, "done": len(ids), "errors": errors, "result": ids}

    return {"task_id": manager.run("media_refresh", worker, total=len(ids))}


@app.post("/api/media/{media_id}/refresh")
def media_refresh(media_id: int):
    """单条刷新：重新读取当前目录并按 ffprobe 回填技术信息。"""
    import media_actions
    task_id = manager.run(
        "media_refresh",
        lambda report, cancelled: media_actions.refresh_title(media_id, report, cancelled),
    )
    return {"task_id": task_id}


@app.post("/api/media/{media_id}/artwork/fill")
def media_artwork_fill(media_id: int, body: MediaArtworkIn):
    """按条目已确认的刮削源补齐演员照片或艺术图。"""
    import media_actions
    if body.kind not in ("cast", "art"):
        raise HTTPException(400, "kind 只能是 cast 或 art")
    task_id = manager.run(
        "media_artwork",
        lambda report, cancelled: media_actions.fill_artwork(media_id, body.kind, report, cancelled),
    )
    return {"task_id": task_id}


@app.post("/api/media/{media_id}/delete-files")
def media_delete_files(media_id: int, body: MediaDeleteIn):
    """删除单个影视条目：后台移入废纸篓并清理索引，需显式输入「删除」。"""
    import media_actions
    if body.confirm != "删除":
        raise HTTPException(400, "请输入「删除」确认")
    with connect() as conn:
        locked = conn.execute(
            "SELECT locked FROM media_titles WHERE id=?", (media_id,)).fetchone()
    if locked and locked["locked"] and not body.force:
        raise HTTPException(400, "该条目已锁定，删除前需先解锁或显式 force=true")
    task_id = manager.run(
        "delete",
        lambda report, cancelled: media_actions.delete_title_media(
            media_id, body.confirm, report, cancelled),
    )
    return {"task_id": task_id}


@app.get("/api/video/technical/coverage")
def video_technical_coverage():
    """技术字段覆盖率：ffprobe 可用性 + 8 个技术列填充情况 + 完整文件数。"""
    import video_technical
    return video_technical.coverage()


@app.post("/api/video/technical/backfill")
def video_technical_backfill(limit: int = 0):
    """用 ffprobe 重扫库内文件，只回填技术字段（不动标题与刮削状态）。"""
    import video_technical
    task_id = manager.run(
        "technical_backfill",
        lambda report, cancelled: video_technical.backfill(report, cancelled, limit),
    )
    return {"task_id": task_id}


@app.get("/api/image-proxy")
def image_proxy(url: str = ""):
    """TMDB 图片走后端中转（可带刮削代理）。

    客户端（平板浏览器/内嵌 webview）直连 image.tmdb.org 失败时会弹
    「资源加载失败」之类的系统提示，打断其他操作。改为前端引用本接口，
    失败返回 404，由 <img onError> 静默隐藏，不再出现任何弹窗。"""
    from urllib.parse import unquote, urlparse
    import httpx
    target = unquote(url or "")
    parsed = urlparse(target)
    if parsed.scheme not in ("http", "https") or parsed.hostname != "image.tmdb.org":
        raise HTTPException(400, "仅允许代理 image.tmdb.org 的图片")
    settings = get_settings()
    proxy = (settings.get("video_proxy") or "").strip()
    kwargs = {
        "trust_env": False, "timeout": 15, "follow_redirects": True,
        "headers": {"User-Agent": "Mozilla/5.0 (EmbyMediaManager)"},
    }
    if proxy:
        if "://" not in proxy:
            proxy = "http://" + proxy
        kwargs["proxy"] = proxy
    try:
        with httpx.Client(**kwargs) as client:
            resp = client.get(target)
            resp.raise_for_status()
            content = resp.content
            ctype = resp.headers.get("content-type", "image/jpeg")
    except Exception:
        raise HTTPException(404, "图片拉取失败")
    return Response(content=content, media_type=ctype,
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/tracks/{track_id}")
def track_detail(track_id: int):
    track = services.get_track(track_id)
    if not track:
        raise HTTPException(404, "曲目不存在")
    meta = read_metadata(track["path"])
    track["current_tags"] = field_snapshot(meta)
    track["current_tags"]["lyrics"] = meta.get("lyrics", "")
    track["file_info"] = {
        "format": meta.get("format"), "duration": meta.get("duration"),
        "bitrate": meta.get("bitrate"), "sample_rate": meta.get("sample_rate"),
        "channels": meta.get("channels"), "tag_type": meta.get("tag_type"),
    }
    return track


@app.get("/api/tracks/{track_id}/cover")
def track_cover(track_id: int):
    track = services.get_track(track_id)
    if not track or not track.get("cover_path") or not Path(track["cover_path"]).exists():
        raise HTTPException(404, "没有封面")
    return FileResponse(track["cover_path"])


@app.get("/api/tracks/{track_id}/stream")
def stream_track(track_id: int, range: str | None = Header(default=None)):
    """Stream a local audio file with HTTP Range support for seeking."""
    import mimetypes
    import os
    import re

    track = services.get_track(track_id)
    if not track:
        raise HTTPException(404, "曲目不存在")
    path = Path(track["path"])
    if not path.exists():
        raise HTTPException(404, "文件不存在")
    file_size = path.stat().st_size
    mime = mimetypes.guess_type(str(path))[0] or "audio/mpeg"

    start, end = 0, file_size - 1
    status_code = 200
    if range:
        match = re.match(r"bytes=(\d+)-(\d*)", range)
        if match:
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else file_size - 1
            end = min(end, file_size - 1)
            if start > end or start >= file_size:
                raise HTTPException(416, "Invalid range")
            status_code = 206

    length = end - start + 1
    chunk_size = 256 * 1024

    def generate():
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                data = fh.read(min(chunk_size, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Content-Type": mime,
    }
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
    return StreamingResponse(generate(), status_code=status_code, headers=headers)


@app.patch("/api/tracks/{track_id}")
def update_track(track_id: int, body: TrackUpdate):
    track = services.get_track(track_id)
    if not track:
        raise HTTPException(404, "曲目不存在")
    meta = read_metadata(track["path"])
    before = field_snapshot(meta)
    before["lyrics"] = meta.get("lyrics", "")
    if body.options.get("preview"):
        resolved = services._apply_rules(before, body.options.get("rules") or [], track)
        resolved.update({k: v for k, v in body.updates.items() if k in resolved})
        return {"before": before, "after": resolved}
    task_id = manager.run(
        "edit",
        lambda report, cancelled: services.apply_edits(
            [track_id], body.updates, body.options, None, report, cancelled
        ),
    )
    return {"task_id": task_id}


@app.post("/api/tracks/batch-update")
def batch_update(body: BatchUpdate):
    if not body.ids:
        raise HTTPException(400, "未选择曲目")
    task_id = manager.run(
        "edit",
        lambda report, cancelled: services.apply_edits(
            body.ids, body.updates, body.options, None, report, cancelled
        ),
        total=len(body.ids),
    )
    return {"task_id": task_id}


@app.post("/api/tracks/mark-scraped")
def mark_scraped(body: MarkScraped):
    if body.all_complete:
        # One-click baseline: mark every track whose core metadata is already
        # complete, so an initial batch scrape doesn't re-fetch the whole library.
        all_tracks = services.get_tracks(limit=10 ** 9)
        ids = [t["id"] for t in all_tracks if services.is_complete_track(t)]
    else:
        if not body.ids:
            raise HTTPException(400, "未选择曲目")
        ids = body.ids
    count = services.set_scraped(ids, 1 if body.scraped else 0)
    return {"ok": True, "updated": count, "scraped": bool(body.scraped)}


@app.post("/api/tracks/delete")
def delete_tracks(body: DeleteTracks):
    if not body.ids:
        raise HTTPException(400, "未选择曲目")
    if len(body.ids) > 100:
        raise HTTPException(400, "单次最多删除 100 首，请分批操作")
    task_id = manager.run(
        "delete",
        lambda report, cancelled: services.delete_tracks(body.ids, None, report, cancelled),
        total=len(body.ids),
    )
    return {"task_id": task_id}


@app.get("/api/scrapers")
def scrapers():
    return list_providers()


@app.post("/api/scrape/search")
def scrape_search(body: ScrapeSearch):
    provider = body.provider or get_settings().get("scraper_provider", "netease")
    try:
        return get_scraper(provider).search(body.query, body.kind)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/scrape/detail")
def scrape_detail(body: ScrapeDetail):
    try:
        detail = get_scraper(body.provider).detail(body.candidate)
    except Exception as exc:
        raise HTTPException(400, str(exc))
    if body.track_id:
        track = services.get_track(body.track_id)
        if track:
            from difflib import SequenceMatcher
            if not detail.get("tracks") and (detail.get("album") or detail.get("year")):
                # 详情接口受限时，用本地曲目 + 搜索到的专辑级元数据构造一条可保存候选，
                # 保证专辑名/年份/封面等仍能写入，而不会因为曲目列表为空完全无法保存。
                detail["tracks"] = [{
                    "title": track.get("title") or "",
                    "artist": track.get("artist") or "",
                    "album": detail.get("album") or "",
                    "album_artist": detail.get("album_artist") or "",
                    "year": detail.get("year") or "",
                    "track": "", "disc": "", "song_id": "",
                }]
                detail["degraded"] = True
            title = (track.get("title") or "").lower()
            scored = []
            for item in detail.get("tracks", []):
                score = SequenceMatcher(None, title, (item.get("title") or "").lower()).ratio()
                scored.append({**item, "match_score": round(score, 2)})
            ranked = sorted(scored, key=lambda t: t["match_score"], reverse=True)
            detail["suggested_index"] = 0 if ranked and ranked[0]["match_score"] >= 0.55 else None
            detail["tracks"] = ranked
    return detail


@app.post("/api/scrape/apply")
def scrape_apply(body: ScrapeApply):
    task_id = manager.run(
        "scrape",
        lambda report, cancelled: services.apply_scrape(
            body.track_id, body.candidate, body.detail, body.matched,
            {**body.options, "task_id": None},
        ),
        total=1,
    )
    return {"task_id": task_id}


@app.post("/api/scrape/apply-batch")
def scrape_apply_batch(body: ScrapeApplyBatch):
    if not body.ids:
        raise HTTPException(400, "未选择曲目")
    task_id = manager.run(
        "scrape",
        lambda report, cancelled: services.apply_scrape_batch(
            body.ids, body.candidate, body.detail, body.options, report, cancelled
        ),
        total=len(body.ids),
    )
    return {"task_id": task_id}


@app.post("/api/scrape/batch")
def scrape_batch(body: BatchScrape):
    if not body.ids:
        raise HTTPException(400, "未选择曲目")
    if len(body.ids) > 500:
        raise HTTPException(400, "单次最多批量刮削 500 首，请分批操作")
    task_id = manager.run(
        "batch_scrape",
        lambda report, cancelled: services.batch_scrape(
            body.ids, body.options, report, cancelled
        ),
        total=len(body.ids),
    )
    return {"task_id": task_id}


@app.post("/api/scrape/auto")
def scrape_auto(body: AutoScrape):
    task_id = manager.run(
        "auto_scrape",
        lambda report, cancelled: services.auto_scrape(body.options, report, cancelled),
    )
    return {"task_id": task_id}


@app.post("/api/artists/artwork")
def artists_artwork(body: ArtistArtwork):
    if not body.ids:
        raise HTTPException(400, "未选择曲目")
    if len(body.ids) > 500:
        raise HTTPException(400, "单次最多 500 首，请分批操作")
    task_id = manager.run(
        "artist_artwork",
        lambda report, cancelled: services.save_artist_artwork(
            body.ids, body.options, report, cancelled
        ),
        total=len(body.ids),
    )
    return {"task_id": task_id}


@app.post("/api/organize/preview")
def organize_preview(body: OrganizePreview):
    settings = get_settings()
    template = body.template or settings.get("organize_template", "")
    if not template:
        raise HTTPException(400, "未设置整理模板")
    where, params = "", ()
    if body.ids:
        where = "WHERE id IN (" + ",".join("?" for _ in body.ids) + ")"
        params = tuple(body.ids)
    elif body.source_id:
        where, params = "WHERE source_id=?", (body.source_id,)
    else:
        raise HTTPException(400, "请选择曲目或数据源")
    tracks = services.get_tracks(where, params, limit=10000)
    target_root = body.target_root or str(Path(tracks[0]["path"]).parent) if tracks else ""
    if not target_root:
        raise HTTPException(400, "未设置目标根目录")
    plans = organize_plan(
        tracks, template, target_root, body.collision_policy or settings.get("collision_policy", "skip")
    )
    # 整理后可能需要清理空文件夹的根目录：涉及的数据源根 + 目标根
    roots = set()
    with connect() as conn:
        source_roots = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM sources").fetchall()}
    for t in tracks:
        root = source_roots.get(t.get("source_id"))
        if root:
            roots.add(root)
    if target_root:
        roots.add(str(Path(target_root).resolve()))
    return {"plans": plans, "cleanup_roots": sorted(roots)}


@app.post("/api/organize/execute")
def organize_execute(body: OrganizeExecute):
    task_id = manager.run(
        "organize",
        lambda report, cancelled: services.execute_organize(body.plans, None, report, cancelled),
        total=len(body.plans),
    )
    return {"task_id": task_id}


@app.post("/api/organize/empty-dirs")
def find_empty_dirs(body: CleanEmptyDirs):
    """Preview truly empty folders under the given roots (excluded paths protected)."""
    found = []
    for root in body.roots:
        found.extend(organizer.empty_dirs(root, exclude=body.exclude))
    return {"dirs": sorted(set(found))}


@app.post("/api/organize/clean-empty")
def clean_empty_dirs(body: CleanEmptyDirs):
    """Move truly empty folders to the OS trash (recoverable)."""
    dirs = []
    for root in body.roots:
        dirs.extend(organizer.empty_dirs(root, exclude=body.exclude))
    dirs = sorted(set(dirs))
    task_id = manager.run(
        "cleanup",
        lambda report, cancelled: services.cleanup_empty_dirs(dirs, report, cancelled),
        total=len(dirs),
    )
    return {"task_id": task_id, "count": len(dirs)}


@app.get("/api/operations")
def operations(limit: int = 100):
    with connect() as conn:
        rows = conn.execute("SELECT * FROM operations ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [row_to_dict(r) for r in rows]


@app.post("/api/operations/{operation_id}/rollback")
def rollback(operation_id: int):
    try:
        return services.rollback(operation_id)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/playlists")
def playlists_list():
    return playlists.list_playlists()


@app.post("/api/playlists")
def playlists_create(body: PlaylistCreate):
    return playlists.create_playlist(body.name, body.track_ids)


@app.get("/api/playlists/{playlist_id}")
def playlists_get(playlist_id: int):
    result = playlists.get_playlist(playlist_id)
    if not result:
        raise HTTPException(404, "歌单不存在")
    return result


@app.put("/api/playlists/{playlist_id}")
def playlists_rename(playlist_id: int, body: PlaylistRename):
    if not playlists.get_playlist(playlist_id, with_tracks=False):
        raise HTTPException(404, "歌单不存在")
    return playlists.rename_playlist(playlist_id, body.name)


@app.delete("/api/playlists/{playlist_id}")
def playlists_delete(playlist_id: int):
    playlists.delete_playlist(playlist_id)
    return {"ok": True}


@app.put("/api/playlists/{playlist_id}/tracks")
def playlists_set_tracks(playlist_id: int, body: PlaylistTracks):
    if not playlists.get_playlist(playlist_id, with_tracks=False):
        raise HTTPException(404, "歌单不存在")
    return playlists.set_playlist_tracks(playlist_id, body.track_ids)


@app.post("/api/playlists/{playlist_id}/tracks")
def playlists_add_tracks(playlist_id: int, body: PlaylistTracks):
    if not playlists.get_playlist(playlist_id, with_tracks=False):
        raise HTTPException(404, "歌单不存在")
    return playlists.add_tracks(playlist_id, body.track_ids)


@app.delete("/api/playlists/{playlist_id}/tracks/{track_id}")
def playlists_remove_track(playlist_id: int, track_id: int):
    return playlists.remove_track(playlist_id, track_id)


@app.post("/api/emby/test")
def emby_test():
    try:
        return emby.test_connection()
    except emby.EmbyError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/emby/refresh")
def emby_refresh():
    """通知 Emby 重新扫描媒体库（刮削/重命名后同步磁盘名称）。"""
    try:
        return emby.refresh_library()
    except emby.EmbyError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/emby/refresh-item")
def emby_refresh_item(media_id: int):
    """按路径映射刷新 Emby 中的单个电影/节目，不触发整库重扫。"""
    try:
        return emby.refresh_item(media_id)
    except emby.EmbyError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/playlists/{playlist_id}/sync")
def playlists_sync(playlist_id: int):
    result = playlists.get_playlist(playlist_id)
    if not result:
        raise HTTPException(404, "歌单不存在")
    try:
        sync_result = emby.sync_playlist(result)
    except emby.EmbyError as exc:
        raise HTTPException(400, str(exc))
    import json as _json
    playlists.record_sync(playlist_id, _json.dumps(sync_result, ensure_ascii=False))
    return sync_result


COOKIE_MASK = "********"


def _safe_settings():
    """Return settings with secrets masked so they never leak to the browser."""
    data = get_settings()
    data["netease_cookie_configured"] = "1" if data.get("netease_cookie") else "0"
    if data.get("netease_cookie"):
        data["netease_cookie"] = COOKIE_MASK
    # TMDB/OMDb keys are personal credentials: report only whether set.
    for key in ("tmdb_api_key", "omdb_api_key"):
        data[key + "_configured"] = "1" if data.get(key) else "0"
        if data.get(key):
            data[key] = COOKIE_MASK
    return data


class NeteaseCookieIn(BaseModel):
    cookie: str = ""


@app.get("/api/settings")
def settings():
    return _safe_settings()


@app.put("/api/settings")
def update_settings(body: SettingsIn):
    for key, value in body.settings.items():
        # Secrets are never overwritten by masked values from a generic save.
        if key in ("netease_cookie", "tmdb_api_key", "omdb_api_key"):
            if value == COOKIE_MASK or value == "":
                continue
        set_setting(key, value)
    return _safe_settings()


@app.put("/api/scrapers/netease/cookie")
def set_netease_cookie(body: NeteaseCookieIn):
    cookie = (body.cookie or "").strip()
    if cookie:
        set_setting("netease_cookie", cookie)
    else:
        set_setting("netease_cookie", "")
    return _safe_settings()


@app.delete("/api/scrapers/netease/cookie")
def clear_netease_cookie():
    set_setting("netease_cookie", "")
    return _safe_settings()


@app.get("/api/stats")
def stats():
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS tracks, COUNT(DISTINCT artist) AS artists, "
            "COUNT(DISTINCT album) AS albums, COALESCE(SUM(size),0) AS bytes, "
            "SUM(CASE WHEN has_cover=0 THEN 1 ELSE 0 END) AS no_cover, "
            "SUM(CASE WHEN lyrics IS NULL OR lyrics='' THEN 1 ELSE 0 END) AS no_lyrics, "
            "SUM(CASE WHEN scraped=1 THEN 1 ELSE 0 END) AS scraped "
            "FROM tracks"
        ).fetchone()
        formats = conn.execute(
            "SELECT format, COUNT(*) AS count FROM tracks GROUP BY format ORDER BY count DESC"
        ).fetchall()
    result = row_to_dict(row)
    result["formats"] = [dict(f) for f in formats]
    return result


@app.get("/api/library/health")
def library_health(media_type: str = "movie"):
    """顶部统计卡聚合：单次 SQL 出全部维度，缺失维度补 0（不报错）。"""
    if media_type == "music":
        with connect() as conn:
            row = conn.execute(
                "SELECT "
                "COUNT(*) AS total, "
                "COUNT(DISTINCT album) AS albums, "
                "COUNT(DISTINCT artist) AS artists, "
                "SUM(CASE WHEN scraped=1 THEN 1 ELSE 0 END) AS scraped, "
                "SUM(CASE WHEN lyrics IS NULL OR TRIM(lyrics)='' THEN 1 ELSE 0 END) AS no_lyrics, "
                "SUM(CASE WHEN has_cover=0 THEN 1 ELSE 0 END) AS no_cover "
                "FROM tracks"
            ).fetchone()
        return row_to_dict(row)
    if media_type == "tv":
        with connect() as conn:
            row = conn.execute(
                "SELECT "
                "COUNT(*) AS total, "
                "SUM(CASE WHEN scraped=1 THEN 1 ELSE 0 END) AS scraped, "
                "SUM(CASE WHEN locked=1 THEN 1 ELSE 0 END) AS locked, "
                "SUM(CASE WHEN poster_path IS NULL OR TRIM(poster_path)='' THEN 1 ELSE 0 END) AS no_poster, "
                "SUM(CASE WHEN status IS NOT NULL AND TRIM(status)!='' "
                "AND UPPER(status) NOT IN ('ENDED','CANCELED','CANCELED/ENDED') "
                "THEN 1 ELSE 0 END) AS ongoing "
                "FROM media_titles WHERE media_type='tv'"
            ).fetchone()
        return row_to_dict(row)
    # movie（以及未知类型的兜底）
    with connect() as conn:
        row = conn.execute(
            "SELECT "
            "COUNT(*) AS total, "
            "SUM(CASE WHEN scraped=1 THEN 1 ELSE 0 END) AS scraped, "
            "SUM(CASE WHEN locked=1 THEN 1 ELSE 0 END) AS locked, "
            "SUM(CASE WHEN poster_path IS NULL OR TRIM(poster_path)='' THEN 1 ELSE 0 END) AS no_poster, "
            # 系列数：只统计真的挂了成员电影的系列，避免空壳系列出现在统计卡
            "(SELECT COUNT(*) FROM movie_franchises f WHERE EXISTS ("
            "SELECT 1 FROM media_titles m WHERE m.franchise_id=f.id "
            "AND m.media_type IN ('movie','movie_series'))) AS series_count, "
            "(SELECT COUNT(*) FROM media_titles m WHERE m.franchise_id IS NOT NULL "
            "AND m.media_type IN ('movie','movie_series')) AS series_movie_count "
            "FROM media_titles WHERE media_type='movie'"
        ).fetchone()
    return row_to_dict(row)


@app.get("/api/media/{media_id}/trailers")
def media_trailers(media_id: int):
    """Fetch trailers live from the configured provider using the stored ID."""
    import video_providers as vp
    with connect() as conn:
        row = conn.execute(
            "SELECT tmdb_id, media_type FROM media_titles WHERE id=?", (media_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "影视条目不存在")
    ext = row["tmdb_id"]
    if not ext:
        return {"trailers": []}
    settings = get_settings()
    provider = vp.active_provider(settings)
    if not provider:
        return {"trailers": []}
    mtype = row["media_type"] or "movie"
    try:
        detail = provider.detail(str(ext), mtype)
        return {"trailers": (detail or {}).get("trailers") or []}
    except Exception:
        return {"trailers": []}


class ThemeScrapeIn(BaseModel):
    force: bool = True


class ThemesBatchIn(BaseModel):
    media_type: str = "tv"
    only_missing: bool = True
    limit: int = 0


class ThemeAudioIn(BaseModel):
    force: bool = False
    max_songs: int = 1


class ThemesAudioBatchIn(BaseModel):
    media_type: str = "tv"
    only_missing: bool = True
    limit: int = 0
    force: bool = False


@app.get("/api/media/{media_id}/themes")
def media_themes(media_id: int):
    import video_themes
    with connect() as conn:
        row = conn.execute("SELECT id FROM media_titles WHERE id=?", (media_id,)).fetchone()
    if not row:
        raise HTTPException(404, "影视条目不存在")
    items = video_themes.load_themes(media_id)
    source = items[0]["source"] if items else ""
    updated_at = items[0]["updated_at"] if items else ""
    audio_count = sum(1 for it in items if (it.get("local_path") or "").strip())
    return {"items": items, "source": source, "updated_at": updated_at,
            "audio_count": audio_count}


@app.post("/api/media/{media_id}/themes/scrape")
def scrape_media_themes(media_id: int, body: ThemeScrapeIn):
    import video_themes
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
    if not row:
        raise HTTPException(404, "影视条目不存在")
    media = row_to_dict(row)
    settings = get_settings()
    result = video_themes.fetch_themes(media, settings, force=body.force)
    if result.get("matched"):
        video_themes.store_themes(
            media_id, result.get("items") or [],
            result.get("source") or "", result.get("external_id") or "",
        )
    items = video_themes.load_themes(media_id)
    source = items[0]["source"] if items else ""
    updated_at = items[0]["updated_at"] if items else ""
    return {**result, "items": items, "source": source, "updated_at": updated_at}


@app.post("/api/themes/scrape")
def scrape_themes_batch(body: ThemesBatchIn):
    import video_themes
    settings = get_settings()
    with connect() as conn:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM media_titles WHERE media_type=? ORDER BY id", (body.media_type,)
        ).fetchall()]
    total = len(ids)

    def worker(report, cancelled):
        done = failed = skipped = 0
        for title_id in ids:
            if cancelled and cancelled():
                break
            if body.limit and done >= body.limit:
                break
            with connect() as conn:
                row = conn.execute("SELECT * FROM media_titles WHERE id=?", (title_id,)).fetchone()
            if not row:
                continue
            media = row_to_dict(row)
            if body.only_missing:
                with connect() as conn:
                    has = conn.execute(
                        "SELECT id FROM media_themes WHERE title_id=? LIMIT 1", (title_id,)
                    ).fetchone()
                if has:
                    skipped += 1
                    done += 1
                    report(done=done, total=total,
                           message=f"跳过已有主题曲 {done}/{total}：{media.get('title', '')}")
                    continue
            try:
                fetched = video_themes.fetch_themes(media, settings)
                if fetched.get("matched"):
                    video_themes.store_themes(
                        title_id, fetched.get("items") or [],
                        fetched.get("source") or "", fetched.get("external_id") or "",
                    )
                else:
                    failed += 1
            except Exception:  # noqa: BLE001 单条失败不中断批量
                failed += 1
            done += 1
            report(done=done, total=total,
                   message=f"主题曲 {done}/{total}：{media.get('title', '')}")
        msg = f"主题曲刮削完成 {done}/{total}"
        if skipped:
            msg += f"，跳过 {skipped} 条已有主题曲"
        if failed:
            msg += f"，{failed} 条失败"
        return {"done": done, "message": msg, "errors": [f"{failed} 条失败"] if failed else []}

    return {"task_id": manager.run("themes_scrape", worker, total=total)}


@app.post("/api/media/{media_id}/themes/audio")
def download_media_theme_audio(media_id: int, body: ThemeAudioIn):
    """从 TelevisionTunes 下载 Emby 可播放的主题曲（theme.mp3 / theme-music/）。"""
    import video_theme_audio
    with connect() as conn:
        row = conn.execute("SELECT id FROM media_titles WHERE id=?", (media_id,)).fetchone()
    if not row:
        raise HTTPException(404, "影视条目不存在")
    result = video_theme_audio.download_theme_audio(
        media_id, get_settings(), force=body.force, max_songs=body.max_songs,
    )
    result["status"] = video_theme_audio.load_audio_status(media_id)
    return result


@app.get("/api/media/{media_id}/theme-audio/{theme_id}")
def play_theme_audio(media_id: int, theme_id: int):
    """按 media_themes.local_path 返回音频文件；路径必须落在媒体目录内。"""
    from path_guard import within
    import video_artwork
    with connect() as conn:
        theme = conn.execute(
            "SELECT * FROM media_themes WHERE id=? AND title_id=?", (theme_id, media_id)
        ).fetchone()
        media = conn.execute(
            "SELECT media_type FROM media_titles WHERE id=?", (media_id,)
        ).fetchone()
    if not theme or not media:
        raise HTTPException(404, "主题曲不存在")
    local_path = (theme["local_path"] or "").strip()
    if not local_path:
        raise HTTPException(404, "该主题曲尚未下载音频")
    path = Path(local_path)
    if not path.is_file():
        raise HTTPException(404, "音频文件不存在，请重新下载")
    root, _sample = video_artwork._media_root(media["media_type"] or "tv", media_id)
    if not root or not within(path, root):
        raise HTTPException(403, "音频路径不在媒体目录内")
    return FileResponse(path, media_type="audio/mpeg", filename=path.name)


@app.post("/api/themes/audio")
def batch_theme_audio(body: ThemesAudioBatchIn):
    """批量下载缺失的主题曲音频（后台任务，风格与主题曲批量刮削一致）。"""
    import video_theme_audio
    settings = get_settings()
    with connect() as conn:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM media_titles WHERE media_type=? ORDER BY id", (body.media_type,)
        ).fetchall()]
    total = len(ids)

    def worker(report, cancelled):
        done = downloaded = skipped = failed = 0
        for title_id in ids:
            if cancelled and cancelled():
                break
            if body.limit and done >= body.limit:
                break
            with connect() as conn:
                row = conn.execute(
                    "SELECT id, title FROM media_titles WHERE id=?", (title_id,)
                ).fetchone()
            if not row:
                continue
            title = row["title"] or ""
            if body.only_missing:
                with connect() as conn:
                    rows = conn.execute(
                        "SELECT local_path FROM media_themes WHERE title_id=?", (title_id,)
                    ).fetchall()
                has_audio = any(
                    (r["local_path"] or "") and Path(r["local_path"]).is_file() for r in rows
                )
                if has_audio:
                    skipped += 1
                    done += 1
                    report(done=done, total=total,
                           message=f"跳过已有音频 {done}/{total}：{title}")
                    continue
            try:
                res = video_theme_audio.download_theme_audio(
                    title_id, settings, force=body.force, max_songs=1,
                )
                downloaded += int(res.get("downloaded") or 0)
                skipped += int(res.get("skipped") or 0)
                if not res.get("downloaded"):
                    failed += 1
            except Exception:  # noqa: BLE001 单条失败不中断批量
                failed += 1
            done += 1
            report(done=done, total=total,
                   message=f"主题曲音频 {done}/{total}：{title}")
        msg = f"主题曲音频完成 {done}/{total}，下载 {downloaded} 首"
        if skipped:
            msg += f"，跳过 {skipped} 条"
        if failed:
            msg += f"，{failed} 条失败"
        return {"done": done, "message": msg, "errors": [f"{failed} 条失败"] if failed else []}

    return {"task_id": manager.run("themes_audio", worker, total=total)}


class NamingApplyIn(BaseModel):
    paths: list[str] = []  # 空 = 全部；否则只处理这些当前路径


@app.get("/api/naming/batch")
def media_naming_batch(media_type: str = ""):
    """返回所有已刮削条目的命名合规状态（true=合规）。

    命名规划需要遍历媒体目录，原先每次搜索都会把全库重算一遍。这里把结果
    按「媒体/分集/季的 updated_at + 文件数 + 数据源扫描时间」做指纹缓存：
    只有真正变化的条目才重新扫描目录，搜索时可直接命中 SQLite。
    """
    import video_naming

    sql = """
        SELECT mt.id, mt.scraped, mt.updated_at, s.last_scan_at,
          (SELECT MAX(updated_at) FROM tv_episodes WHERE title_id=mt.id) AS ep_updated,
          (SELECT MAX(updated_at) FROM movie_files WHERE title_id=mt.id) AS mf_updated,
          (SELECT MAX(updated_at) FROM tv_seasons WHERE title_id=mt.id) AS ts_updated,
          (SELECT COUNT(*) FROM tv_episodes WHERE title_id=mt.id) AS ep_count,
          (SELECT COUNT(*) FROM movie_files WHERE title_id=mt.id) AS mf_count
        FROM media_titles mt
        JOIN sources s ON s.id=mt.source_id
        WHERE mt.scraped=1
    """
    args = []
    if media_type in ("movie", "tv"):
        sql += " AND mt.media_type=?"
        args.append(media_type)
    sql += " ORDER BY mt.id"

    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
        cached = {
            r["media_id"]: r
            for r in conn.execute("SELECT * FROM media_naming_cache").fetchall()
        }

    naming_settings = get_settings()
    naming_token = "|".join(str(naming_settings.get(k) or "") for k in (
        "video_folder_provider_id", "normalize_subtitle_names",
    ))

    def fingerprint(row):
        return "|".join(str(row[k] or "") for k in (
            "scraped", "updated_at", "last_scan_at", "ep_updated",
            "mf_updated", "ts_updated", "ep_count", "mf_count",
        )) + "|" + naming_token

    status = {}
    fresh = []
    for row in rows:
        mid = row["id"]
        fp = fingerprint(row)
        hit = cached.get(mid)
        if hit and hit["fingerprint"] == fp:
            status[str(mid)] = bool(hit["ok"])
            continue
        try:
            result = video_naming.check_media(mid)
            ok = bool(result["ok"])
            counts = result.get("counts") or {}
        except Exception:  # noqa: BLE001 单条失败按合规处理，不误标黄色
            ok = True
            counts = {}
        status[str(mid)] = ok
        fresh.append((mid, fp, int(ok), json.dumps(counts, ensure_ascii=False), now()))

    if fresh:
        with connect() as conn:
            conn.executemany(
                "INSERT INTO media_naming_cache(media_id,fingerprint,ok,counts,updated_at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(media_id) DO UPDATE SET "
                "fingerprint=excluded.fingerprint, ok=excluded.ok, "
                "counts=excluded.counts, updated_at=excluded.updated_at",
                fresh,
            )
    return {"status": status, "cached": len(rows) - len(fresh), "recomputed": len(fresh)}


@app.get("/api/media/{media_id}/naming")
def media_naming_check(media_id: int):
    """Check whether the title's folder/file names follow Emby conventions."""
    try:
        import video_naming
        return video_naming.check_media(media_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"命名检查失败：{exc}")


@app.post("/api/media/{media_id}/naming/apply")
def media_naming_apply(media_id: int, body: NamingApplyIn = NamingApplyIn()):
    """Rename the selected entries to Emby-compliant names (files + folders)."""
    try:
        import video_naming
        return video_naming.apply_media(media_id, body.paths)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"重命名失败：{exc}")
    except BaseException as exc:
        # SystemExit 等 BaseException 若逃出线程会结束整个 uvicorn 进程，
        # 这里兜住并转成普通错误，保证服务不因单次整理失败而退出。
        if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
            raise
        raise HTTPException(500, f"重命名被系统拦截：{type(exc).__name__}")


@app.post("/api/media/{media_id}/naming/organize")
def media_naming_organize(media_id: int):
    """按 Emby 规则整理该条目：只改名/移动，删除项留给人工确认。"""
    try:
        import video_naming
        return video_naming.auto_organize(media_id, force=True)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except RuntimeError as exc:
        # 例如网盘源默认只读：属于可解释的业务限制，不是服务端故障
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"整理失败：{exc}")
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
            raise
        raise HTTPException(500, f"整理被系统拦截：{type(exc).__name__}")


class IngestConfigIn(BaseModel):
    dirs: list[str] | None = None
    categories: dict[str, str] | None = None


class IngestIdsIn(BaseModel):
    ids: list[int] = []


class IngestItemIn(BaseModel):
    kind: str | None = None
    status: str | None = None
    title_guess: str | None = None
    clean_title: str | None = None
    year: str | None = None
    choice: dict | None = None
    reset_identification: bool = False


def _ingest_config_payload():
    import ingest
    config = ingest.get_config()
    missing = [d for d in config["dirs"] if not Path(d).is_dir()]
    return {**config, "missing": missing}


@app.get("/api/ingest/config")
def ingest_config():
    return _ingest_config_payload()


@app.post("/api/ingest/config")
def ingest_save_config(body: IngestConfigIn):
    import ingest
    try:
        ingest.save_config(body.dirs, body.categories)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return _ingest_config_payload()


@app.get("/api/ingest/items")
def ingest_items():
    import ingest
    payload = ingest.list_items()
    payload["config"] = _ingest_config_payload()
    return payload


@app.post("/api/ingest/scan")
def ingest_scan(body: dict = {}):
    import ingest

    def worker(report, cancelled):
        result = ingest.scan_intake(
            report, cancelled,
            depth=int(body.get("depth") or 2),
            max_items=int(body.get("max_items") or 0),
        )
        # 任务 4：扫描只做结构遍历，不再自动串刮削；由前端提示可自动入库数量，
        # 用户点「自动初步整理」时再调 auto-organize。
        if report:
            report(done=result.get("total") or 0, total=result.get("total") or 0,
                   message=result["message"])
        return {"errors": [], "message": result["message"],
                "auto_count": result.get("auto_count") or 0}

    return {"task_id": manager.run("ingest_scan", worker)}


@app.post("/api/ingest/identify")
def ingest_identify(body: IngestIdsIn = IngestIdsIn()):
    import ingest

    def worker(report, cancelled):
        result = ingest.identify_intake(body.ids or None, report, cancelled)
        return {"errors": [], "message": result["message"]}

    return {"task_id": manager.run("ingest_identify", worker)}


@app.post("/api/ingest/batch-scrape")
def ingest_batch_scrape(body: IngestIdsIn = IngestIdsIn()):
    """按清单里的识别名称批量搜索候选、确认、归集并刮削命名。"""
    import ingest

    def worker(report, cancelled):
        result = ingest.batch_scrape_intake(body.ids or None, report, cancelled)
        return {"errors": result.get("errors") or [], "message": result["message"]}

    return {"task_id": manager.run("ingest_batch_scrape", worker)}


@app.post("/api/ingest/apply")
def ingest_apply(body: IngestIdsIn = IngestIdsIn()):
    import ingest

    def worker(report, cancelled):
        result = ingest.apply_intake(body.ids or None, report, cancelled)
        return {"errors": result.get("errors") or [], "message": result["message"]}

    return {"task_id": manager.run("ingest_apply", worker)}


@app.post("/api/ingest/items/{item_id}")
def ingest_update_item(item_id: int, body: IngestItemIn):
    import ingest
    return ingest.update_item(item_id, body.model_dump(exclude_none=True))


@app.delete("/api/ingest/items/{item_id}")
def ingest_delete_item(item_id: int):
    import ingest
    return ingest.delete_item(item_id)


@app.post("/api/ingest/items/{item_id}/scrape-entry")
def ingest_prepare_scrape(item_id: int):
    """确认候选、归集并登记媒体，返回可直接打开刮削界面的 media_id。"""
    import ingest
    try:
        return ingest.prepare_scrape_entry(item_id)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"进入刮削界面失败：{exc}")


@app.post("/api/ingest/skip")
def ingest_skip(body: IngestIdsIn):
    import ingest
    return ingest.skip_items(body.ids)


@app.post("/api/ingest/items/{item_id}/kind")
def ingest_set_kind(item_id: int, body: dict):
    """人工标记条目类型：movie | movie_series | tv | mixed | music。"""
    import ingest
    try:
        return ingest.set_item_kind(item_id, body.get("kind") or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/ingest/reclassify")
def ingest_reclassify(body: dict):
    """重算 media_kind（只重算 user_kind='' 的条目），返回变化清单。"""
    import ingest
    ids = body.get("ids") or []
    only_auto = bool(body.get("only_auto", True))
    return ingest.reclassify([int(i) for i in ids if i is not None], only_auto=only_auto)


@app.post("/api/ingest/auto-organize")
def ingest_auto_organize(body: dict):
    """自动初步整理：音乐全自动入库，视频生成方案（dry_run 只预览）。"""
    import ingest

    def worker(report, cancelled):
        return ingest.auto_organize(
            [int(i) for i in (body.get("ids") or []) if i is not None],
            dry_run=bool(body.get("dry_run")),
            report=report, cancelled=cancelled)

    return {"task_id": manager.run("ingest_auto_organize", worker)}


# ---------------------------------------------------------------- 整理 v2
@app.post("/api/ingest/v2/search")
def ingest_v2_search(body: dict):
    import ingest_v2
    try:
        return ingest_v2.search_titles(
            body.get("query") or "", body.get("kind") or "tv", body.get("year") or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"搜索失败：{exc}")


@app.get("/api/ingest/v2/season-episodes")
def ingest_v2_season_episodes(tmdb_id: str = ""):
    """某一部剧在 TMDB 里每季有多少集，用于「只比缺集」的确认步骤。"""
    import ingest_v2
    try:
        return ingest_v2.season_episode_counts(tmdb_id)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"读取季集数失败：{exc}")


@app.get("/api/ingest/v2/collection/{item_id}")
def ingest_v2_collection(item_id: int):
    """系列合集拆出的子条目：逐条改名、刮削、迁移。"""
    import ingest_v2
    try:
        return ingest_v2.collection_rows(item_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"读取合集失败：{exc}")


@app.get("/api/ingest/v2/{item_id}/inspect")
def ingest_v2_inspect(item_id: int):
    """电影：探测全部视频并给出「多版本 / 合集」判定；节目：季组+来源+集矩阵。"""
    import ingest_v2
    try:
        item = ingest_v2._item(item_id)
        if item.get("kind") == "tv":
            return ingest_v2.tv_groups(item_id)
        if item.get("kind") == "music":
            # 音乐走 v1 的迁移链路（标签/歌词/刮削），不要让前端误进电影工作台。
            return {"item_id": item_id, "kind": "music", "hint": {
                "title": item.get("clean_title") or item.get("title_guess") or item.get("name") or "",
                "year": item.get("year") or "",
            }, "videos": [], "groups": []}
        return ingest_v2.inspect_movie(item_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"探测失败：{exc}")


@app.post("/api/ingest/v2/{item_id}/plan")
def ingest_v2_plan(item_id: int, body: dict):
    import ingest_v2
    try:
        return ingest_v2.save_plan(item_id, body or {})
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/ingest/v2/{item_id}/preview")
def ingest_v2_preview(item_id: int, body: dict):
    import ingest_v2
    try:
        return ingest_v2.preview(item_id, body or {})
    except ValueError as exc:
        raise HTTPException(400, str(exc))


def _start_ingest_apply_task(item_id: int, body: dict, auto_delete: bool = False) -> dict:
    """保存计划并后台执行；复用前端已看过的预览，避免二次全量扫描。"""
    import ingest_v2

    payload = dict(body or {})
    plan_payload = payload.get("plan") or payload  # 兼容直接传计划体
    if auto_delete:
        plan_payload["unselected"] = "delete"
    try:
        ingest_v2.save_plan(item_id, plan_payload)
        preview = ingest_v2.preview(item_id, plan_payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(500, f"生成执行计划失败：{exc}")

    summary = preview.get("summary") or {}
    moves = int(summary.get("moves") or 0)
    deletes = int(summary.get("deletes") or 0)
    total = max(1, moves + deletes + 1)

    def worker(report, cancelled):
        result = ingest_v2.apply_plan(
            item_id, report=report, cancelled=cancelled, precomputed=preview)
        return {"done": total, "message": result.get("summary") or "整理完成",
                "errors": result.get("errors") or [], "results": result}

    return {"task_id": manager.run("ingest_apply", worker, total=total)}


@app.post("/api/ingest/v2/{item_id}/apply")
def ingest_v2_apply(item_id: int, body: dict):
    """整理入口统一任务化：文件迁移与废纸篓删除都在后台线程执行。"""
    return _start_ingest_apply_task(item_id, body)


@app.post("/api/ingest/v2/{item_id}/apply-task")
def ingest_v2_apply_task(item_id: int, body: dict):
    """任务化执行单条整理计划。

    body.auto_delete=True 时强制把未采用来源设为「执行后移入废纸篓」，无需人工确认。
    """
    return _start_ingest_apply_task(item_id, body, auto_delete=bool((body or {}).get("auto_delete")))


@app.post("/api/ingest/v2/collection/{parent_id}/apply")
def ingest_v2_collection_apply(parent_id: int, body: dict):
    """系列合集：一次确认后把选中的所有影片按各自计划迁移。"""
    import ingest_v2
    rows = body.get("items") or []
    if not rows:
        raise HTTPException(400, "没有选中要迁移的影片")
    results, ok_count = [], 0
    for row in rows:
        child_id = int(row.get("id") or 0)
        if not child_id:
            continue
        try:
            ingest_v2.save_plan(child_id, row)
            res = ingest_v2.apply_plan(child_id)
            results.append({
                "id": child_id, "ok": res["ok"], "summary": res["summary"],
                "target_root": res["target_root"], "errors": res["errors"],
            })
            ok_count += 1 if res["ok"] else 0
        except Exception as exc:  # noqa: BLE001 单片失败不中断其余影片
            results.append({"id": child_id, "ok": False, "error": str(exc)[:200]})
    return {"results": results, "moved": ok_count, "total": len(rows),
            "summary": f"已迁移 {ok_count}/{len(rows)} 部"}


@app.post("/api/ingest/v2/collection/{parent_id}/apply-task")
def ingest_v2_collection_apply_task(parent_id: int, body: dict):
    """系列合集批量迁移任务化，避免串行删除阻塞 HTTP 请求。"""
    import ingest_v2

    rows = body.get("items") or []
    prepared = []
    for row in rows:
        child_id = int(row.get("id") or 0)
        if not child_id:
            continue
        try:
            ingest_v2.save_plan(child_id, row)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        prepared.append((child_id, row))
    if not prepared:
        raise HTTPException(400, "没有选中要迁移的影片")

    def worker(report, cancelled):
        results, ok_count = [], 0
        for index, (child_id, row) in enumerate(prepared, 1):
            if cancelled and cancelled():
                break
            try:
                res = ingest_v2.apply_plan(child_id, cancelled=cancelled)
                results.append({
                    "id": child_id, "ok": res["ok"], "summary": res["summary"],
                    "target_root": res["target_root"], "errors": res["errors"],
                })
                ok_count += 1 if res["ok"] else 0
            except Exception as exc:  # noqa: BLE001 单片失败不中断其余影片
                results.append({"id": child_id, "ok": False, "error": str(exc)[:200]})
            if report:
                report(done=index, total=len(prepared),
                       message=f"合集迁移 {index}/{len(prepared)}：成功 {ok_count}")
        return {"done": len(prepared), "results": results,
                "message": f"已迁移 {ok_count}/{len(prepared)} 部"}

    return {"task_id": manager.run("ingest_collection_apply", worker, total=len(prepared))}


if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")
