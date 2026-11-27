"""Artwork download and NFO generation for video titles (design §8)."""
import hashlib
import os
import re
import tempfile
from pathlib import Path

from config import DATA_DIR
from db import connect, now

PEOPLE_DIR = DATA_DIR / "artwork" / "people"
NFO_BACKUP_DIR = DATA_DIR / "backups" / "nfo"


def _media_root(media_type, media_id):
    """Return (root_dir, sample_path) for a title, from its files' absolute paths."""
    with connect() as conn:
        source = conn.execute(
            "SELECT s.path FROM sources s JOIN media_titles mt ON mt.source_id=s.id WHERE mt.id=?",
            (media_id,),
        ).fetchone()
        if media_type == "movie":
            f = conn.execute(
                "SELECT path FROM movie_files WHERE title_id=? ORDER BY id LIMIT 1", (media_id,)
            ).fetchone()
        else:
            f = conn.execute(
                "SELECT path FROM tv_episodes WHERE title_id=? ORDER BY season_number,episode_number LIMIT 1",
                (media_id,),
            ).fetchone()
    if not source or not f or not f["path"]:
        return None, None
    sample = Path(f["path"])
    # Movie: the file's own parent is the title directory.
    if media_type == "movie":
        root = sample.parent
    else:
        # TV: step up only when the parent really is a season folder.
        parent = sample.parent
        is_season_dir = bool(re.match(
            r"(?i)^(season\s*0?\d+|s\d{1,2}|specials|special|extras)$", parent.name
        ))
        root = parent.parent if is_season_dir else parent
    return root, sample


def _atomic_write(path: Path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".artwork-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _should_write(path: Path, overwrite=False):
    return overwrite or not path.exists() or path.stat().st_size == 0


def download_image(url, dest: Path, provider=None, overwrite=False):
    """Download an image atomically. Returns True when written."""
    if not url or not _should_write(dest, overwrite):
        return False
    if url.startswith("//"):
        url = "https:" + url
    content = None
    try:
        if provider and hasattr(provider, "fetch_bytes"):
            content = provider.fetch_bytes(url)
        if not content:
            import httpx
            with httpx.Client(timeout=15, follow_redirects=True) as client:
                resp = client.get(url)
                resp.raise_for_status()
                content = resp.content
    except Exception:
        return False
    if not content or len(content) < 128:
        return False
    _atomic_write(dest, content)
    return True


def save_artwork(media_id, media_type, detail, images_requested=None, overwrite=False, provider=None):
    """Download poster/fanart/banner/season posters/episode thumbs + people photos.

    Returns ``{"written": [...], "bytes": int, "people": int}``.
    """
    root, sample = _media_root(media_type, media_id)
    result = {"written": [], "bytes": 0, "people": 0}
    if not root:
        result["error"] = "无法定位媒体目录"
        return result
    detail = detail or {}
    images_requested = images_requested or {}

    def wanted(kind):
        if not images_requested:
            return True
        item = images_requested.get(kind)
        if item is None:
            return True
        return item.get("selected", True) if isinstance(item, dict) else bool(item)

    image_base = "https://image.tmdb.org/t/p/w780"

    def fetch(path, dest):
        if not path:
            return
        url = path if path.startswith("http") else image_base + path
        before = dest.stat().st_size if dest.exists() else 0
        if download_image(url, dest, provider, overwrite):
            result["written"].append(str(dest))
            result["bytes"] += dest.stat().st_size - before

    # Title-level images.
    if wanted("poster"):
        fetch(detail.get("poster_path") or detail.get("poster_url"), root / "poster.jpg")
    imgs = detail.get("images") or {}
    if wanted("fanart"):
        backdrops = imgs.get("backdrops") or []
        if backdrops:
            fetch(backdrops[0].get("file_path"), root / "fanart.jpg")
    if wanted("banner"):
        banners = imgs.get("logos") or []
        if banners and media_type == "tv":
            fetch(banners[0].get("file_path"), root / "banner.jpg")

    # TV season posters + episode thumbs.
    if media_type == "tv" and sample:
        for season in detail.get("seasons") or []:
            num = season.get("season_number")
            if num is None:
                continue
            sp = season.get("poster_path")
            if wanted("season") and sp:
                # Match tinyMediaManager / Emby naming (dash, not dot).
                fetch(sp, root / f"season{int(num):02d}-poster.jpg")
            if wanted("thumb"):
                for ep in season.get("episodes") or []:
                    en = ep.get("episode_number")
                    still = ep.get("still_path")
                    if en and still:
                        fetch(still, root / f"S{int(num):02d}E{int(en):02d}-thumb.jpg")

    # People photos -> shared directory; record profile_path in credits (M2-3).
    credits = detail.get("credits") or {}
    PEOPLE_DIR.mkdir(parents=True, exist_ok=True)
    for person in list(credits.get("cast") or [])[:30] + list(credits.get("crew") or [])[:10]:
        name = person.get("name")
        ppath = person.get("profile_path")
        if not name or not ppath:
            continue
        h = hashlib.md5(name.encode("utf-8")).hexdigest()[:16]
        dest = PEOPLE_DIR / f"{h}.jpg"
        url = ppath if ppath.startswith("http") else "https://image.tmdb.org/t/p/w185" + ppath
        if download_image(url, dest, provider, overwrite):
            person["_local_profile"] = str(dest)
            result["people"] += 1

    # Record images in DB.
    with connect() as conn:
        for written in result["written"]:
            p = Path(written)
            kind = "poster" if p.name == "poster.jpg" else (
                "fanart" if p.name == "fanart.jpg" else (
                    "banner" if p.name == "banner.jpg" else "other"))
            conn.execute(
                "INSERT INTO media_images(owner_type,owner_id,image_type,local_path,selected,source_url) "
                "VALUES('title',?,?,?,1,?)",
                (media_id, kind, written, ""),
            )
    return result
