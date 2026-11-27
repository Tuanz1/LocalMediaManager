"""Video scraping orchestration: query building, scoring and detail diffing (M2).

This module is the service layer between providers (fetch only) and the write
layer (M2-3/M2-5). It never mutates the database.
"""
import json
import re
from difflib import SequenceMatcher

from db import connect, get_settings, row_to_dict
from video_scanner import normalize_title, parse_tv_path
import video_providers as vp


ARTICLES = re.compile(r"^(the|a|an)\s+", re.I)
PUNCT = re.compile(r"[！？：；（）【】《》〈〉「」『』“”‘’，。、·\-—_\s]+")


def normalize_video_title(value):
    """Normalize a title for fuzzy matching (design §4.3).

    1. . _ -> space; 2. strip tech tokens; 3. full-width punctuation;
    4. lowercase + strip articles for auxiliary comparison.
    """
    value = re.sub(r"[._]+", " ", value or "")
    # Tech markers copied from the scanner so search strings stay clean.
    for token in ("2160p", "4k", "1080p", "720p", "480p", "hdr10", "hdr", "dv",
                  "x264", "x265", "h264", "h265", "hevc", "bluray", "bdrip",
                  "web-dl", "webdl", "webrip", "hdtv", "remux", "remastered"):
        value = re.sub(r"\b" + re.escape(token) + r"\b", " ", value, flags=re.I)
    value = PUNCT.sub("", value)
    value = re.sub(r"\s+", " ", value).strip().lower()
    return value


def _similarity(a, b):
    na, nb = normalize_video_title(a), normalize_video_title(b)
    if not na or not nb:
        return 0.0
    base = SequenceMatcher(None, na, nb).ratio()
    # Auxiliary: compare with leading article removed (helps "The Matrix").
    aa, bb = ARTICLES.sub("", na), ARTICLES.sub("", nb)
    if aa and bb:
        base = max(base, SequenceMatcher(None, aa, bb).ratio())
    return base


def clean_search_title(value):
    """Strip leftover technical/codec tokens from an M1-parsed title.

    Scanned titles sometimes keep fragments like ``示例 ( ) AAC`` or ``.1080p``.
    Search queries must be clean or TMDB/mock matching degrades.
    """
    value = re.sub(r"[._]+", " ", value or "")
    # Drop parenthesized years like "(2004)" / "（2008）" before other cleanup;
    # otherwise strip() would remove only the closing paren and leave "(2004".
    value = re.sub(r"[（(]\s*(19|20)\d{2}\s*[)）]", " ", value)
    value = re.sub(r"[（(]\s*[)）]", " ", value)  # empty parentheses
    value = re.sub(r"[《》〈〉「」『』]", " ", value)
    for token in ("aac", "flac", "mp3", "ac3", "eac3", "dts", "dtshd", "truehd", "atmos", "ddp",
                  "2160p", "4k", "1080p", "720p", "480p", "hdr10", "hdr",
                  "x264", "x265", "h264", "h265", "hevc", "bluray", "bdrip",
                  "web-dl", "webdl", "webrip", "hdtv", "remux"):
        value = re.sub(r"\b" + re.escape(token) + r"\b", " ", value, flags=re.I)
    value = re.sub(r"\s+", " ", value).strip(" -()（）")
    return value


def search_query_variants(local, media=None):
    """Return progressively simpler search strings.

    TMDB full-text search often returns zero hits when a year is appended,
    while the bare title matches perfectly.  Try the composed query first,
    then the cleaned title with the year stripped, then original/local titles.
    """
    media = media or {}
    raw = [local.get("query"), local.get("clean_title"),
           media.get("title"), media.get("original_title")]
    out = []
    for value in raw:
        q = clean_search_title(value or "")
        q = re.sub(r"\s+(?:19|20)\d{2}$", "", q).strip()
        if q and q.lower() not in [x.lower() for x in out]:
            out.append(q)
    return out


