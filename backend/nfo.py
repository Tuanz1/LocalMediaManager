"""Emby-compatible NFO generation (design §8.2)."""
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from config import DATA_DIR
from db import connect, get_settings, now
from video_artwork import _media_root
from video_scanner import is_remote_path

NFO_BACKUP_DIR = DATA_DIR / "backups" / "nfo"


def _atomic_write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".nfo-", suffix=".nfo")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _backup_if_manual(path: Path, manual: bool):
    if manual and path.exists():
        stamp = now().replace(":", "-")
        dest = NFO_BACKUP_DIR / stamp / path.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            dest.write_bytes(path.read_bytes())
        except Exception:
            pass


def _set(root, tag, value):
    if value in (None, "", 0):
        return
    el = ET.SubElement(root, tag)
    el.text = str(value)


def _split(value):
    if isinstance(value, list):
        return value
    return [x for x in str(value or "").split("|") if x]


def build_movie_nfo(meta, detail=None):
    root = ET.Element("movie")
    _set(root, "title", meta.get("title"))
    _set(root, "originaltitle", meta.get("original_title"))
    _set(root, "year", meta.get("year"))
    _set(root, "release-date", meta.get("release_date"))
    _set(root, "runtime", meta.get("runtime"))
    _set(root, "plot", meta.get("overview"))
    _set(root, "tagline", meta.get("tagline"))
    if meta.get("rating"):
        r = ET.SubElement(root, "rating")
        r.text = str(meta["rating"])
    _set(root, "mpaa", meta.get("certification"))
    for g in _split(meta.get("genres")):
        ET.SubElement(root, "genre").text = g
    for c in _split(meta.get("countries")):
        ET.SubElement(root, "country").text = c
    for s in _split(meta.get("studios")):
        ET.SubElement(root, "studio").text = s
    for a in _split(meta.get("languages")):
        ET.SubElement(root, "language").text = a
    for ident, val in (("tmdbid", meta.get("tmdb_id")), ("imdbid", meta.get("imdb_id"))):
        if val:
            ET.SubElement(root, "id", type=ident if ident == "imdbid" else "tmdb").text = str(val)
    credits = (detail or {}).get("credits") or {}
    for person in credits.get("crew") or []:
        if (person.get("job") or "").lower() == "director":
            ET.SubElement(root, "director").text = person.get("name", "")
    for person in (credits.get("cast") or [])[:30]:
        actor = ET.SubElement(root, "actor")
        ET.SubElement(actor, "name").text = person.get("name", "")
        if person.get("character"):
            ET.SubElement(actor, "role").text = person["character"]
        if person.get("_local_profile"):
            ET.SubElement(actor, "thumb").text = person["_local_profile"]
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")


def build_tvshow_nfo(meta, detail=None):
    root = ET.Element("tvshow")
    _set(root, "title", meta.get("title"))
    _set(root, "originaltitle", meta.get("original_title"))
    _set(root, "year", meta.get("year"))
    _set(root, "plot", meta.get("overview"))
    _set(root, "status", meta.get("status"))
    _set(root, "mpaa", meta.get("certification"))
    if meta.get("rating"):
        ET.SubElement(root, "rating").text = str(meta["rating"])
    for g in _split(meta.get("genres")):
        ET.SubElement(root, "genre").text = g
    for n in _split(meta.get("networks")):
        ET.SubElement(root, "studio").text = n
    for ident, val, typ in (("tmdbid", meta.get("tmdb_id"), "tmdb"), ("imdbid", meta.get("imdb_id"), "imdb")):
        if val:
            ET.SubElement(root, "id", type=typ).text = str(val)
    for season in (detail or {}).get("seasons") or []:
        if season.get("season_number"):
            ep = ET.SubElement(root, "season", number=str(season["season_number"]))
            ET.SubElement(ep, "name").text = season.get("name", "")
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")


def _season_dir(root, num):
    """Locate the real season folder instead of assuming 'Season 01'."""
    num = int(num)
    names = [f"Season {num}", f"Season {num:02d}", f"S{num:02d}",
             f"Season{num}", f"第{num}季", f"第{num:02d}季"]
    if num == 0:
        names += ["Specials", "Special", "Extras"]
    for name in names:
        candidate = root / name
        if candidate.is_dir():
            return candidate
    for candidate in root.iterdir():
        if candidate.is_dir() and re.search(rf"(?<!\d)0?{num}(?!\d)", candidate.name):
            return candidate
    return None


def build_episode_nfo(ep):
    """Build an Emby-compatible episodedetails document."""
    root = ET.Element("episodedetails")
    _set(root, "title", ep.get("name") or ep.get("title"))
    _set(root, "showtitle", ep.get("showtitle"))
    _set(root, "season", ep.get("season_number"))
    _set(root, "episode", ep.get("episode_number"))
    _set(root, "plot", ep.get("overview") or ep.get("plot"))
    _set(root, "aired", ep.get("air_date"))
    _set(root, "runtime", ep.get("runtime"))
    _set(root, "mpaa", ep.get("certification"))
    if ep.get("vote_average"):
        ET.SubElement(root, "rating").text = str(ep["vote_average"])
    for ident, typ in (("imdb_id", "imdb"), ("id", "tmdb")):
        if ep.get(ident):
            ET.SubElement(root, "uniqueid", type=typ).text = str(ep[ident])
    for person in (ep.get("credits") or {}).get("cast") or []:
        actor = ET.SubElement(root, "actor")
        ET.SubElement(actor, "name").text = person.get("name", "")
        if person.get("character"):
            ET.SubElement(actor, "role").text = person["character"]
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")


