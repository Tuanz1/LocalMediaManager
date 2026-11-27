"""Emby-compatible NFO generation (design §8.2)."""
import os
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from config import DATA_DIR
from db import now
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
        write(root / "movie.nfo", build_movie_nfo(meta, detail))
    else:
        write(root / "tvshow.nfo", build_tvshow_nfo(meta, detail))
        for season in (detail or {}).get("seasons") or []:
            num = season.get("season_number")
            if num is None:
                continue
            season_dir = root / f"Season {int(num):02d}"
            target_dir = season_dir if season_dir.is_dir() else root
            sroot = ET.Element("season")
            _set(sroot, "seasonnumber", num)
            _set(sroot, "plot", season.get("overview"))
            ET.indent(sroot, space="  ")
            write(target_dir / "season.nfo", '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(sroot, encoding="unicode"))
    return written
