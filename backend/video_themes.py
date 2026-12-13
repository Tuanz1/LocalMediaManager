"""主题曲刮削（best-effort）：Bangumi 主源 + Jikan 兜底。

给定一行 media_titles，抓取片头曲/片尾曲/插入曲/主题歌并落库。任何网络失败
都会被捕获并收敛为 matched=False + message，绝不向上抛出，从而不影响主刮削流程。
外部 JSON 字段访问一律用 .get() 兜底；SQL 全部参数化。
"""
import json
import re
import time
import unicodedata
from difflib import SequenceMatcher

from config import DATA_DIR
from db import connect, now, row_to_dict
from video_providers.base import VideoProvider

DEFAULT_PROVIDER_ORDER = ("bangumi", "jikan")
CACHE_DIR = DATA_DIR / "cache" / "video_themes"
CACHE_TTL = 7 * 24 * 3600  # 7 天
MAX_REQUESTS = 20

BGM_SEARCH_URL = "https://api.bgm.tv/v0/search/subjects"
BGM_SUBJECTS_URL = "https://api.bgm.tv/v0/subjects"
JIKAN_SEARCH_URL = "https://api.jikan.moe/v4/anime"
JIKAN_DETAIL_URL = "https://api.jikan.moe/v4/anime"

# 关联关系文案 -> kind（片头/片尾/插入/主题歌）
_KIND_ORDER = ("op", "ed", "in", "theme")


class _ThemeProvider(VideoProvider):
    """复用 base 的 _client/_get_json：代理、UA、429/5xx 退避、trust_env=False。"""
    name = "themes"


def _provider(settings):
    return _ThemeProvider(settings)


# ---------------------------------------------------------------------------
# 纯函数（便于离线单测）
# ---------------------------------------------------------------------------

def _norm_title(value):
    """归一化：转小写、去空白与标点，并抹平长音/重音差异。

    TelevisionTunes 用罗马字（``Sousou no Frieren``），本地标题可能是带长音的
    ``Sōsō no Frieren`` 或日文；NFKD 拆出组合音标后再丢弃，``ō/ū/é`` 都能落到
    纯 ASCII，配合大小写归一化才能和站内标题对上分。
    """
    value = unicodedata.normalize("NFKD", (value or "").lower())
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.replace("&", "and")
    return re.sub(r"[\s\W_]+", "", value, flags=re.UNICODE)


def _similarity(a, b):
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def _candidate_year(candidate):
    raw = str((candidate or {}).get("year") or (candidate or {}).get("date") or "")
    digits = re.sub(r"\D", "", raw)
    return digits[:4]


def match_score(local, candidate):
    """本地条目 vs 源候选的归一化相似度 + 年份一致加分（0-1）。"""
    local_titles = [t for t in ((local or {}).get("title"), (local or {}).get("original_title")) if t]
    cand_names = [n for n in ((candidate or {}).get("name"), (candidate or {}).get("name_cn")) if n]
    best = 0.0
    for lt in local_titles:
        for cn in cand_names:
            best = max(best, _similarity(lt, cn))
    ly = str((local or {}).get("year") or "")[:4]
    cy = _candidate_year(candidate)
    if ly and cy and ly == cy:
        best = min(1.0, best + 0.15)
    return best


def relation_to_kind(relation):
    """把 Bangumi 关联关系文案映射成 op/ed/in/theme，其余返回空串。"""
    r = relation or ""
    if "片头" in r or "OP" in r.upper():
        return "op"
    if "片尾" in r or "ED" in r.upper():
        return "ed"
    if "插入" in r:
        return "in"
    if "主题歌" in r:
        return "theme"
    return ""


def number_items(items):
    """同一 kind 内按传入顺序从 1 递增编号（就地修改并返回）。"""
    counts = {}
    for it in items:
        kind = (it.get("kind") or "theme")
        counts[kind] = counts.get(kind, 0) + 1
        it["order_no"] = counts[kind]
    return items


_JIKAN_THEME_RE = re.compile(
    r"^\s*(?P<kind>OP|ED|IN|TM)?\s*(?P<order>\d{1,3})?\s*[:：]?\s*"
    r"[“\"](?P<song>.*?)[”\"]\s*(?:by\s+|[-—–]\s*)?(?P<artist>.*?)\s*$",
    re.IGNORECASE,
)


def parse_jikan_theme(text, default_kind="op"):
    """解析 Jikan 的 ``OP1: "勇者" by YOASOBI`` 这类字符串。

    解析失败时整条塞进 song、artist 留空。返回 {kind, order_no, song, artist}。
    """
    text = (text or "").strip()
    if not text:
        return {"kind": default_kind, "order_no": 1, "song": "", "artist": ""}
    m = _JIKAN_THEME_RE.match(text)
    kind_map = {"OP": "op", "ED": "ed", "IN": "in", "TM": "theme"}
    if not m or not (m.group("song") or m.group("artist")):
        return {"kind": default_kind, "order_no": 1, "song": text, "artist": ""}
    kind = kind_map.get((m.group("kind") or "").upper(), default_kind)
    order = int(m.group("order") or 1)
    song = (m.group("song") or "").strip()
    artist = (m.group("artist") or "").strip().strip("()（）[]【】 ")
    return {"kind": kind, "order_no": order, "song": song or text, "artist": artist}