def generate_nfo(media_id, media_type, meta, detail=None, manual=False, overwrite=False):
    """Write NFO(s) for a title. Returns list of written paths.

    Conservative by default: an existing NFO is never overwritten unless
    ``overwrite=True``. This protects NFOs the user already has in the media
    directory (Emby/tmm generated) from being clobbered by a scrape.
    """
    root, sample = _media_root(media_type, media_id)
    if not root:
        return []
    written = []

    def write(path, text):
        if path.exists() and not overwrite:
            return  # preserve existing NFO
        _backup_if_manual(path, manual)
        _atomic_write(path, text)
        written.append(str(path))

    if media_type == "movie":
        # Match tinyMediaManager's {video filename}.nfo convention.  Writing
        # movie.nfo next to an existing tMM NFO would leave Emby with two
        # conflicting NFOs in the same directory.
        target = root / "movie.nfo"
        if sample:
            candidate = Path(sample).with_suffix(".nfo")
            if candidate.parent == root:
                target = candidate
        write(target, build_movie_nfo(meta, detail))
    else:
        write(root / "tvshow.nfo", build_tvshow_nfo(meta, detail))
        # Map season/episode numbers to the real on-disk filenames so episode
        # NFOs sit next to their videos and use the same base name.
        with connect() as conn:
            local_rows = [
                {
                    "season_number": r["season_number"], "episode_number": r["episode_number"],
                    "path": r["path"], "title": r["title"], "air_date": r["air_date"],
                    "runtime": r["runtime"], "duration": r["duration"],
                }
                for r in conn.execute(
                    "SELECT season_number,episode_number,path,title,air_date,runtime,duration "
                    "FROM tv_episodes WHERE title_id=?", (media_id,)
                )
            ]
            ep_paths = {
                (r["season_number"], r["episode_number"]): r["path"]
                for r in local_rows if r["path"]
            }
            row = conn.execute(
                "SELECT episode_order FROM media_titles WHERE id=?", (media_id,)
            ).fetchone()
            episode_order = (row["episode_order"] or "") if row else ""
            from episode_mapping import build_mapping
            key_map = build_mapping(detail, local_rows, episode_order, media_id, conn)
        absolute = episode_order == "absolute"

        # 网盘挂载上逐个写上千个 NFO 会产生上千次远端小文件写入，
        # 超过上限时只写剧集/季级 NFO。
        remote = is_remote_path(root)
        limit = int(get_settings().get("remote_nfo_limit") or 200)
        skip_episode_nfo = remote and len(ep_paths) > limit

        for season in (detail or {}).get("seasons") or []:
            num = season.get("season_number")
            if num is None:
                continue
            # 绝对集号只有第 1 季与之对应，其余 TMDB 季不生成 season.nfo
            if absolute and int(num) != 1:
                continue
            season_dir = _season_dir(root, num)
            if season_dir:
                sroot = ET.Element("season")
                _set(sroot, "seasonnumber", num)
                _set(sroot, "title", season.get("name"))
                _set(sroot, "plot", season.get("overview"))
                ET.indent(sroot, space="  ")
                write(
                    season_dir / "season.nfo",
                    '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(sroot, encoding="unicode"),
                )
            if skip_episode_nfo:
                continue
            for ep in season.get("episodes") or []:
                en = ep.get("episode_number")
                if not en:
                    continue
                video_path = ep_paths.get(key_map.get((int(num), int(en))))
                if not video_path:
                    continue
                write(Path(video_path).with_suffix(".nfo"), build_episode_nfo(ep))
    return written


def sync_existing_nfo_title(media_id, media_type, title_value):
    """把已刮削的中文片名同步到磁盘上已存在的 NFO 的 <title> 字段。

    generate_nfo 默认不覆盖已存在 NFO（保护用户自有元数据），但这样 Emby
    扫描磁盘读到的仍是旧片名（如 IMDb 英文名 / 重命名前的标题）。这里只改
    <title> 一个节点，其他字段（用户改过的简介、评分、演员）一律不动，
    刮削写入和命名整理后各调一次，确保 Emby 显示与刮削结果一致。
    """
    if not title_value:
        return []
    root, sample = _media_root(media_type, media_id)
    if not root:
        return []
    candidates = []
    if media_type == "movie":
        # tinyMediaManager 常见两种命名都要覆盖：
        #   片名.nfo（with_suffix）与 片名.mkv.nfo（full name）。
        # 只同步其中一种会让 Emby 优先读到另一种里的旧片名（如《明日边缘》
        # 的 <title>Kaminfeuer 4K</title> 残留在 片名.nfo，与《我不是药神》同源）。
        candidates.append(root / "movie.nfo")
        if sample:
            sample_path = Path(sample)
            for candidate in (sample_path.with_suffix(".nfo"),
                              sample_path.parent / f"{sample_path.name}.nfo"):
                if candidate.parent == root:
                    candidates.insert(0, candidate)
    else:
        candidates.append(root / "tvshow.nfo")
    # 去重并保持顺序，避免同一文件被写两次
    seen_candidates, unique = set(), []
    for c in candidates:
        key = str(c)
        if key not in seen_candidates:
            seen_candidates.add(key)
            unique.append(c)
    candidates = unique
    updated = []
    for path in candidates:
        if not path.is_file():
            continue
        try:
            tree = ET.parse(path)
            r = tree.getroot()
        except (OSError, ET.ParseError):
            continue
        cur = r.find("title")
        if cur is not None and (cur.text or "") == str(title_value):
            continue
        if cur is None:
            cur = ET.SubElement(r, "title")
        cur.text = str(title_value)
        try:
            ET.indent(r, space="  ")
            _atomic_write(path, '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(r, encoding="unicode"))
            updated.append(str(path))
        except OSError:
            continue
    return updated
