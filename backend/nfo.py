"""Emby-compatible NFO generation (design §8.2)."""
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from config import DATA_DIR
from db import connect, now
from video_artwork import _media_root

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
            ep_paths = {
                (r["season_number"], r["episode_number"]): r["path"]
                for r in conn.execute(
                    "SELECT season_number,episode_number,path FROM tv_episodes WHERE title_id=?",
                    (media_id,),
                )
                if r["path"]
            }
        for season in (detail or {}).get("seasons") or []:
            num = season.get("season_number")
            if num is None:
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
            for ep in season.get("episodes") or []:
                en = ep.get("episode_number")
                video_path = ep_paths.get((num, en))
                if not video_path:
                    continue
                write(Path(video_path).with_suffix(".nfo"), build_episode_nfo(ep))
    return written
