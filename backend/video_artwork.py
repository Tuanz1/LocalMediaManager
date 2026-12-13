"""Artwork download and NFO generation for video titles (design §8)."""
import hashlib
import os
import re
import tempfile
from pathlib import Path

from config import DATA_DIR
from db import connect, now
from path_guard import within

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
    source_root = Path(source["path"])
    # 文件不在数据源内时不要把图片写到挂载盘根，统一回落到数据源根。
    if not within(sample, source_root):
        return source_root, sample
    # Movie: the file's own parent is the title directory.
    if media_type == "movie":
        root = sample.parent
    else:
        # TV: step up past season folders *and* 网盘合集常见的按集数分区目录
        # （Season 01 (0001-0061) / 普码 1123-1173 / 海贼王…( 1-1122 )），
        # 否则海报会被写进季目录里，Emby 读不到。
        # 上溯必须止于数据源根，否则会误把 /Volumes/Media4T 当成剧集目录，
        # 把 poster.jpg / seasonNN-poster.jpg 直接丢在挂载盘根。
        from video_scanner import _dir_episode_info
        root = sample.parent
        for _ in range(3):
            season_number, episode_range = _dir_episode_info(root.name)
            if season_number is None and episode_range is None:
                break
            parent = root.parent
            if not within(parent, source_root):
                break
            root = parent
    return root if within(root, source_root) else source_root, sample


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


def save_artwork(media_id, media_type, detail, images_requested=None, overwrite=False,
                 provider=None, people_dir=None):
    """Download poster/fanart/banner/season posters/episode thumbs + people photos.

    ``people_dir`` 指定演员照片的落盘目录；默认仍写全局共享目录。
    ``images_requested['people'] = False`` 可只补艺术图、不抓演员照。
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
        # 分集剧照写到分集自己所在的目录（通常是 Season NN），
        # 只把公共的季海报留在剧集根目录，避免剧照又被堆在根目录里。
        # 命名按 Emby 文档：``{视频文件名}-thumb.jpg``，即与视频同名（含剧名与 SxxExx）。
        from episode_mapping import build_mapping

        episode_paths = {}
        absolute = False
        episode_order = ""
        with connect() as conn:
            trow = conn.execute(
                "SELECT episode_order FROM media_titles WHERE id=?", (media_id,)
            ).fetchone()
            episode_order = (trow["episode_order"] or "") if trow else ""
            absolute = episode_order == "absolute"
            local_rows = []
            for row in conn.execute(
                "SELECT season_number,episode_number,path,title,air_date,runtime,duration "
                "FROM tv_episodes WHERE title_id=?", (media_id,)
            ).fetchall():
                local_rows.append({
                    "season_number": row["season_number"], "episode_number": row["episode_number"],
                    "path": row["path"], "title": row["title"], "air_date": row["air_date"],
                    "runtime": row["runtime"], "duration": row["duration"],
                })
                if row["path"]:
                    episode_paths[(int(row["season_number"]), int(row["episode_number"]))] = Path(row["path"])
            key_map = build_mapping(detail, local_rows, episode_order, media_id, conn)
        from video_scanner import is_remote_path
        from db import get_settings
        thumb_limit = 0
        if is_remote_path(root):
            thumb_limit = int(get_settings().get("remote_thumb_limit") or 0)
        pending_thumbs = []
        for season in detail.get("seasons") or []:
            num = season.get("season_number")
            if num is None:
                continue
            num = int(num)
            # 绝对集号：TMDB 拆成多季，本地统一压在 Season 01，
            # 只有第 1 季对应本地目录，其他季不写季海报。
            local_season = 1 if absolute else num
            local_eps = [k for k in episode_paths if k[0] == local_season]
            if not local_eps:
                continue
            sp = season.get("poster_path")
            if wanted("season") and sp:
                # Emby 文档：seasonXX-poster 放剧集根目录；特别篇写作 season-specials-poster
                season_name = ("season-specials-poster.jpg" if num == 0
                               else f"season{num:02d}-poster.jpg")
                fetch(sp, root / season_name)
            if wanted("thumb"):
                for ep in season.get("episodes") or []:
                    en = ep.get("episode_number")
                    still = ep.get("still_path")
                    if not (en and still):
                        continue
                    target = key_map.get((num, int(en)))
                    video = episode_paths.get(target) if target else None
                    if not video:
                        # 没有对应的本地视频就不写剧照，避免在剧集根目录堆
                        # 一堆 S00E01-thumb.jpg 这类无主图片
                        continue
                    pending_thumbs.append((still, video.parent / (video.stem + "-thumb.jpg")))

        if pending_thumbs:
            if thumb_limit:
                pending_thumbs = [
                    item for item in pending_thumbs if not item[1].exists()
                ]
                if len(pending_thumbs) > thumb_limit:
                    # 跨季均匀抽样：让每个季/区段都有剧照，而不是只写前 N 集
                    step = len(pending_thumbs) / thumb_limit
                    pending_thumbs = [
                        pending_thumbs[int(i * step)] for i in range(thumb_limit)
                    ]
            for still, dest in pending_thumbs:
                fetch(still, dest)

    # People photos -> shared directory (or a per-title folder); record profile_path.
    credits = detail.get("credits") or {}
    people_root = Path(people_dir) if people_dir else PEOPLE_DIR
    if wanted("people"):
        people_root.mkdir(parents=True, exist_ok=True)
        for person in list(credits.get("cast") or [])[:30] + list(credits.get("crew") or [])[:10]:
            name = person.get("name")
            ppath = person.get("profile_path")
            if not name or not ppath:
                continue
            h = hashlib.md5(name.encode("utf-8")).hexdigest()[:16]
            dest = people_root / f"{h}.jpg"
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
