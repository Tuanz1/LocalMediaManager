"""系列电影海报墙的数据组装与归类切换。

- `list_franchises`：把 movie_franchises 与其成员电影聚合成海报墙卡片。
  系列自身 poster_path 为空（或文件不存在）时，回退到成员电影海报，
  前端可以直接用返回的 URL 取图。
- `set_media_kind`：在 movie / movie_series 之间切换条目归类。
"""
from pathlib import Path

from db import connect, now

KIND_VALUES = ("movie", "movie_series")
_MEMBER_TYPES = ("movie", "movie_series")
_SORT_ALIASES = {
    "name": "name", "title": "name",
    "year": "year",
    "count": "count", "movies": "count", "movie_count": "count",
}


def _year_range(members):
    """成员电影的首末年份：同日年份显示单个值，否则 2001-2011。"""
    years = []
    for member in members:
        raw = str(member.get("year") or "").strip()
        if raw[:4].isdigit():
            years.append(int(raw[:4]))
    if not years:
        return ""
    first, last = min(years), max(years)
    return str(first) if first == last else f"{first}-{last}"


def _first_poster_member(members, poster_ready):
    """按成员顺序取第一部有可显示海报的电影。"""
    for member in members:
        if not str(member.get("poster_path") or "").strip():
            continue
        if poster_ready is None or poster_ready(member):
            return member
    return None


def _series_poster(franchise, members, poster_ready):
    raw = str(franchise.get("poster_path") or "").strip()
    if raw:
        try:
            if Path(raw).is_file():
                return f"/api/media/franchises/{franchise['id']}/poster"
        except OSError:
            pass
    member = _first_poster_member(members, poster_ready)
    return f"/api/media/{member['id']}/poster" if member else ""


def _member_payload(member):
    has_poster = bool(str(member.get("poster_path") or "").strip())
    return {
        "id": member["id"],
        "title": member.get("title") or f"条目 {member['id']}",
        "year": member.get("year") or "",
        "poster_url": f"/api/media/{member['id']}/poster" if has_poster else "",
    }


def _franchise_name(franchise, members):
    name = str(franchise.get("name") or "").strip()
    if name:
        return name
    for member in members:
        collection = str(member.get("collection_name") or "").strip()
        if collection:
            return collection
    return f"系列 {franchise['id']}"


def _load_rows(conn):
    franchises = [dict(row) for row in conn.execute(
        "SELECT id, name, original_name, tmdb_collection_id, poster_path "
        "FROM movie_franchises ORDER BY id"
    ).fetchall()]
    members = {}
    rows = conn.execute(
        "SELECT id, franchise_id, title, year, poster_path, media_type, collection_name "
        "FROM media_titles "
        "WHERE franchise_id IS NOT NULL AND media_type IN ('movie','movie_series') "
        "ORDER BY CASE WHEN COALESCE(franchise_order, 0) > 0 THEN 0 ELSE 1 END, "
        "franchise_order, year, id"
    ).fetchall()
    for row in rows:
        item = dict(row)
        members.setdefault(item["franchise_id"], []).append(item)
    return franchises, members


def list_franchises(page=1, size=0, sort="name", order="asc", poster_ready=None):
    """返回系列电影海报墙数据；没有任何成员电影时返回空列表。

    poster_ready 是可选回调（入参为成员电影 dict），用于判断海报是否真的
    可显示；不传则只按 poster_path 是否为空判断。
    """
    with connect() as conn:
        franchises, members = _load_rows(conn)

    items = []
    for franchise in franchises:
        rows = members.get(franchise["id"]) or []
        if not rows:
            continue
        name = _franchise_name(franchise, rows)
        items.append({
            "id": franchise["id"],
            "name": name,
            "original_name": franchise.get("original_name") or "",
            "tmdb_collection_id": franchise.get("tmdb_collection_id") or "",
            "poster_url": _series_poster(franchise, rows, poster_ready),
            "movie_count": len(rows),
            "years": _year_range(rows),
            "movie_ids": [row["id"] for row in rows],
            "movies": [_member_payload(row) for row in rows],
            "_sort_name": name.casefold(),
            "_sort_year": _year_range(rows)[:4],
        })

    key = _SORT_ALIASES.get(str(sort or "name").lower(), "name")
    reverse = str(order or "asc").lower() == "desc"
    if key == "year":
        items.sort(key=lambda item: (item["_sort_year"], item["_sort_name"]), reverse=reverse)
    elif key == "count":
        items.sort(key=lambda item: (item["movie_count"], item["_sort_name"]), reverse=reverse)
    else:
        items.sort(key=lambda item: item["_sort_name"], reverse=reverse)

    total = len(items)
    for item in items:
        item.pop("_sort_name", None)
        item.pop("_sort_year", None)

    page = max(1, int(page or 1))
    size = int(size or 0)
    if size > 0:
        start = (page - 1) * size
        items = items[start:start + size]
    return {"items": items, "total": total}


def set_media_kind(media_id, kind):
    """切换电影的归类；返回更新后的 id / media_type。"""
    kind = str(kind or "").strip()
    if kind not in KIND_VALUES:
        raise ValueError("kind 只能是 movie 或 movie_series")
    with connect() as conn:
        row = conn.execute(
            "SELECT media_type FROM media_titles WHERE id=?", (media_id,)
        ).fetchone()
        if not row:
            raise LookupError("影视条目不存在")
        if row["media_type"] not in _MEMBER_TYPES:
            raise ValueError("只有电影条目支持系列归类")
        conn.execute(
            "UPDATE media_titles SET media_type=?, updated_at=? WHERE id=?",
            (kind, now(), media_id),
        )
        # updated_at 会改变列表缓存指纹；这里再清一次，避免同秒写入
        # 且恰好不是 MAX(updated_at) 时缓存短暂留在旧值。
        conn.execute("DELETE FROM media_list_cache")
    return {"id": int(media_id), "media_type": kind}