def build_query(media_row):
    """Build (query, year, imdb_id, season_count) from a media_titles row."""
    row = media_row or {}
    rel = row.get("episode_path") or row.get("sample_path") or row.get("title") or ""
    year = str(row.get("year") or "")
    if row.get("media_type") == "tv" and rel:
        info = parse_tv_path(rel)
        title = info.get("title") or row.get("title") or ""
        if info.get("year") and not year:
            year = info["year"]
    else:
        title = row.get("title") or ""
    title = clean_search_title(title)
    # Include the year so providers (real + mock) can disambiguate same-name works.
    query = f"{title} {year}".strip() if year else title
    return {
        "query": query,
        "clean_title": title,
        "year": year,
        "imdb_id": row.get("imdb_id") or "",
        "season_count": int(row.get("season_count") or 0),
    }


def score_candidate(local, candidate):
    """Score a candidate 0-100 against a local media row (design §4.1).

    Returns dict with ``score`` and human-readable ``reasons``.
    """
    local = local or {}
    cand = candidate or {}
    score = 0.0
    reasons = []

    # 标题 45
    sim = _similarity(local.get("clean_title") or local.get("query") or local.get("title"), cand.get("title"))
    title_pts = round(45 * sim, 1)
    score += title_pts
    reasons.append(f"标题 {sim:.2f}")

    # 年份 20
    ly, cy = str(local.get("year") or ""), str(cand.get("year") or "")
    year_pts = 0
    if ly and cy:
        try:
            diff = abs(int(ly) - int(cy))
            year_pts = 20 if diff == 0 else (12 if diff == 1 else (5 if diff == 2 else 0))
        except Exception:
            year_pts = 0
    score += year_pts
    if year_pts:
        reasons.append(f"年份{ '一致' if year_pts == 20 else '接近'}")

    # 地区/语言 15
    lang = (local.get("tmdb_language") or get_settings().get("tmdb_language") or "zh-CN")
    origin = cand.get("origin_country") or []
    orig_lang = cand.get("original_language") or ""
    region_pts = 0
    if lang.startswith("zh") and any(c in ("CN", "HK", "TW", "SG") for c in origin):
        region_pts = 15
        reasons.append("地区命中中文圈")
    elif orig_lang:
        region_pts = 10
        reasons.append(f"原语言 {orig_lang}")
    score += region_pts

    # 外部 ID 命中 10
    imdb_local = local.get("imdb_id") or ""
    if imdb_local and imdb_local == (cand.get("imdb_id") or ""):
        score += 10
        reasons.append("IMDb ID 命中")

    # 类型/季集结构 10
    if local.get("media_type") == "tv":
        local_seasons = int(local.get("season_count") or 0)
        cand_seasons = len(cand.get("seasons") or []) or int(cand.get("season_count") or 0)
        if local_seasons and cand_seasons and abs(local_seasons - cand_seasons) <= 1:
            score += 10
            reasons.append("季数接近")
    elif cand.get("collection_id"):
        score += 5
        reasons.append("含系列信息")

    # A missing year must not make a perfect title match impossible to pass.
    # Rescale over the dimensions that were actually available (year = 20 pts).
    if not (ly and cy):
        ceiling = 70 if local.get("media_type") == "tv" else 65
        score = score * 100.0 / ceiling
        reasons.append("年份缺失，按可用项折算")
    return {"score": round(min(100.0, score), 1), "reasons": " · ".join(reasons)}


def ranked_candidates(local, candidates):
    """Attach score/reasons to each candidate and sort descending."""
    out = []
    for cand in candidates or []:
        item = dict(cand)
        scored = score_candidate(local, cand)
        item["score"] = scored["score"]
        item["reasons"] = scored["reasons"]
        out.append(item)
    out.sort(key=lambda x: x.get("score", 0), reverse=True)
    return out


def provider_for_settings(settings=None):
    """Return the active provider instance based on settings."""
    settings = settings if settings is not None else get_settings()
    return vp.active_provider(settings)


