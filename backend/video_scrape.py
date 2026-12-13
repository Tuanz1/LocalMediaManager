"""Video scraping orchestration: query building, scoring and detail diffing (M2).

This module is the service layer between providers (fetch only) and the write
layer (M2-3/M2-5). It never mutates the database.
"""
import json
import re
from difflib import SequenceMatcher
from functools import lru_cache

from db import connect, get_settings, row_to_dict
from video_scanner import normalize_title, parse_tv_path
import video_providers as vp


ARTICLES = re.compile(r"^(the|a|an)\s+", re.I)
PUNCT = re.compile(r"[！？：；（）【】《》〈〉「」『』“”‘’，。、·\-—_\s]+")
# 资源站常把发布组、语言、音轨、分辨率等标签塞进方括号；中英文/全角都要处理。
BRACKET_TAG_RE = re.compile(r"[\[【［〔〖]([^\]】］〕〗]*)[\]】］〕〗]")
BRACKET_CHARS_RE = re.compile(r"[\[\]【】［］〔〕〖〗]")

# 原先每个标题要对 20+ 个 token 逐个 re.sub；合并为单条 alternation 后一次扫描完成。
# 长词放前面，保证 hdr10 先于 hdr、eac3 先于 ac3 命中（\b 本身也保证边界）。
_VIDEO_TECH_TOKENS = (
    "2160p", "1080p", "720p", "480p", "hdr10", "bluray", "bdrip", "web-dl",
    "webdl", "webrip", "hdtv", "remux", "remastered", "x264", "x265", "h264",
    "h265", "hevc", "4k", "hdr", "dv",
)
_SEARCH_TECH_TOKENS = (
    "2160p", "1080p", "720p", "480p", "hdr10", "bluray", "bdrip", "web-dl",
    "webdl", "webrip", "hdtv", "remux", "truehd", "atmos", "dtshd", "eac3",
    "flac", "mp3", "ac3", "dts", "ddp", "4k", "hdr", "x264", "x265", "h264",
    "h265", "hevc", "aac",
)
_DOTS_RE = re.compile(r"[._]+")
_SPACES_RE = re.compile(r"\s+")
_YEAR_PAREN_RE = re.compile(r"[（(]\s*(?:19|20)\d{2}\s*[)）]")
_EMPTY_PAREN_RE = re.compile(r"[（(]\s*[)）]")
_CJK_QUOTE_RE = re.compile(r"[《》〈〉「」『』]")
_TRAILING_YEAR_RE = re.compile(r"\s+(?:19|20)\d{2}$")


def _token_re(tokens):
    return re.compile(r"\b(?:" + "|".join(re.escape(t) for t in tokens) + r")\b", re.I)


_VIDEO_TECH_RE = _token_re(_VIDEO_TECH_TOKENS)
_SEARCH_TECH_RE = _token_re(_SEARCH_TECH_TOKENS)


@lru_cache(maxsize=16384)
def normalize_video_title(value):
    """Normalize a title for fuzzy matching (design §4.3).

    1. . _ -> space; 2. strip tech tokens; 3. full-width punctuation;
    4. lowercase + strip articles for auxiliary comparison.
    """
    value = _DOTS_RE.sub(" ", value or "")
    value = _VIDEO_TECH_RE.sub(" ", value)
    value = PUNCT.sub("", value)
    value = _SPACES_RE.sub(" ", value).strip().lower()
    return value


@lru_cache(maxsize=32768)
def _similarity(a, b):
    na, nb = normalize_video_title(a), normalize_video_title(b)
    if not na or not nb:
        return 0.0
    base = SequenceMatcher(None, na, nb).ratio()
    # Auxiliary: compare with leading article removed (helps "The Matrix").
    aa, bb = ARTICLES.sub("", na), ARTICLES.sub("", nb)
    # 没有冠词时两组字符串完全相同，原先会白算一次 O(n·m) 的 SequenceMatcher。
    if aa and bb and (aa, bb) != (na, nb):
        base = max(base, SequenceMatcher(None, aa, bb).ratio())
    return base


