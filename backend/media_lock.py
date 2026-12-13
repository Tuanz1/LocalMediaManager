"""条目级完整性评估与加锁。

「加锁」是比字段级 ``field_locks`` 更重的保护：一条记录刮削完整、图片/NFO 落盘、
文件齐全后，扫描 / 整理全库 / 自动刮削 / 去重删除全部跳过它，避免破坏已整理好的资源。

判定规则（任务书 §3.1）：
- 电影：scraped + tmdb_id + 基本字段 + 海报/背景图落盘 + 单视频文件，且非多版本。
- 节目：已完结（Ended/Canceled/完结）+ 无缺集 + 分集文件齐全 + 主海报/背景图 +
  季海报 100% + 分集剧照/NFO ≥ 90%。Returning Series 永不自动加锁。
- 音乐：粒度 tracks，按专辑评估；专辑连续完整才整张锁，否则只锁单曲。
"""
from __future__ import annotations

from pathlib import Path

from db import connect, now

_ENDED_STATUS = {"Ended", "Canceled", "完结", "已完结"}


def _missing_reasons(row: dict, reasons: list[str]) -> None:
    if not row.get("scraped"):
        reasons.append("未刮削")
    if not (row.get("tmdb_id") or "").strip():
        reasons.append("缺 TMDB ID")
    if not (row.get("title") or "").strip():
        reasons.append("缺标题")
    if not (row.get("year") or "").strip():
        reasons.append("缺年份")


def _exists(path) -> bool:
    if not path:
        return False
    try:
        return Path(path).is_file() and Path(path).stat().st_size > 0
    except OSError:
        return False


def evaluate_movie(row: dict, conn) -> dict:
    reasons: list[str] = []
    _missing_reasons(row, reasons)
    if len(row.get("overview") or "") < 20:
        reasons.append("缺简介")
    if not int(row.get("runtime") or 0) > 0:
        reasons.append("缺时长")
    if not (row.get("genres") or "").strip():
        reasons.append("缺类型")
    if not _exists(row.get("poster_path")):
        reasons.append("缺海报(poster)")
    if not _exists(row.get("fanart_path")):
        reasons.append("缺背景图(fanart)")

    files = [dict(r) for r in conn.execute(
        "SELECT path, size FROM movie_files WHERE title_id=?", (row["id"],)).fetchall()]
    if not files:
        reasons.append("缺视频文件")
    else:
        if any(not _exists(f["path"]) for f in files):
            reasons.append("视频文件缺失")
        if len(files) > 1:
            reasons.append("多版本合集")

    complete = 1 if not reasons else 0
    locked = 1 if not reasons else 0
    return {"locked": locked, "complete": complete, "reason": "；".join(reasons)}


def _local_missing_episodes(row: dict, conn) -> int:
    """按已刮削的季集数判断缺集（本地判定，不发网络请求）。"""
    seasons = conn.execute(
        "SELECT id, episode_count FROM tv_seasons WHERE title_id=? AND season_number>0",
        (row["id"],)).fetchall()
    missing = 0
    for s in seasons:
        local = conn.execute(
            "SELECT COUNT(*) AS n FROM tv_episodes WHERE season_id=?", (s["id"],)).fetchone()["n"]
        missing += max(0, int(s["episode_count"] or 0) - local)
    return missing


def _episode_coverage(row: dict, conn) -> tuple[float, float]:
    """返回 (nfo 覆盖率, 分集剧照覆盖率)。"""
    eps = conn.execute(
        "SELECT path, has_nfo FROM tv_episodes WHERE title_id=?", (row["id"],)).fetchall()
    if not eps:
        return 0.0, 0.0
    nfo = sum(1 for e in eps if e["has_nfo"])
    thumb = 0
    for e in eps:
        p = Path(e["path"])
        if (p.parent / f"{p.stem}-thumb.jpg").is_file():
            thumb += 1
    return nfo / len(eps), thumb / len(eps)


def evaluate_tv(row: dict, conn) -> dict:
    reasons: list[str] = []
    status = (row.get("status") or "").strip()
    # Returning Series / 空值 → 永不自动加锁
    if status not in _ENDED_STATUS:
        return {"locked": 0, "complete": 0, "reason": "未完结"}

    _missing_reasons(row, reasons)
    if not _exists(row.get("poster_path")):
        reasons.append("缺主海报(poster)")
    if not _exists(row.get("fanart_path")):
        reasons.append("缺背景图(fanart)")

    missing = _local_missing_episodes(row, conn)
    if missing > 0:
        reasons.append(f"缺 {missing} 集")

    eps = conn.execute(
        "SELECT path, size FROM tv_episodes WHERE title_id=?", (row["id"],)).fetchall()
    if not eps:
        reasons.append("缺分集")
    elif any(not _exists(e["path"]) for e in eps):
        reasons.append("分集文件缺失")

    seasons = conn.execute(
        "SELECT poster_path FROM tv_seasons WHERE title_id=? AND season_number>0",
        (row["id"],)).fetchall()
    if seasons:
        missing_poster = sum(1 for s in seasons if not _exists(s["poster_path"]))
        if missing_poster > 0:
            reasons.append(f"缺 {missing_poster} 张季海报")

    nfo_cov, thumb_cov = _episode_coverage(row, conn)
    if min(nfo_cov, thumb_cov) < 0.9:
        reasons.append("分集剧照/NFO 覆盖率不足 90%")

    complete = 1 if not reasons else 0
    return {"locked": complete, "complete": complete, "reason": "；".join(reasons)}


