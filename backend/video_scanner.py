"""Video directory scanning, filename parsing and technical probing."""
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from config import FFPROBE_BIN, VIDEO_EXTENSIONS
from db import connect, now

TOKEN_PATTERNS = (
    r"[Ss](\d{1,2})[ ._-]*[Ee](\d{1,4})",
    r"(\d{1,2})[xX](\d{1,4})",
    r"[Ss]eason\s*(\d{1,2}).*?[Ee]pisode\s*(\d{1,4})",
    r"第\s*(\d{1,2})\s*季\s*第\s*(\d{1,4})\s*集",
)

TECH_TOKENS = (
    "2160p", "4k", "1080p", "720p", "480p", "hdr10", "hdr", "dv",
    "dolby vision", "x264", "x265", "h264", "h265", "hevc", "av1",
    "xvid", "bluray", "bdrip", "web-dl", "webdl", "webrip", "hdtv",
    "pdtv", "dvdrip", "remux", "repack", "proper", "extended",
    "uncut", "remastered", "directors cut", "director's cut",
    "special edition", "theatrical", "limited", "internal", "amzn",
    "nf", "dsnp", "hmax", "atc",
)


def normalize_title(value):
    value = re.sub(r"[._]+", " ", value or "")
    value = re.sub(r"\s+", " ", value).strip(" -[]()")
    return value


def parse_video_name(name):
    """Parse title, year, season/episode and technical hints from a filename."""
    stem = Path(name).stem
    year_match = re.search(r"(?<!\d)(19|20)\d{2}(?!\d)", stem)
    year = year_match.group(0) if year_match else ""

    season = episode = 0
    token_match = None
    for pattern in TOKEN_PATTERNS:
        match = re.search(pattern, stem, re.I)
        if match:
            season = int(match.group(1))
            episode = int(match.group(2))
            token_match = match
            break
    if not episode:
        cn = re.search(r"第\s*(\d{1,4})\s*集", stem)
        if cn:
            season, episode = 1, int(cn.group(1))
            token_match = cn

    cleaned = stem
    cleaned = re.sub(r"^\[[^\]]+\]\s*", "", cleaned)
    for pattern in TOKEN_PATTERNS:
        cleaned = re.sub(pattern, " ", cleaned, flags=re.I)
    cleaned = re.sub(r"(?<!\d)(19|20)\d{2}(?!\d)", " ", cleaned)
    for token in TECH_TOKENS:
        cleaned = re.sub(re.escape(token), " ", cleaned, flags=re.I)
    cleaned = re.sub(r"-+", " ", cleaned)
    cleaned = normalize_title(cleaned)
    title = cleaned or normalize_title(stem)

    resolution = ""
    if re.search(r"\b(2160p|4k)\b", stem, re.I):
        resolution = "2160p"
    elif re.search(r"\b1080p\b", stem, re.I):
        resolution = "1080p"
    elif re.search(r"\b720p\b", stem, re.I):
        resolution = "720p"
    elif re.search(r"\b480p\b", stem, re.I):
        resolution = "480p"

    codec = ""
    if re.search(r"\b(x265|h265|hevc)\b", stem, re.I):
        codec = "HEVC"
    elif re.search(r"\b(x264|h264|avc)\b", stem, re.I):
        codec = "H.264"
    elif re.search(r"\bav1\b", stem, re.I):
        codec = "AV1"
    elif re.search(r"\bxvid\b", stem, re.I):
        codec = "XviD"

    hdr = ""
    if re.search(r"\b(dv|dolby vision)\b", stem, re.I):
        hdr = "Dolby Vision"
    elif re.search(r"\bhdr10\b", stem, re.I):
        hdr = "HDR10"
    elif re.search(r"\bhdr\b", stem, re.I):
        hdr = "HDR"

    edition = ""
    for token in ("director's cut", "directors cut", "extended", "uncut",
                  "remastered", "special edition", "theatrical", "limited"):
        if token in stem.lower():
            edition = token.title()
            break

    source_tag = ""
    for token in ("bluray", "bdrip", "web-dl", "webdl", "webrip", "hdtv",
                  "pdtv", "dvdrip", "remux"):
        if token in stem.lower():
            source_tag = token.upper()
            break

    group_match = re.search(r"\[([^\]]+)\]\s*$", stem)
    if not group_match and not source_tag:
        group_match = re.search(r"-([A-Za-z0-9_]+)$", stem)
    group_tag = group_match.group(1) if group_match else ""

    # 剧集场景：季集标记之前的部分是剧名提示，之后的部分是分集标题
    show_hint = ""
    episode_title = ""
    if token_match:
        prefix = re.sub(r"^\[[^\]]+\]\s*", "", stem[:token_match.start()])
        prefix = re.sub(r"(?<!\d)(19|20)\d{2}(?!\d)", " ", prefix)
        show_hint = normalize_title(prefix)
        tail = stem[token_match.end():]
        tail = re.sub(r"^[\s._-]+", "", tail)
        for token in TECH_TOKENS:
            tail = re.sub(re.escape(token), " ", tail, flags=re.I)
        tail = re.sub(r"-\s*[A-Za-z0-9_]+$", "", tail)
        episode_title = normalize_title(tail)

    return {
        "title": title,
        "year": year,
        "season": season,
        "episode": episode,
        "show_hint": show_hint,
        "episode_title": episode_title,
        "resolution": resolution,
        "codec": codec,
        "hdr": hdr,
        "edition": edition,
        "source_tag": source_tag,
        "group_tag": group_tag,
    }