def _infobox_value(subject, keys):
    """从 Bangumi 条目的 infobox 里取第一个命中 key 的文本（如「艺术家」）。"""
    for entry in (subject or {}).get("infobox") or []:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key") or "")
        if not any(k in key for k in keys):
            continue
        value = entry.get("value")
        if isinstance(value, list):
            parts = []
            for item in value:
                if isinstance(item, dict):
                    parts.append(str(item.get("v") or item.get("k") or ""))
                else:
                    parts.append(str(item or ""))
            return "、".join(p for p in parts if p)
        return str(value or "")
    return ""


# ---------------------------------------------------------------------------
# 网络层（fetch_themes 只通过这些函数访问网络，测试可直接 monkeypatch）
# ---------------------------------------------------------------------------

def _bangumi_search(provider, query):
    body = {"keyword": query, "filter": {"type": [2]}}
    client = provider._client()
    resp = client.post(f"{BGM_SEARCH_URL}?limit=10", json=body)
    resp.raise_for_status()
    return (resp.json() or {}).get("data") or []


def _bangumi_relations(provider, subject_id):
    return provider._get_json(f"{BGM_SUBJECTS_URL}/{subject_id}/subjects") or []


def _bangumi_subject(provider, subject_id):
    return provider._get_json(f"{BGM_SUBJECTS_URL}/{subject_id}") or {}


def _jikan_search(provider, query):
    data = provider._get_json(JIKAN_SEARCH_URL, params={"q": query, "limit": 5}) or {}
    return data.get("data") or []


def _jikan_detail(provider, mal_id):
    return provider._get_json(f"{JIKAN_DETAIL_URL}/{mal_id}") or {}


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------

def _cache_path(key):
    return CACHE_DIR / f"{key}.json"


def _cache_get(key):
    try:
        payload = json.loads(_cache_path(key).read_text(encoding="utf-8"))
        if time.time() - payload.get("_cached_at", 0) > CACHE_TTL:
            return None
        return payload.get("data")
    except Exception:
        return None