@lru_cache(maxsize=16384)
def clean_search_title(value):
    """Strip release tags / technical tokens before sending a title to TMDB.

    Scanned titles often keep fragments like ``[1080p]【国粤双语】示例 ( ) AAC``.
    Bracketed blocks are release tags (group, language, codec, resolution...),
    so they must never reach the search endpoint.  If a title is *entirely*
    wrapped in brackets (e.g. ``【寄生虫】``), keep the inner text instead of
    reducing the query to an empty string.
    """
    value = _DOTS_RE.sub(" ", value or "")

    def drop_years(text):
        # Drop parenthesized years like "(2004)" / "（2008）" before other cleanup;
        # otherwise strip() would remove only the closing paren and leave "(2004".
        text = _YEAR_PAREN_RE.sub(" ", text)
        return _EMPTY_PAREN_RE.sub(" ", text)  # empty parentheses

    without_tags = BRACKET_TAG_RE.sub(" ", value)
    if drop_years(without_tags).strip(" .-–—_"):
        value = without_tags
    else:
        # 整个标题都在方括号里（如「【寄生虫】 (2007)」），保留方括号内的文字
        inner = " ".join(m.group(1) for m in BRACKET_TAG_RE.finditer(value))
        value = inner or without_tags
    value = drop_years(value)
    # 扫描入库时可能被截断成「片名 [ 2DTS HDMA」这类没有右括号的残标签，
    # 从第一个左方括号起整段丢掉；如果标题本身就是从方括号开始，则取其后面文字。
    if BRACKET_CHARS_RE.search(value):
        head = re.split(r"[\[【［〔〖]", value, maxsplit=1)[0]
        value = head if head.strip() else BRACKET_CHARS_RE.sub(" ", value)
    value = _CJK_QUOTE_RE.sub(" ", value)
    value = _SEARCH_TECH_RE.sub(" ", value)
    # 残缺/未闭合的标签仍会留下括号字符，继续清掉，避免污染 query
    value = BRACKET_CHARS_RE.sub(" ", value)
    value = _SPACES_RE.sub(" ", value).strip(" -–—_()（）")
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
    out, seen = [], set()
    for value in raw:
        q = clean_search_title(value or "")
        q = _TRAILING_YEAR_RE.sub("", q).strip()
        key = q.lower()
        if q and key not in seen:
            seen.add(key)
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
    zh_circle = lang.startswith("zh") and any(c in ("CN", "HK", "TW", "SG") for c in origin)
    region_pts = 0
    if zh_circle:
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

    # 按「当前可用维度」的总权重折算到 100：本地新条目通常没有 imdb_id / 季数，
    # 若仍按固定 100 分封顶，满分会被卡在 75~80。只把真正参与评分的维度计入分母，
    # 标题完全一致 + 年份一致 + 中文圈地区、且无 IMDb/季数信息时即可拿到 100。
    ceiling = 45.0                      # 标题必算
    if ly and cy:
        ceiling += 20.0                 # 年份可用
    if zh_circle:
        ceiling += 15.0                 # 中文圈命中档可达
    elif orig_lang:
        ceiling += 10.0                 # 只有原语言档可达
    # 两者都没有：该维度不计入分母
    if local.get("imdb_id"):
        ceiling += 10.0                 # 本地有 IMDb 才可能命中
    if local.get("media_type") == "tv":
        if int(local.get("season_count") or 0):
            ceiling += 10.0
    elif cand.get("collection_id"):
        ceiling += 5.0
    if ceiling < 100:
        score = score * 100.0 / ceiling
        reasons.append("按可用维度折算")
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
        # 用户在弹窗里手改的搜索词也要先去标签，再送去 provider
        cleaned = clean_search_title(query)
        local["query"] = cleaned
        local["clean_title"] = cleaned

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
        "networks": "播出网络", "status": "状态", "certification": "分级",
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


