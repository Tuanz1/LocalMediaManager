"""单条影视条目的目录刷新、补图与安全删除。

这些动作都从条目右键菜单发起，只作用于当前条目，不扫描/改动整个媒体库。
删除走系统废纸篓，并严格限制在已登记的资源目录内，避免误删整块磁盘。
"""
from __future__ import annotations

from pathlib import Path

import video_artwork
import video_duplicates
import video_scrape
from db import connect, get_settings, now, row_to_dict
from file_ops import trash_paths
from video_scanner import (
    _technical, parse_video_name, probe_video, remote_fs_type,
    repair_scraped_from_artifacts,
)

VIDEO_EXTS = {".mkv", ".mp4", ".mov", ".avi", ".ts", ".m2ts", ".wmv", ".flv", ".webm", ".m4v"}
TECH_COLUMNS = (
    "mtime", "size", "format", "resolution", "codec", "hdr", "audio_codec",
    "audio_channels", "frame_rate", "bitrate", "bit_depth", "duration",
    "stream_subtitle_count", "stream_info",
)


def _title(media_id: int):
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
    if not row:
        raise ValueError("影视条目不存在")
    return row_to_dict(row)


def _media_root(media_id: int, media_type: str):
    root, sample = video_artwork._media_root(media_type, media_id)
    if not root or not Path(root).is_dir():
        raise ValueError("无法定位该条目的媒体目录")
    return Path(root), Path(sample) if sample else None