def _cache_set(key, value):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _cache_path(key).write_text(
            json.dumps({"_cached_at": time.time(), "data": value}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 各源抓取
# ---------------------------------------------------------------------------

def _fetch_bangumi(title_row, settings, force):
    provider = _provider(settings)
    query = title_row.get("original_title") or title_row.get("title") or ""
    candidates = _bangumi_search(provider, query)
    best, best_score, best_id = None, 0.0, ""
    for cand in candidates:
        score = match_score(title_row, cand)
        if score > best_score:
            best_score, best, best_id = score, cand, str(cand.get("id") or "")
    if not best or best_score < 0.6:
        return {"items": [], "source": "bangumi", "external_id": "",
                "matched": False, "message": f"匹配分 {best_score:.2f} 不足 0.6"}

    cache_key = f"bangumi_{best_id}"
    if not force:
        cached = _cache_get(cache_key)
        if cached:
            return {"items": cached.get("items") or [], "source": "bangumi",
                    "external_id": best_id, "matched": True, "message": "命中缓存"}

    budget = [MAX_REQUESTS - 1]  # 搜索已耗 1 次
    items = []
    for subj in _bangumi_relations(provider, best_id):
        if budget[0] <= 0:
            break
        relation = subj.get("relation") or ""
        kind = relation_to_kind(relation)
        if not kind:
            continue
        music_id = str(subj.get("id") or "")
        song = subj.get("name_cn") or subj.get("name") or ""
        artist = ""
        if music_id:
            budget[0] -= 1
            try:
                detail = _bangumi_subject(provider, music_id)
                artist = _infobox_value(detail, ("艺术家", "歌手"))
            except Exception:
                artist = ""
        items.append({"kind": kind, "song": song, "artist": artist})
    items = number_items(items)
    _cache_set(cache_key, {"items": items})
    return {"items": items, "source": "bangumi", "external_id": best_id,
            "matched": True, "message": f"Bangumi 匹配到 {len(items)} 首"}


def _jikan_names(candidate):
    """Jikan 候选的全部标题：英文优先，但日文/罗马字也要参与匹配。

    只取 title_english 会漏掉「本地 original_title 是日文、MAL 有日文标题」的
    情况（如 葬送のフリーレン），导致兜底源明明命中却判为不匹配。
    """
    names = []
    for key in ("title", "title_english", "title_japanese"):
        value = (candidate or {}).get(key)
        if value and value not in names:
            names.append(value)
    for item in (candidate or {}).get("titles") or []:
        value = item.get("title") if isinstance(item, dict) else None
        if value and value not in names:
            names.append(value)
    return names


def _fetch_jikan(title_row, settings, force):
    provider = _provider(settings)
    query = title_row.get("original_title") or title_row.get("title") or ""
    candidates = _jikan_search(provider, query)
    best_id, best_score = "", 0.0
    for cand in candidates:
        score = max(
            (
                match_score(title_row, {"name": name, "year": cand.get("year")})
                for name in _jikan_names(cand)
            ),
            default=0.0,
        )
        if score > best_score:
            best_score, best_id = score, str(cand.get("mal_id") or "")
    if not best_id or best_score < 0.6:
        return {"items": [], "source": "jikan", "external_id": "",
                "matched": False, "message": f"匹配分 {best_score:.2f} 不足 0.6"}

    cache_key = f"jikan_{best_id}"
    if not force:
        cached = _cache_get(cache_key)
        if cached:
            return {"items": cached.get("items") or [], "source": "jikan",
                    "external_id": best_id, "matched": True, "message": "命中缓存"}

    detail = _jikan_detail(provider, best_id)
    theme = (detail.get("data") or {}).get("theme") or {}
    items = []
    for raw in theme.get("openings") or []:
        items.append(parse_jikan_theme(raw, "op"))
    for raw in theme.get("endings") or []:
        items.append(parse_jikan_theme(raw, "ed"))
    _cache_set(cache_key, {"items": items})
    return {"items": items, "source": "jikan", "external_id": best_id,
            "matched": True, "message": f"Jikan 匹配到 {len(items)} 首"}


def _provider_order(settings):
    configured = (settings or {}).get("video_theme_provider_order") or ""
    parts = [p.strip().lower() for p in configured.split(",") if p.strip()]
    order = [p for p in parts if p in ("bangumi", "jikan")]
    if not order:
        order = list(DEFAULT_PROVIDER_ORDER)
    return tuple(order)


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------

def fetch_themes(title_row, settings=None, force=False):
    """抓取主题曲列表。

    返回 {"items": [...], "source": "bangumi"|"jikan"|"", "external_id": str,
          "matched": bool, "message": str}。任何异常都收敛为 matched=False。
    """
    settings = settings or {}
    title_row = title_row or {}
    if not (title_row.get("title") or title_row.get("original_title")):
        return {"items": [], "source": "", "external_id": "", "matched": False,
                "message": "无标题可匹配"}
    last_error = ""
    for source in _provider_order(settings):
        try:
            if source == "bangumi":
                result = _fetch_bangumi(title_row, settings, force)
            else:
                result = _fetch_jikan(title_row, settings, force)
            if result.get("matched"):
                return result
            last_error = result.get("message") or last_error
        except Exception as exc:  # noqa: BLE001 主题曲失败必须收敛
            last_error = f"{source}: {exc}"
    return {"items": [], "source": "", "external_id": "", "matched": False,
            "message": last_error or "未匹配到主题曲"}


def _theme_key(kind, order_no, song):
    return ((kind or "theme"), int(order_no or 1), (song or "").strip())


def store_themes(title_id, items, source, external_id):
    """整体替换该条目的主题曲（先 DELETE 再批量 INSERT，同事务）。

    重新刮元数据时曲目名通常不变，旧行上的音频字段（local_path / audio_*）
    必须继承下来，否则已下载的 theme.mp3 会从库里丢失。按 (kind, order_no, song)
    匹配旧行；匹配不上则新行为空。
    """
    with connect() as conn:
        previous = {}
        for row in conn.execute(
            "SELECT kind, order_no, song, local_path, audio_source, audio_updated_at "
            "FROM media_themes WHERE title_id=?",
            (title_id,),
        ).fetchall():
            old = row_to_dict(row)
            previous[_theme_key(old.get("kind"), old.get("order_no"), old.get("song"))] = old
        rows = []
        for it in items or []:
            it = it or {}
            kind = it.get("kind") or "theme"
            order_no = int(it.get("order_no") or 1)
            song = it.get("song") or ""
            inherited = previous.get(_theme_key(kind, order_no, song)) or {}
            rows.append((
                title_id, kind, order_no, song, it.get("artist") or "",
                source or "", external_id or "", now(),
                inherited.get("local_path") or "",
                inherited.get("audio_source") or "",
                inherited.get("audio_updated_at") or "",
            ))
        conn.execute("DELETE FROM media_themes WHERE title_id=?", (title_id,))
        conn.executemany(
            "INSERT INTO media_themes(title_id, kind, order_no, song, artist, source, "
            "external_id, updated_at, local_path, audio_source, audio_updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
    return {"ok": True, "count": len(rows)}


def load_themes(title_id):
    """按 kind（op→ed→in→theme）与 order_no 排序返回。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM media_themes WHERE title_id=? "
            "ORDER BY CASE kind WHEN 'op' THEN 0 WHEN 'ed' THEN 1 "
            "WHEN 'in' THEN 2 WHEN 'theme' THEN 3 ELSE 4 END, order_no, id",
            (title_id,),
        ).fetchall()
    return [row_to_dict(r) for r in rows]