def evaluate_album(tracks: list[dict]) -> dict:
    """音乐专辑完整性：所有曲目字段齐全、文件/封面存在，且轨号连续完整。"""
    reasons: list[str] = []
    track_numbers = []
    for t in tracks:
        if not (t.get("title") and t.get("artist") and t.get("album")):
            reasons.append(f"{Path(t['path']).name}：缺标题/艺人/专辑")
        if not _exists(t.get("path")):
            reasons.append(f"{Path(t['path']).name}：文件缺失")
        if not (int(t.get("has_cover") or 0) or (t.get("cover_path") or "").strip()):
            reasons.append(f"{Path(t['path']).name}：缺封面")
        try:
            track_numbers.append(int(t.get("track") or 0))
        except (TypeError, ValueError):
            track_numbers.append(0)
    complete = 1 if not reasons else 0
    # 连续且数量与总轨数一致才整张专辑锁定
    album_locked = 0
    if complete and all(n > 0 for n in track_numbers):
        nums = sorted(set(track_numbers))
        if nums == list(range(1, len(tracks) + 1)):
            album_locked = 1
    return {"album_complete": complete, "album_locked": album_locked, "reason": "；".join(reasons)}


def refresh_lock(media_id: int, force: bool = False) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
        if not row:
            return None
        row = dict(row)
        if row.get("locked") and not force:
            return {"media_id": media_id, "locked": True, "skipped": True}
        if row["media_type"] == "movie":
            result = evaluate_movie(row, conn)
        elif row["media_type"] == "tv":
            result = evaluate_tv(row, conn)
        else:
            return None
        conn.execute(
            "UPDATE media_titles SET locked=?, locked_at=?, lock_reason=?, complete=? WHERE id=?",
            (result["locked"], now() if result["locked"] else "", result["reason"],
             result["complete"], media_id),
        )
    result["media_id"] = media_id
    return result


def refresh_locks(source_id: int | None = None, force: bool = False) -> dict:
    """批量复检：只评估 scraped=1 的条目，避免全表写库。"""
    with connect() as conn:
        where = "WHERE scraped=1"
        params: list = []
        if source_id:
            where += " AND source_id=?"
            params.append(source_id)
        ids = [r["id"] for r in conn.execute(
            f"SELECT id FROM media_titles {where}", tuple(params)).fetchall()]
    locked = unlocked = skipped = 0
    for mid in ids:
        result = refresh_lock(mid, force=force)
        if not result:
            continue
        if result.get("skipped"):
            skipped += 1
        elif result["locked"]:
            locked += 1
        else:
            unlocked += 1
    return {"evaluated": len(ids), "locked": locked, "unlocked": unlocked, "skipped": skipped}


def refresh_music_locks(source_id: int | None = None) -> dict:
    """音乐按专辑评估，粒度 tracks；专辑连续完整才整张锁，否则单曲锁。"""
    with connect() as conn:
        where = "WHERE 1=1"
        params: list = []
        if source_id:
            where += " AND source_id=?"
            params.append(source_id)
        rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM tracks {where} ORDER BY album_artist, album, CAST(track AS INTEGER)",
            tuple(params)).fetchall()]

    groups: dict[str, list[dict]] = {}
    for t in rows:
        key = f"{t.get('album_artist') or ''}\x00{t.get('album') or ''}"
        groups.setdefault(key, []).append(t)

    locked = unlocked = 0
    for tracks in groups.values():
        result = evaluate_album(tracks)
        album_lock = result["album_locked"]
        for t in tracks:
            track_locked = 1 if (album_lock or _track_complete(t)) else 0
            with connect() as conn:
                conn.execute(
                    "UPDATE tracks SET locked=?, locked_at=?, lock_reason=?, complete=? WHERE id=?",
                    (track_locked, now() if track_locked else "", result["reason"] if track_locked else "",
                     result["album_complete"], t["id"]),
                )
            if track_locked:
                locked += 1
            else:
                unlocked += 1
    return {"evaluated": len(rows), "locked": locked, "unlocked": unlocked}


def _track_complete(track: dict) -> bool:
    if not (track.get("title") and track.get("artist") and track.get("album")):
        return False
    if not _exists(track.get("path")):
        return False
    if not (int(track.get("has_cover") or 0) or (track.get("cover_path") or "").strip()):
        return False
    return True


def set_lock(media_id: int, locked: bool, force: bool = False) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
        if not row:
            raise ValueError("影视条目不存在")
        if locked:
            result = refresh_lock(media_id, force=True)
            if not result.get("locked"):
                raise ValueError(f"当前不满足加锁条件：{result.get('reason') or '未知'}")
            return result
        conn.execute(
            "UPDATE media_titles SET locked=0, locked_at='', lock_reason='手动解锁', complete=0 WHERE id=?",
            (media_id,),
        )
    return {"media_id": media_id, "locked": 0, "reason": "手动解锁"}