def find_ffprobe():
    bundled = Path(FFPROBE_BIN)
    if bundled.exists():
        return str(bundled)
    return shutil.which("ffprobe")


def _rate(value):
    if not value or "/" not in str(value):
        return ""
    try:
        numerator, denominator = str(value).split("/", 1)
        denominator = float(denominator)
        return str(round(float(numerator) / denominator, 3)) if denominator else ""
    except (TypeError, ValueError):
        return ""


def probe_video(path):
    """Return technical info via ffprobe. Missing ffprobe is non-fatal."""
    executable = find_ffprobe()
    if not executable:
        return {}
    try:
        proc = subprocess.run(
            [executable, "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {}
        data = json.loads(proc.stdout)
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        audios = [s for s in streams if s.get("codec_type") == "audio"]
        subs = [s for s in streams if s.get("codec_type") == "subtitle"]
        fmt = data.get("format") or {}
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        resolution = ""
        if height:
            resolution = f"{height}p"
            if width >= 3800 or height >= 2160:
                resolution = "2160p"
        first_audio = audios[0] if audios else {}
        return {
            "format": (fmt.get("format_name") or "").split(",")[0],
            "resolution": resolution,
            "codec": (video.get("codec_name") or "").upper(),
            "frame_rate": _rate(video.get("r_frame_rate") or video.get("avg_frame_rate")),
            "audio_codec": (first_audio.get("codec_name") or "").upper(),
            "audio_channels": str(first_audio.get("channels") or ""),
            "bitrate": int(fmt.get("bit_rate") or video.get("bit_rate") or 0),
            "duration": float(fmt.get("duration") or video.get("duration") or 0),
            "stream_subtitle_count": len(subs),
            "width": width,
            "height": height,
        }
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired):
        return {}


def _technical(parsed, probe, path, stat):
    values = {
        "format": path.suffix.lower().lstrip("."),
        "resolution": parsed["resolution"],
        "codec": parsed["codec"],
        "hdr": parsed["hdr"],
        "audio_codec": "",
        "audio_channels": "",
        "frame_rate": "",
        "bitrate": 0,
        "duration": 0,
        "edition": parsed["edition"],
        "source_tag": parsed["source_tag"],
        "group_tag": parsed["group_tag"],
        "size": stat.st_size,
        "mtime": stat.st_mtime,
    }
    for key in ("format", "resolution", "codec", "audio_codec", "audio_channels",
                "frame_rate", "bitrate", "duration"):
        if probe.get(key):
            values[key] = probe[key]
    return values


def _upsert_title(conn, source_id, media_key, media_type, title, year, rel_path):
    row = conn.execute(
        "SELECT * FROM media_titles WHERE source_id=? AND media_key=?",
        (source_id, media_key),
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE media_titles SET title=?, year=?, updated_at=? WHERE id=?",
            (title, year, now(), row["id"]),
        )
        return row["id"], row["scraped"], row["poster_path"], row["fanart_path"], row["banner_path"]
    cur = conn.execute(
        "INSERT INTO media_titles(source_id, media_key, media_type, title, year, updated_at) "
        "VALUES(?,?,?,?,?,?)",
        (source_id, media_key, media_type, title, year, now()),
    )
    return cur.lastrowid, 0, "", "", ""


def parse_tv_path(rel_path, parsed=None):
    """按目录结构解析剧集信息：目录名优先，文件名分集标题作为补充。"""
    parsed = parsed or parse_video_name(Path(rel_path).name)
    parts = [p for p in Path(rel_path).parts if p and p != "."]
    parents = list(parts[:-1])
    season_from_dir = 0
    if parents:
        last = parents[-1]
        match = re.search(r"(?:season\s*|[Ss])(\d{1,2})", last, re.I)
        if match and (match.group(0).lower().startswith("season")
                      or re.fullmatch(r"[Ss]\d{1,2}", match.group(0))):
            season_from_dir = int(match.group(1))
            parents = parents[:-1]

    show_dir = parents[-1] if parents else ""
    title = parsed.get("show_hint") or parsed.get("title") or ""
    year = parsed.get("year", "")
    if show_dir and not re.fullmatch(r"(?:season[\s._-]*)?\d{1,2}", show_dir, re.I):
        match = re.search(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]\s*$", show_dir)
        if not match:
            match = re.search(r"[\s._-]((?:19|20)\d{2})\s*$", show_dir)
        if match:
            year = match.group(1)
            show_dir = show_dir[:match.start()]
        candidate = normalize_title(show_dir)
        if candidate:
            title = candidate

    info = dict(parsed)
    info.update({
        "title": normalize_title(title) or "未知剧集",
        "year": year,
        "season": parsed.get("season") or season_from_dir or 1,
        "episode": parsed.get("episode") or 0,
        "episode_title": parsed.get("episode_title", ""),
    })
    return info


def regroup_tv_titles(source_id=None, report=None):
    """重新按剧集目录聚合已有电视条目，修复“每集一部剧”的历史索引。"""
    with connect() as conn:
        sql = (
            "SELECT te.id AS episode_id, te.rel_path, te.title_id, te.season_number, "
            "te.episode_number, te.season_id FROM tv_episodes te "
            "JOIN media_titles mt ON mt.id=te.title_id WHERE mt.media_type='tv'"
        )
        params = []
        if source_id:
            sql += " AND te.source_id=?"
            params.append(source_id)
        rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]

    total = len(rows)
    if report:
        report(total=total, done=0, message=f"重新归类 {total} 个分集")
    groups = {}
    for index, row in enumerate(rows, 1):
        info = parse_tv_path(row["rel_path"])
        key = "tv:" + normalize_title(info["title"]).lower() + "|" + info["year"]
        group = groups.setdefault(key, {
            "title": info["title"], "year": info["year"], "source_id": None, "items": [],
        })
        group["items"].append((row, info))
        if report and index % 50 == 0:
            report(done=index, message=f"分析剧集 {index}/{total}")

    merged = 0
    created = 0
    with connect() as conn:
        for key, group in groups.items():
            target = conn.execute(
                "SELECT * FROM media_titles WHERE media_key=? AND media_type='tv'", (key,)
            ).fetchone()
            if target:
                title_id = target["id"]
                conn.execute(
                    "UPDATE media_titles SET title=?, year=?, updated_at=? WHERE id=?",
                    (group["title"], group["year"], now(), title_id),
                )
            else:
                first_source = group["items"][0][0]
                source = conn.execute(
                    "SELECT source_id FROM tv_episodes WHERE id=?", (first_source["episode_id"],)
                ).fetchone()
                cur = conn.execute(
                    "INSERT INTO media_titles(source_id,media_key,media_type,title,year,updated_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (source["source_id"] if source else 0, key, "tv",
                     group["title"], group["year"], now()),
                )
                title_id = cur.lastrowid
                created += 1

            season_ids = {}
            for row, info in group["items"]:
                season_number = info["season"] or row["season_number"] or 1
                episode_number = info["episode"] or row["episode_number"]
                if season_number not in season_ids:
                    season = conn.execute(
                        "SELECT id FROM tv_seasons WHERE title_id=? AND season_number=?",
                        (title_id, season_number),
                    ).fetchone()
                    if season:
                        season_id = season["id"]
                    else:
                        cur = conn.execute(
                            "INSERT INTO tv_seasons(title_id,season_number,updated_at) VALUES(?,?,?)",
                            (title_id, season_number, now()),
                        )
                        season_id = cur.lastrowid
                    season_ids[season_number] = season_id
                conn.execute(
                    "UPDATE tv_episodes SET title_id=?,season_id=?,season_number=?,episode_number=?,"
                    "title=CASE WHEN ?='' THEN title ELSE ? END WHERE id=?",
                    (title_id, season_ids[season_number], season_number, episode_number,
                     info["episode_title"], info["episode_title"], row["episode_id"]),
                )
                if row["title_id"] != title_id:
                    merged += 1

        conn.execute(
            "UPDATE tv_seasons SET episode_count=(SELECT COUNT(*) FROM tv_episodes te "
            "WHERE te.season_id=tv_seasons.id)"
        )
        conn.execute("DELETE FROM tv_seasons WHERE episode_count=0")
        conn.execute(
            "UPDATE media_titles SET season_count=(SELECT COUNT(*) FROM tv_seasons ts "
            "WHERE ts.title_id=media_titles.id), episode_count=(SELECT COUNT(*) FROM tv_episodes te "
            "WHERE te.title_id=media_titles.id) WHERE media_type='tv'"
        )
        conn.execute("DELETE FROM media_titles WHERE media_type='tv' AND episode_count=0")

    if report:
        report(done=total, message=f"重新归类完成：{len(groups)} 部剧集")
    return {
        "total": total, "shows": len(groups), "created": created,
        "merged": merged, "errors": [],
    }