def refresh_title(media_id: int, report=None, cancelled=None):
    """重新读取该条目的目录：刷新文件清单与 ffprobe 技术字段，不动刮削元数据。"""
    title = _title(media_id)
    media_type = title.get("media_type")
    root, _ = _media_root(media_id, media_type)
    settings = get_settings()
    probe_remote = str(settings.get("probe_remote") or "0") == "1"
    probe = not (remote_fs_type(root) and not probe_remote)
    executable = probe_video  # 保留引用，便于monkeypatch测试

    table = "movie_files" if media_type == "movie" else "tv_episodes"
    files = sorted(p for p in root.rglob("*")
                   if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
    total = len(files)
    if report:
        report(total=total, done=0, message=f"共 {total} 个视频文件待读取")

    updated = added = probed = skipped = 0
    seen = set()
    for index, path in enumerate(files, 1):
        if cancelled and cancelled():
            break
        try:
            stat = path.stat()
            parsed = parse_video_name(path.name)
            probe_data = executable(str(path)) if probe else {}
            if probe_data:
                probed += 1
            tech = _technical(parsed, probe_data, path, stat)
            path_str = str(path)
            seen.add(path_str)
            with connect() as conn:
                old = conn.execute(
                    f"SELECT id FROM {table} WHERE path=? AND title_id=?", (path_str, media_id)
                ).fetchone()
                sets = ", ".join(f"{key}=?" for key in TECH_COLUMNS)
                values = [tech[key] for key in TECH_COLUMNS]
                if old:
                    conn.execute(
                        f"UPDATE {table} SET {sets}, updated_at=? WHERE id=?",
                        (*values, now(), old["id"]),
                    )
                    updated += 1
                elif media_type == "movie":
                    rel = str(path.relative_to(root))
                    conn.execute(
                        "INSERT INTO movie_files(title_id,source_id,path,rel_path,mtime,size,format,"
                        "resolution,codec,hdr,audio_codec,audio_channels,frame_rate,bitrate,bit_depth,"
                        "duration,edition,source_tag,group_tag,has_nfo,has_subtitle,"
                        "stream_subtitle_count,stream_info,scraped,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?,?,0,?)",
                        (media_id, title["source_id"], path_str, rel, tech["mtime"], tech["size"],
                         tech["format"], tech["resolution"], tech["codec"], tech["hdr"],
                         tech["audio_codec"], tech["audio_channels"], tech["frame_rate"],
                         tech["bitrate"], tech["bit_depth"], tech["duration"], tech["edition"],
                         tech["source_tag"], tech["group_tag"], tech["stream_subtitle_count"],
                         tech["stream_info"], now()),
                    )
                    added += 1
                else:
                    # 节目新增文件需要重新判季/集，交给「扫描目录」处理，这里不猜集号。
                    skipped += 1
        except (OSError, ValueError, TypeError):
            skipped += 1
        if report and (index % 10 == 0 or index == total):
            report(done=index, message=f"已读取 {index}/{total}")

    with connect() as conn:
        count = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE title_id=?", (media_id,)).fetchone()[0]
        conn.execute(
            "UPDATE media_titles SET file_count=?, episode_count=?, updated_at=? WHERE id=?",
            (count, count if media_type == "tv" else title.get("episode_count") or 0, now(), media_id),
        )
        # 显式更新条目时同时按磁盘 NFO 重建刮削标记；这与「目录无变化跳过」互补：
        # 不重扫全库，但用户要求更新的这一条一定拿到最新状态。
        repair_scraped_from_artifacts(conn, title.get("source_id"))
    msg = (f"已更新「{title['title']}」：{updated} 个文件刷新，"
           f"{probed} 个完成 ffprobe 探测" + (f"，新增 {added} 个文件" if added else "")
           + (f"，跳过 {skipped} 个" if skipped else ""))
    if not probe:
        msg += "（远端目录按设置跳过 ffprobe）"
    return {"message": msg, "done": total, "result": {
        "updated": updated, "added": added, "probed": probed, "skipped": skipped,
    }}


def _detail_for(media_id: int, title: dict):
    external_id = str(title.get("tmdb_id") or title.get("imdb_id") or "").strip()
    provider = str(title.get("scrape_provider") or "").strip() or None
    if not external_id:
        found = video_scrape.search_media(media_id, provider_name=provider, limit=5)
        candidates = found.get("candidates") or []
        if not candidates:
            raise ValueError("没有找到可匹配的刮削条目，请先手动刮削")
        external_id = str(candidates[0].get("external_id") or "").strip()
        provider = found.get("provider") or provider
    if not external_id:
        raise ValueError("没有可用的外部编号，请先手动刮削")
    return video_scrape.media_detail_diff(media_id, provider, external_id)["detail"]


def fill_artwork(media_id: int, kind: str, report=None, cancelled=None):
    """按条目现有刮削源补齐演员照片（kind=cast）或艺术图（kind=art）。"""
    if kind not in ("cast", "art"):
        raise ValueError("未知的补图类型")
    title = _title(media_id)
    media_type = title.get("media_type")
    root, _ = _media_root(media_id, media_type)
    if report:
        report(done=0, message="正在读取刮削详情…")
    detail = _detail_for(media_id, title)
    if cancelled and cancelled():
        return {"message": "已取消", "done": 0, "result": {}}
    if kind == "cast":
        requested = {"poster": False, "fanart": False, "banner": False,
                     "season": False, "thumb": False, "people": True}
        result = video_artwork.save_artwork(
            media_id, media_type, detail, images_requested=requested,
            overwrite=True, people_dir=root / "演员照片",
        )
        # 让详情页头像直接读本地照片（不再依赖远端代理）。
        people = {}
        for group in (detail.get("credits") or {}).values():
            for person in group or []:
                if person.get("_local_profile"):
                    people[str(person.get("name") or "")] = person["_local_profile"]
        with connect() as conn:
            for credit in conn.execute(
                "SELECT id,person_name FROM media_credits WHERE owner_type='title' AND owner_id=?",
                (media_id,),
            ).fetchall():
                local = people.get(credit["person_name"])
                if local:
                    conn.execute("UPDATE media_credits SET profile_path=? WHERE id=?",
                                 (local, credit["id"]))
        message = f"已为「{title['title']}」补齐 {result['people']} 张演员照片，保存在媒体目录的「演员照片」文件夹"
    else:
        requested = {"poster": True, "fanart": True, "banner": True,
                     "season": True, "thumb": True, "people": False}
        result = video_artwork.save_artwork(
            media_id, media_type, detail, images_requested=requested, overwrite=True,
        )
        message = f"已为「{title['title']}」写入 {len(result['written'])} 张海报/艺术图/剧照"
    if result.get("error"):
        raise ValueError(result["error"])
    return {"message": message, "done": 1, "result": {
        "written": len(result.get("written") or []), "people": result.get("people") or 0,
        "path": str(root),
    }}


def delete_title_media(media_id: int, confirm: str = "", report=None, cancelled=None):
    """把条目对应的目录移入废纸篓，并清理数据库索引。"""
    if confirm != "删除":
        raise ValueError("请输入「删除」确认")
    title = _title(media_id)
    media_type = title.get("media_type")
    root, _ = _media_root(media_id, media_type)
    target = root.resolve()
    with connect() as conn:
        source_roots = [Path(r["path"]).resolve() for r in conn.execute("SELECT path FROM sources")]
    safe_dir = any(target != src and src in target.parents for src in source_roots)
    if safe_dir:
        targets = [target]
    else:
        # 平铺在资源目录根下时不能删整块资源目录，只删索引引用的文件与同名词条。
        with connect() as conn:
            targets = video_duplicates._files_to_trash(conn, media_id, media_type)
    trashed = trash_paths(
        targets, report=report, cancelled=cancelled, workers=1,
        label="移到废纸篓",
        before={"title": title.get("title", ""), "title_id": media_id, "media_type": media_type},
    )
    errors = [f"{p}：{reason}" for p, reason in trashed["errors"]]
    if errors:
        # 有文件没进废纸篓时保留索引，避免数据库先删干净后文件还留在磁盘上变成孤儿。
        raise OSError("移入废纸篓失败：" + "；".join(errors[:5]))
    with connect() as conn:
        if media_type == "movie":
            conn.execute("DELETE FROM movie_files WHERE title_id=?", (media_id,))
        else:
            season_ids = [r[0] for r in conn.execute(
                "SELECT id FROM tv_seasons WHERE title_id=?", (media_id,)
            ).fetchall()]
            for season_id in season_ids:
                conn.execute("DELETE FROM tv_episodes WHERE season_id=?", (season_id,))
            conn.execute("DELETE FROM tv_episodes WHERE title_id=?", (media_id,))
            conn.execute("DELETE FROM tv_seasons WHERE title_id=?", (media_id,))
        for table in ("media_credits", "media_images", "media_subtitles", "media_match_logs"):
            conn.execute(
                f"DELETE FROM {table} WHERE owner_type='title' AND owner_id=?", (media_id,)
            )
        conn.execute("DELETE FROM media_themes WHERE title_id=?", (media_id,))
        conn.execute("DELETE FROM media_titles WHERE id=?", (media_id,))
    return {"ok": True, "trashed": trashed["deleted"], "path": str(target),
            "errors": [],
            "message": f"已把「{title['title']}」移入废纸篓并移除索引（{trashed['deleted']} 项）"}