def tv_mapping_report(media_id, provider_name="tmdb", external_id=""):
    """列出每个 TMDB 分集的本地匹配、置信度与人工状态，供用户确认。"""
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
    ext = external_id or media.get("tmdb_id") or ""
    detail = provider.detail(str(ext), "tv") if ext else {}
    from episode_mapping import mapping_report
    return {
        "media_id": media_id,
        "external_id": str(ext),
        "provider": provider.name,
        "items": mapping_report(
            detail, local_rows, media.get("episode_order") or "", media_id, conn
        ),
    }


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

    # 比较键统一用「本地坐标系」的 (季, 集)。
    # 难点：TMDB 的海贼王本身用全剧绝对编号（S23E1178），本地文件整理后却是
    # 官方季内编号（S23E23）；反过来也有本地按绝对集号存放的老剧集。
    # 所以先把双方都归一到绝对集号，再折回本地坐标系，不依赖 episode_order 标记。
    seasons = []
    for season in (detail or {}).get("seasons") or []:
        sn = season.get("season_number")
        if sn is None:
            continue
        sn = int(sn)
        # 第 0 季（Specials）不参与缺集检测：
        # 特典/总集篇不是正片，本地通常不收集，若计入会产生大量伪「缺集」。
        if sn == 0:
            continue
        eps = [e for e in (season.get("episodes") or [])
               if e.get("episode_number") is not None]
        seasons.append((sn, eps, season))

    # 每季第一集的绝对集号（按 TMDB 每季集数累计）。
    # 用「最大集号」而非 len(eps)：TMDB 单季详情偶发只返回部分剧集或空占位，
    # 若用 len 会让后续季的起点偏移，导致季末若干集被误判缺失（如 R2 后 6 集）。
    season_start = {}
    running = 1
    for sn, eps, season in sorted((s for s in seasons if s[0] > 0), key=lambda s: s[0]):
        season_start[sn] = running
        nums = [int(e["episode_number"]) for e in eps]
        count = max(nums) if nums else int(season.get("episode_count") or 0)
        running += count

    # TMDB 是否本身就按全剧绝对编号（海贼王 S02 从 E62 开始）
    tmdb_absolute = any(
        sn > 1 and eps and min(int(e["episode_number"]) for e in eps) > 1
        for sn, eps, _ in seasons
    )
    local_seasoned = any((r.get("season_number") or 0) > 1 for r in local_rows)

    # TMDB 单季 + 本地拆成多季且每季从 E01 重编号（芙莉莲式 S1 28 集 + S2 10 集
    # 对应 TMDB S1E01-E38）。沿用 episode_mapping 的统一判定，避免比较表把 S2
    # 全部显示成 local_only、把 TMDB E29-E38 全部显示成缺集。
    from episode_mapping import restarted_local_index
    restarted = restarted_local_index(local_rows) if local_seasoned else None
    if restarted and len([s for s in seasons if s[0] > 0]) != 1:
        restarted = None

    # 原先在每集循环里重复排序季起点表（O(E·S log S)）；这里只排一次。
    sorted_starts = sorted(season_start.items(), key=lambda kv: kv[1], reverse=True)

    def abs_to_local(sn, abs_no):
        """绝对集号折回本地 (季, 集)；本地是单季绝对编号时保持 (1, 绝对集号)。"""
        if not local_seasoned:
            return (1, abs_no)
        for start_sn, start in sorted_starts:
            if abs_no >= start:
                return (start_sn, abs_no - start + 1)
        return (1, abs_no)

    remote = {}
    for sn, eps, _ in seasons:
        for ep in eps:
            en = int(ep["episode_number"])
            # TMDB 偶发把 DVD 附赠/未播出的占位条目挂进正片季（如会长是女仆大人
            # S01E27「Omakedayo」，Extra Episode on DVD，无播出日期）。这类条目
            # 不参与缺集比较，否则永远显示为缺集。仅对 TMDB 源启用：其他源的
            # air_date 可能整体缺失，不能按此过滤。
            if provider.name == "tmdb" and not (ep.get("air_date") or "").strip():
                continue
            abs_no = en if tmdb_absolute else season_start.get(sn, 1) + en - 1
            if restarted:
                key = restarted.get(en) or (sn, en)
            else:
                key = (sn, en) if local_seasoned and not tmdb_absolute else (
                    abs_to_local(sn, abs_no) if local_seasoned else (1, abs_no))
            remote[key] = ep

    local = {}
    for row in local_rows:
        sn = row.get("season_number") or 0
        en = row.get("episode_number") or 0
        if sn == 0:
            # 本地第 0 季（特典）同样排除，避免 local_only 计数虚高
            continue
        if local_seasoned:
            key = (sn, en)
        else:
            # 本地单季且集号很大 → 绝对编号；普通剧单季就是 S01Exx
            key = (1, en)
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
            "local": len(local),
            "remote": len(remote),
            "matched": sum(1 for x in rows if x["matched"]),
            "local_only": sum(1 for x in rows if x["local_only"]),
            "remote_only": sum(1 for x in rows if x["remote_only"]),
        },
    }