def scan_video_source(source_id, root, report=None, cancelled=None):
    """Scan one movie or TV source. Returns counts and errors."""
    root = Path(root)
    with connect() as conn:
        source = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
    if not source:
        return {"added": 0, "updated": 0, "removed": 0, "errors": ["数据源不存在"], "total": 0}

    media_type = source["media_type"] if source["media_type"] in ("movie", "tv") else "movie"
    min_size = float(source["min_size_mb"] or 0) * 1024 * 1024
    excludes = [x.strip().lower() for x in (source["exclude_patterns"] or "").split(",") if x.strip()]

    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for filename in filenames:
            if Path(filename).suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            lowered = filename.lower()
            if any(word in lowered for word in excludes):
                continue
            path = Path(dirpath) / filename
            try:
                if min_size and path.stat().st_size < min_size:
                    continue
            except OSError:
                pass
            files.append(path)

    total = len(files)
    added = updated = removed = 0
    errors = []
    seen = set()
    interrupted = False

    with connect() as conn:
        if media_type == "movie":
            existing = {r["path"]: dict(r) for r in conn.execute(
                "SELECT id,path,mtime,size FROM movie_files WHERE source_id=?", (source_id,)
            )}
        else:
            existing = {r["path"]: dict(r) for r in conn.execute(
                "SELECT id,path,mtime,size FROM tv_episodes WHERE source_id=?", (source_id,)
            )}

    for index, path in enumerate(files, 1):
        if cancelled and cancelled():
            interrupted = True
            break
        try:
            stat = path.stat()
            path_str = str(path)
            seen.add(path_str)
            old = existing.get(path_str)
            if old and abs(old["mtime"] - stat.st_mtime) < 0.001 and old["size"] == stat.st_size:
                if report:
                    report(done=index, message=f"扫描 {index}/{total}")
                continue

            parsed = parse_video_name(path.name)
            probe = probe_video(path)
            tech = _technical(parsed, probe, path, stat)
            rel_path = str(path.relative_to(root))
            has_nfo = 1 if (path.parent / f"{path.stem}.nfo").exists() or (path.parent / "movie.nfo").exists() else 0
            subtitle_exts = {".srt", ".ass", ".ssa", ".sub", ".vtt"}
            has_subtitle = 1 if any(p.suffix.lower() in subtitle_exts for p in path.parent.iterdir()) else 0

            with connect() as conn:
                if media_type == "movie":
                    media_key = "movie:" + rel_path
                    title_id, scraped, poster, fanart, banner = _upsert_title(
                        conn, source_id, media_key, "movie", parsed["title"], parsed["year"], rel_path
                    )
                    values = (
                        title_id, source_id, path_str, rel_path, tech["mtime"], tech["size"],
                        tech["format"], tech["resolution"], tech["codec"], tech["hdr"],
                        tech["audio_codec"], tech["audio_channels"], tech["frame_rate"],
                        tech["bitrate"], tech["duration"], tech["edition"], tech["source_tag"],
                        tech["group_tag"], has_nfo, has_subtitle, scraped, now(),
                    )
                    if old:
                        conn.execute(
                            "UPDATE movie_files SET title_id=?,rel_path=?,mtime=?,size=?,format=?,"
                            "resolution=?,codec=?,hdr=?,audio_codec=?,audio_channels=?,frame_rate=?,"
                            "bitrate=?,duration=?,edition=?,source_tag=?,group_tag=?,has_nfo=?,"
                            "has_subtitle=?,scraped=?,updated_at=? WHERE id=?",
                            values[:1] + values[3:] + (old["id"],),
                        )
                        updated += 1
                    else:
                        conn.execute(
                            "INSERT INTO movie_files(title_id,source_id,path,rel_path,mtime,size,format,"
                            "resolution,codec,hdr,audio_codec,audio_channels,frame_rate,bitrate,duration,"
                            "edition,source_tag,group_tag,has_nfo,has_subtitle,scraped,updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            values,
                        )
                        added += 1
                else:
                    tv_info = parse_tv_path(rel_path, parsed)
                    title_key = "tv:" + normalize_title(tv_info["title"]).lower() + "|" + tv_info["year"]
                    title_id, scraped, poster, fanart, banner = _upsert_title(
                        conn, source_id, title_key, "tv", tv_info["title"], tv_info["year"], rel_path
                    )
                    season_number = tv_info["season"] or 1
                    episode_number = tv_info["episode"]
                    season_row = conn.execute(
                        "SELECT id FROM tv_seasons WHERE title_id=? AND season_number=?",
                        (title_id, season_number),
                    ).fetchone()
                    if season_row:
                        season_id = season_row["id"]
                    else:
                        cur = conn.execute(
                            "INSERT INTO tv_seasons(title_id,season_number,updated_at) VALUES(?,?,?)",
                            (title_id, season_number, now()),
                        )
                        season_id = cur.lastrowid
                    values = (
                        title_id, season_id, source_id, season_number, episode_number,
                        tv_info["episode_title"] or parsed["title"], path_str, rel_path, tech["mtime"], tech["size"],
                        tech["format"], tech["resolution"], tech["codec"], tech["hdr"],
                        tech["audio_codec"], tech["audio_channels"], tech["frame_rate"],
                        tech["bitrate"], tech["duration"], has_nfo, has_subtitle, scraped, now(),
                    )
                    if old:
                        update_values = [values[i] for i in (
                            0, 1, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13,
                            14, 15, 16, 17, 18, 19, 20, 21, 22,
                        )]
                        conn.execute(
                            "UPDATE tv_episodes SET title_id=?,season_id=?,season_number=?,episode_number=?,"
                            "title=?,rel_path=?,mtime=?,size=?,format=?,resolution=?,codec=?,hdr=?,"
                            "audio_codec=?,audio_channels=?,frame_rate=?,bitrate=?,duration=?,has_nfo=?,"
                            "has_subtitle=?,scraped=?,updated_at=? WHERE id=?",
                            update_values + [old["id"]],
                        )
                        updated += 1
                    else:
                        conn.execute(
                            "INSERT INTO tv_episodes(title_id,season_id,source_id,season_number,episode_number,"
                            "title,path,rel_path,mtime,size,format,resolution,codec,hdr,audio_codec,"
                            "audio_channels,frame_rate,bitrate,duration,has_nfo,has_subtitle,scraped,updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            values,
                        )
                        added += 1
        except Exception as exc:
            errors.append(f"{path}: {exc}")
        if report:
            report(done=index, message=f"扫描 {index}/{total}")

    if not interrupted:
        with connect() as conn:
            if media_type == "movie":
                stale = [r["id"] for r in conn.execute("SELECT id,path FROM movie_files WHERE source_id=?", (source_id,)) if r["path"] not in seen]
                if stale:
                    conn.executemany("DELETE FROM movie_files WHERE id=?", [(i,) for i in stale])
                    removed += len(stale)
                conn.execute(
                    "UPDATE media_titles SET file_count=(SELECT COUNT(*) FROM movie_files WHERE title_id=media_titles.id) "
                    "WHERE media_type='movie' AND source_id=?", (source_id,)
                )
                conn.execute("DELETE FROM media_titles WHERE media_type='movie' AND source_id=? AND file_count=0", (source_id,))
            else:
                stale = [r["id"] for r in conn.execute("SELECT id,path FROM tv_episodes WHERE source_id=?", (source_id,)) if r["path"] not in seen]
                if stale:
                    conn.executemany("DELETE FROM tv_episodes WHERE id=?", [(i,) for i in stale])
                    removed += len(stale)
                conn.execute(
                    "UPDATE tv_seasons SET episode_count=(SELECT COUNT(*) FROM tv_episodes WHERE season_id=tv_seasons.id) "
                    "WHERE title_id IN (SELECT id FROM media_titles WHERE source_id=?)", (source_id,)
                )
                conn.execute("DELETE FROM tv_seasons WHERE episode_count=0")
                conn.execute(
                    "UPDATE media_titles SET season_count=(SELECT COUNT(*) FROM tv_seasons WHERE title_id=media_titles.id), "
                    "episode_count=(SELECT COUNT(*) FROM tv_episodes WHERE title_id=media_titles.id) "
                    "WHERE media_type='tv' AND source_id=?", (source_id,)
                )
                conn.execute("DELETE FROM media_titles WHERE media_type='tv' AND source_id=? AND episode_count=0", (source_id,))
            conn.execute("UPDATE sources SET last_scan_at=? WHERE id=?", (now(), source_id))

    return {
        "added": added, "updated": updated, "removed": removed,
        "errors": errors, "total": total, "media_type": media_type,
    }