def search_media(media_id, query=None, provider_name=None, limit=20):
    """Search candidates for a media row. Returns metadata only, no writes."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
        if not row:
            raise ValueError("影视条目不存在")
        media = row_to_dict(row)
    settings = get_settings()
    local = build_query(media)
    local["media_type"] = media.get("media_type")
    local["tmdb_language"] = settings.get("tmdb_language")
    if query:
        local["query"] = query
        local["clean_title"] = clean_search_title(query)

    provider = vp.get_provider(provider_name, settings) if provider_name else provider_for_settings(settings)
    if not provider:
        raise RuntimeError("没有可用的刮削源")
    queries = search_query_variants(local, media)
    used_query = local["query"]
    candidates = []
    for q in queries:
        used_query = q
        candidates = provider.search(q, media.get("media_type"), limit=limit)
        if candidates:
            break
    ranked = ranked_candidates(local, candidates)
    return {
        "media_id": media_id,
        "media_type": media.get("media_type"),
        "provider": provider.name,
        "is_mock": bool(getattr(provider, "is_mock", False)),
        "query": used_query,
        "candidates": ranked,
    }


def media_detail_diff(media_id, provider_name, external_id):
    """Fetch normalized detail + field diff against current local values.

    Returns ``{"detail": {...}, "fields": [...], "images": [...]}`` for the
    front-end difference preview. No writes.
    """
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
        if not row:
            raise ValueError("影视条目不存在")
        media = row_to_dict(row)
    settings = get_settings()
    provider = vp.get_provider(provider_name, settings)
    if not provider:
        raise RuntimeError("没有可用的刮削源")
    detail = provider.detail(external_id, media.get("media_type") or "movie")
    # Decision 2B: enrich with OMDb rating when configured.
    detail = vp.enrich_imdb(detail, settings)

    field_map = {
        "title": "标题", "original_title": "原题目", "year": "年份",
        "release_date": "发行日期", "overview": "简介", "tagline": "副标题",
        "rating": "评分", "runtime": "片长", "genres": "类型",
        "countries": "国家/地区", "languages": "语言", "studios": "工作室",
        "networks": "电视网", "status": "状态", "certification": "分级",
    }
    incoming = dict(detail or {})
    # Convert list fields to pipe-joined strings for display + storage.
    for key in ("genres", "countries", "languages", "studios", "networks"):
        value = incoming.get(key)
        if isinstance(value, list):
            incoming[key] = "|".join(
                x.get("name", "") if isinstance(x, dict) else str(x) for x in value if x
            )
    if incoming.get("vote_average") and not incoming.get("rating"):
        incoming["rating"] = incoming["vote_average"]
    incoming["tmdb_id"] = str(incoming.get("external_id") or external_id or "")
    incoming["imdb_id"] = incoming.get("imdb_id") or ""
    incoming["tmdb_collection_id"] = str((incoming.get("collection") or {}).get("id") or "")
    incoming["collection_name"] = (incoming.get("collection") or {}).get("name") or ""

    locks = set()
    try:
        locks = set(json.loads(media.get("field_locks") or "[]"))
    except Exception:
        pass

    fields = []
    for key, label in field_map.items():
        cur = media.get(key, "")
        new = incoming.get(key, "")
        if isinstance(cur, (int, float)) or isinstance(new, (int, float)):
            cur_s, new_s = str(cur or ""), str(new or "")
        else:
            cur_s, new_s = str(cur or ""), str(new or "")
        # Show every field that carries a value from the provider, even when it
        # matches the current value. Otherwise already-scraped items produce an
        # empty diff and the "confirm" button can never be enabled. Locked
        # fields stay listed (with a warning) but are not selected by default.
        if not new_s and not cur_s:
            continue
        locked = key in locks
        changed = cur_s != new_s
        fields.append({
            "key": key, "label": label,
            "current": cur_s, "incoming": new_s,
            "locked": locked,
            "changed": changed,
            "selected": bool(new_s) and not (locked and not changed),
        })

    image_base = "https://image.tmdb.org/t/p/"
    images = []
    poster = (detail or {}).get("poster_url") or ""
    if poster:
        images.append({"key": "poster", "type": "poster", "label": "海报", "url": poster, "selected": True})
    imgs = (detail or {}).get("images") or {}
    backdrops = imgs.get("backdrops") or []
    if backdrops:
        path = backdrops[0].get("file_path") if isinstance(backdrops[0], dict) else backdrops[0]
        if path:
            images.append({
                "key": "fanart", "type": "fanart", "label": "背景图",
                "url": f"{image_base}w780{path}", "selected": True,
            })
    logos = imgs.get("logos") or []
    if logos:
        path = logos[0].get("file_path") if isinstance(logos[0], dict) else logos[0]
        if path:
            images.append({
                "key": "banner", "type": "banner", "label": "横幅 / Logo",
                "url": f"{image_base}w500{path}", "selected": False,
            })
    if media.get("media_type") == "tv":
        for season in (detail or {}).get("seasons") or []:
            if season.get("poster_path"):
                images.append({
                    "key": "season", "type": "season", "label": f"第 {season.get('season_number')} 季海报",
                    "url": f"{image_base}w500{season['poster_path']}", "selected": True,
                })
                break
        for season in (detail or {}).get("seasons") or []:
            for ep in season.get("episodes") or []:
                if ep.get("still_path"):
                    images.append({
                        "key": "thumb", "type": "thumb", "label": "分集剧照",
                        "url": f"{image_base}w500{ep['still_path']}", "selected": True,
                    })
                    break
            if any(i["key"] == "thumb" for i in images):
                break

    return {
        "media_id": media_id,
        "provider": provider.name,
        "detail": detail,
        "incoming": incoming,
        "fields": fields,
        "images": images,
        "locked_fields": sorted(locks),
    }


# ---- TV 剧集比较：本地文件与 provider 剧集列表按 季/集 对齐 ----
_GROUP_RE = re.compile(r"\[([^\]]+)\]")


def _release_group(rel_path):
    """Best-effort extraction of a release group from a filename."""
    if not rel_path:
        return ""
    tags = _GROUP_RE.findall(rel_path)
    return tags[0] if tags else ""


def tv_compare(media_id, provider_name="tmdb", external_id=""):
    """Build a 季/集 mapping between local episode files and provider metadata.

    Returns rows keyed by (season, episode) with local file info and remote
    episode metadata so the UI can show a side-by-side comparison table.
    """
    with connect() as conn:
        media = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
        if not media:
            raise ValueError("影视条目不存在")
        media = dict(media)
        local_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM tv_episodes WHERE title_id=? ORDER BY season_number, episode_number, id",
            (media_id,),
        ).fetchall()]

    settings = get_settings()
    provider = vp.get_provider(provider_name or "tmdb", settings)
    if not provider:
        raise RuntimeError("没有可用的刮削源")

    # Prefer an explicit external id; otherwise fall back to the stored tmdb_id.
    ext = external_id or media.get("tmdb_id") or ""
    detail = provider.detail(str(ext), "tv") if ext else {}

    remote = {}
    for season in (detail or {}).get("seasons") or []:
        sn = season.get("season_number")
        if sn is None:
            continue
        for ep in season.get("episodes") or []:
            en = ep.get("episode_number")
            if en is None:
                continue
            remote[(sn, en)] = ep

    local = {}
    for row in local_rows:
        key = (row.get("season_number") or 0, row.get("episode_number") or 0)
        local.setdefault(key, []).append(row)

    keys = sorted(set(remote) | set(local))
    rows = []
    for sn, en in keys:
        r = remote.get((sn, en)) or {}
        files = local.get((sn, en)) or []
        f = files[0] if files else {}
        rows.append({
            "season": sn,
            "episode": en,
            "air_date": r.get("air_date") or f.get("air_date") or "",
            "title": r.get("name") or f.get("title") or "",
            "remote_title": r.get("name") or "",
            "local_title": f.get("title") or "",
            "file_name": f.get("rel_path") or "",
            "group": _release_group(f.get("rel_path") or ""),
            "tmdb_episode_id": str(r.get("id") or ""),
            "local_id": f.get("id"),
            "local_count": len(files),
            "matched": bool(r and files),
            "local_only": bool(files and not r),
            "remote_only": bool(r and not files),
        })

    return {
        "media_id": media_id,
        "provider": provider.name,
        "external_id": str(ext),
        "show_title": (detail or {}).get("title") or media.get("title") or "",
        "rows": rows,
        "stats": {
            "local": len(local_rows),
            "remote": len(remote),
            "matched": sum(1 for x in rows if x["matched"]),
            "local_only": sum(1 for x in rows if x["local_only"]),
            "remote_only": sum(1 for x in rows if x["remote_only"]),
        },
    }
