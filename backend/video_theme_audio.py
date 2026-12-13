"""从 TelevisionTunes 下载 Emby 可播放的主题曲音频。

TMDB 只提供元数据与 YouTube 预告，没有 mp3/m4a 音轨；这里改用 Emby 自带
TV Theme Songs 插件的同源站点 TelevisionTunes。按 Emby 官方约定，第一首
主题曲写到节目根目录的 ``theme.mp3``（浏览时自动播放），其余写进
``theme-music/`` 子目录。

所有网络/解析/写盘异常都收敛成返回结构，绝不影响主刮削流程，也不向 API
层抛异常。SQL 全部参数化。
"""
import html as html_lib
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote

from db import connect, now, row_to_dict
from video_artwork import _media_root
import video_themes
from video_themes import BGM_SUBJECTS_URL, _norm_title, _provider, match_score

TT_BASE = "https://televisiontunes.com"
TT_SEARCH_URL = f"{TT_BASE}/search"
AUDIO_SOURCE = "televisiontunes"
THEME_FILE = "theme.mp3"
AUDIO_SUBDIR = "theme-music"
MATCH_THRESHOLD = 0.6
MIN_AUDIO_BYTES = 50 * 1024
MPEG_SYNC_MASK = 0xE0
# Bangumi 别名查询词缓存：audio_bgm_<subject_id>.json
BGM_CACHE_PREFIX = "audio_bgm"

# 搜索结果里的节目详情页：href="/Sousou_no_Frieren_no_Mahou_-_Opening_Theme.html"
_SONG_LINK_RE = re.compile(r'href="/([^"/]+?)\.html"', re.I)
# 搜索页/详情页内联播放器：playInBar('/uploads/audio/x.mp3','Show','Opening Theme','/x.html',...)
_PLAY_RE = re.compile(
    r"playInBar\(\s*'([^']+?\.mp3)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*?)\.html'",
    re.I,
)
_DOWNLOAD_RE = re.compile(r'href="(/download\.php\?f=[^"]+)"', re.I)
_VERSION_SUFFIX_RE = re.compile(
    r"\s*[-–—]\s*(?:opening|ending|theme|extended|remix|instrumental|karaoke|full|tv\s*size).*$",
    re.I,
)
# 发布组/字幕组前缀：[SubsPlease] / 【NC-Raws】 / (2023)
_LEADING_BRACKET_RE = re.compile(r"^\s*(?:[\[【][^\]】]{0,40}[\]】]\s*)+")
_YEAR_PAREN_RE = re.compile(r"[\(（\[【]\s*(?:19|20)\d{2}\s*[\)）\]】]")
_BRACKET_NOISE_RE = re.compile(r"[\[【][^\]】]{0,60}[\]】]")
_UNSAFE_NAME_RE = re.compile(r'[/\\:*?"<>|\x00-\x1f]+')


# ---------------------------------------------------------------------------
# 纯函数（便于离线单测）
# ---------------------------------------------------------------------------

def clean_query_title(value):
    """清洗搜索词：去发布组前缀、年份括号、方括号噪声与多余空白。"""
    text = html_lib.unescape(str(value or ""))
    text = _LEADING_BRACKET_RE.sub("", text)
    text = _YEAR_PAREN_RE.sub(" ", text)
    text = _BRACKET_NOISE_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" -_·:：")
    return text


def _query_variants(value):
    """一个标题的可用查询词：清洗后的全名 + 去掉副标题后的短名。"""
    cleaned = clean_query_title(value)
    if not cleaned:
        return []
    variants = [cleaned]
    short = re.split(r"\s*[:：]\s*|\s+[-–—]\s+", cleaned)[0].strip(" -_·")
    if len(short) >= 3 and _norm_title(short) != _norm_title(cleaned):
        variants.append(short)
    return variants


def _slug_to_name(slug):
    """``Sousou_no_Frieren_no_Mahou_-_Opening_Theme`` -> ``Sousou no Frieren no Mahou``。"""
    name = unquote(str(slug or "")).replace("_", " ").strip()
    return _VERSION_SUFFIX_RE.sub("", name).strip(" -–—")


def _version_penalty(version):
    """扩展版/伴奏版排在正式主题曲之后，避免 theme.mp3 用错版本。"""
    low = (version or "").lower()
    return 1 if any(k in low for k in ("extended", "remix", "instrumental", "karaoke", "full")) else 0


def _safe_name(value):
    """文件名安全化：去掉 /\\:*?"<>| 与控制字符，限制长度。"""
    name = _UNSAFE_NAME_RE.sub(" ", str(value or ""))
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:80]


def _target_path(root, index, song):
    """第一首写根目录 theme.mp3；其余写 theme-music/<序号>-<曲名>.mp3。"""
    root = Path(root)
    if index == 0:
        return root / THEME_FILE
    safe = _safe_name(song) or f"theme{index + 1:02d}"
    return root / AUDIO_SUBDIR / f"{index + 1:02d}-{safe}.mp3"


def _looks_like_audio(content_type, content):
    """HTTP 头含 audio，或文件头是 ID3 / MPEG 帧同步，才认为是可播放音频。"""
    if "audio" in (content_type or "").lower():
        return True
    content = content or b""
    if content[:3] == b"ID3":
        return True
    return len(content) >= 2 and content[0] == 0xFF and (content[1] & MPEG_SYNC_MASK) == MPEG_SYNC_MASK


def _score_candidate(title_row, query, name):
    """候选名打分：复用 match_score，并对「候选名包含查询词」的副标题情况加分。"""
    title_row = title_row or {}
    local = {
        "title": query,
        "original_title": title_row.get("original_title") or title_row.get("title") or "",
        "year": title_row.get("year") or "",
    }
    score = match_score(local, {"name": name})
    qn, nn = _norm_title(query), _norm_title(name)
    if qn and nn and len(qn) >= 4 and qn in nn:
        score = max(score, 0.72)
    return min(1.0, score)


# ---------------------------------------------------------------------------
# 网络层（测试可 monkeypatch）
# ---------------------------------------------------------------------------

def _http_get(provider, url, params=None):
    with provider._client() as client:
        return client.get(url, params=params)


def _search_once(provider, query, title_row):
    """搜一次 TelevisionTunes，解析 ``/<Slug>.html`` 候选并按分数过滤。"""
    resp = _http_get(provider, TT_SEARCH_URL, params={"q": query})
    if resp.status_code != 200:
        return []
    text = resp.text or ""
    mp3_by_slug = {}
    show_by_slug = {}
    version_by_slug = {}
    for match in _PLAY_RE.finditer(text):
        mp3, show, version, page = (html_lib.unescape(g) for g in match.groups())
        slug = unquote(page.rsplit("/", 1)[-1])
        mp3_by_slug[slug] = mp3 if mp3.startswith("http") else TT_BASE + mp3
        show_by_slug[slug] = show
        version_by_slug[slug] = version

    seen = set()
    candidates = []
    for match in _SONG_LINK_RE.finditer(text):
        slug = unquote(html_lib.unescape(match.group(1)))
        if not slug or slug in seen:
            continue
        seen.add(slug)
        name = show_by_slug.get(slug) or _slug_to_name(slug)
        score = _score_candidate(title_row, query, name)
        if score < MATCH_THRESHOLD:
            continue
        candidates.append({
            "title": name,
            "slug": slug,
            "page_url": f"{TT_BASE}/{quote(slug)}.html",
            "mp3": mp3_by_slug.get(slug) or "",
            "version": version_by_slug.get(slug) or "",
            "score": round(score, 3),
        })
    candidates.sort(key=lambda c: (-c["score"], _version_penalty(c["version"]), c["title"]))
    return candidates


def _tmdb_queries(title_row):
    queries = []
    seen = set()
    for key in ("original_title", "title"):
        for value in _query_variants((title_row or {}).get(key)):
            norm = _norm_title(value)
            if norm and norm not in seen:
                seen.add(norm)
                queries.append(value)
    return queries


def _jikan_queries(title_row, settings):
    """Jikan 兜底标题（英文/日文/罗马字）；站点按中文标题搜不到。"""
    queries = []
    seen = set()
    try:
        provider = _provider(settings)
        base = (title_row or {}).get("original_title") or (title_row or {}).get("title") or ""
        if not base:
            return queries
        for cand in (video_themes._jikan_search(provider, base) or [])[:3]:
            for key in ("title_english", "title", "title_japanese"):
                for value in _query_variants(cand.get(key)):
                    norm = _norm_title(value)
                    if norm and norm not in seen:
                        seen.add(norm)
                        queries.append(value)
    except Exception:  # noqa: BLE001 Jikan 失败只是少一组兜底查询词
        return queries
    return queries


def _alias_values(subject):
    """Bangumi infobox 里 key 含「别名」的条目，value 可能是字符串或 [{"v": ...}]。"""
    values = []
    for entry in (subject or {}).get("infobox") or []:
        if not isinstance(entry, dict):
            continue
        if "别名" not in str(entry.get("key") or ""):
            continue
        value = entry.get("value")
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    text = str(item.get("v") or item.get("k") or "")
                else:
                    text = str(item or "")
                if text.strip():
                    values.append(text.strip())
        else:
            text = str(value or "").strip()
            if text:
                values.append(text)
    return values


def _stored_bangumi_id(media_id):
    """已落库的 Bangumi subject id：主题曲刮削时存进 media_themes.external_id。"""
    if not media_id:
        return ""
    try:
        with connect() as conn:
            row = conn.execute(
                "SELECT external_id FROM media_themes WHERE title_id=? "
                "AND lower(source) LIKE '%bangumi%' AND external_id<>'' "
                "ORDER BY id LIMIT 1",
                (media_id,),
            ).fetchone()
    except Exception:  # noqa: BLE001 取不到就退回搜索
        return ""
    if not row:
        return ""
    return str(row["external_id"] or "").strip()


def _searched_bangumi_id(provider, title_row):
    """无落库记录时按标题搜 Bangumi，取匹配分最高且 ≥ 阈值的一条。"""
    for key in ("original_title", "title"):
        query = clean_query_title((title_row or {}).get(key))
        if not query:
            continue
        try:
            candidates = video_themes._bangumi_search(provider, query) or []
        except Exception:  # noqa: BLE001 搜索失败换下一个查询词
            continue
        best, best_score = "", 0.0
        for cand in candidates:
            score = match_score(title_row, cand)
            if score > best_score:
                best, best_score = str(cand.get("id") or ""), score
        if best and best_score >= MATCH_THRESHOLD:
            return best
    return ""


def _bangumi_queries(title_row, settings):
    """Bangumi 别名兜底查询词：站点只认罗马字，中文/日文标题靠别名转换。

    先查 media_themes 已存下的 subject id，没有再搜 Bangumi；别名查询词按
    subject 缓存，网络/字段异常一律返回空列表，不干扰主流程。
    """
    title_row = title_row or {}
    queries = []
    seen = set()
    try:
        subject_id = _stored_bangumi_id(title_row.get("id"))
        cache_key = f"{BGM_CACHE_PREFIX}_{subject_id}" if subject_id else ""
        if cache_key:
            cached = video_themes._cache_get(cache_key)
            if isinstance(cached, list):
                return [str(v) for v in cached if str(v or "").strip()]
        provider = _provider(settings)
        if not subject_id:
            subject_id = _searched_bangumi_id(provider, title_row)
            cache_key = f"{BGM_CACHE_PREFIX}_{subject_id}" if subject_id else ""
        if not subject_id:
            return []
        subject = provider._get_json(f"{BGM_SUBJECTS_URL}/{subject_id}") or {}
        raw_values = _alias_values(subject)
        for key in ("name", "name_cn"):
            text = str(subject.get(key) or "").strip()
            if text:
                raw_values.append(text)
        for value in raw_values:
            for variant in _query_variants(value):
                norm = _norm_title(variant)
                if norm and norm not in seen:
                    seen.add(norm)
                    queries.append(variant)
        if cache_key:
            video_themes._cache_set(cache_key, queries)
    except Exception:  # noqa: BLE001 Bangumi 失败只是少一组兜底查询词
        return []
    return queries


def _search_queries(provider, queries, title_row):
    for query in queries:
        try:
            candidates = _search_once(provider, query, title_row)
        except Exception:  # noqa: BLE001 单个查询失败继续下一个
            continue
        if candidates:
            return candidates
    return []
def _resolve_mp3(provider, page_url):
    """详情页 playInBar 里的 mp3 路径；兜底 download.php?f=<Slug>。"""
    if not page_url:
        return ""
    try:
        resp = _http_get(provider, page_url)
    except Exception:  # noqa: BLE001
        return ""
    if resp.status_code != 200:
        return ""
    text = resp.text or ""
    match = _PLAY_RE.search(text)
    if match:
        path = html_lib.unescape(match.group(1))
        return path if path.startswith("http") else TT_BASE + path
    match = _DOWNLOAD_RE.search(text)
    if match:
        return TT_BASE + html_lib.unescape(match.group(1))
    return ""


def _fetch_audio(provider, url):
    """下载并校验音频：HTTP 200、audio 类型/ID3/MPEG 帧同步、≥ 50 KB。"""
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    try:
        resp = _http_get(provider, url)
    except Exception:  # noqa: BLE001
        return None
    if resp.status_code != 200:
        return None
    content = resp.content or b""
    if len(content) < MIN_AUDIO_BYTES:
        return None
    if not _looks_like_audio(resp.headers.get("content-type") or "", content):
        return None
    return content


def _write_atomic(path, content):
    """先写同目录 .tmp 再 os.replace，避免 Emby 读到半个文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".theme-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------

def _cache_key(title_row):
    raw = (title_row or {}).get("original_title") or (title_row or {}).get("title") or "unknown"
    slug = re.sub(r"[^\w\-]+", "_", _norm_title(raw), flags=re.UNICODE).strip("_")
    return f"audio_{slug or 'unknown'}"


def search_audio(title_row, settings=None, force=False):
    """搜索可下载的主题曲候选（按匹配分降序）。失败返回空列表，绝不抛异常。"""
    title_row = title_row or {}
    settings = settings or {}
    cache_key = _cache_key(title_row)
    if not force:
        cached = video_themes._cache_get(cache_key)
        if cached is not None:
            return cached
    try:
        provider = _provider(settings)
        candidates = _search_queries(provider, _tmdb_queries(title_row), title_row)
        if not candidates:
            candidates = _search_queries(
                provider, _bangumi_queries(title_row, settings), title_row
            )
        if not candidates:
            candidates = _search_queries(
                provider, _jikan_queries(title_row, settings), title_row
            )
    except Exception:  # noqa: BLE001 搜索失败视为无候选
        return []
    if candidates:
        video_themes._cache_set(cache_key, candidates)
    return candidates


def _record_audio(media_id, theme, path, slug):
    """按 (kind, order_no, song) 匹配并写入音频字段；匹不到新增一条 op 记录。"""
    kind = theme.get("kind") or "op"
    order_no = int(theme.get("order_no") or 1)
    song = (theme.get("song") or "").strip()
    stamp = now()
    with connect() as conn:
        row = conn.execute(
            "SELECT id FROM media_themes WHERE title_id=? AND kind=? AND order_no=? AND song=? "
            "ORDER BY id LIMIT 1",
            (media_id, kind, order_no, song),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE media_themes SET local_path=?, audio_source=?, audio_updated_at=? WHERE id=?",
                (str(path), AUDIO_SOURCE, stamp, row["id"]),
            )
            return
        conn.execute(
            "INSERT INTO media_themes(title_id, kind, order_no, song, artist, source, "
            "external_id, updated_at, local_path, audio_source, audio_updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (media_id, kind, order_no, song, "", AUDIO_SOURCE, slug or "", stamp,
             str(path), AUDIO_SOURCE, stamp),
        )


def _summary(result, root):
    parts = []
    if result.get("downloaded"):
        parts.append(f"已下载 {result['downloaded']} 首")
    if result.get("skipped"):
        parts.append(f"跳过 {result['skipped']} 首（已存在）")
    failed = [it for it in result.get("items") or [] if it.get("status") == "failed"]
    if failed:
        parts.append(f"{len(failed)} 首失败：{failed[0].get('error') or '无匹配候选'}")
    if not parts:
        parts.append("未下载任何主题曲")
    return "，".join(parts) + f"；保存位置 {root}"


def download_theme_audio(media_id, settings=None, force=False, max_songs=1):
    """下载主题曲并写入节目目录，返回 {"downloaded","skipped","items","message"}。"""
    settings = settings or {}
    result = {"downloaded": 0, "skipped": 0, "items": [], "message": ""}
    try:
        with connect() as conn:
            row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
        if not row:
            result["message"] = "影视条目不存在"
            return result
        title_row = row_to_dict(row)
        max_songs = max(1, int(max_songs or 1))
        root, _sample = _media_root(title_row.get("media_type") or "tv", media_id)
        if not root:
            result["message"] = "无法定位媒体目录"
            return result
        root = Path(root)
        targets = video_themes.load_themes(media_id)[:max_songs]
        if not targets:
            # 元数据还没刮到曲目：仍按节目名下载一首，成功后补一条 op 记录。
            targets = [{"kind": "op", "order_no": 1, "song": ""}]
        candidates = search_audio(title_row, settings, force=force)
        if not candidates:
            result["message"] = "TelevisionTunes 未找到匹配的主题曲"
            return result
        provider = _provider(settings)
        unused = list(candidates)
        for index, theme in enumerate(targets):
            dest = _target_path(root, index, theme.get("song") or "")
            if dest.exists() and not force:
                result["skipped"] += 1
                _record_audio(media_id, theme, dest, "")
                result["items"].append({
                    "song": theme.get("song") or "", "path": str(dest), "status": "skipped",
                })
                continue
            chosen = None
            errors = []
            while unused:
                candidate = unused.pop(0)
                mp3_url = candidate.get("mp3") or _resolve_mp3(
                    provider, candidate.get("page_url") or ""
                )
                if not mp3_url:
                    errors.append(f"{candidate.get('title') or '候选'}：未解析到音频地址")
                    continue
                content = _fetch_audio(provider, mp3_url)
                if not content:
                    errors.append(f"{candidate.get('title') or '候选'}：音频校验失败")
                    continue
                try:
                    _write_atomic(dest, content)
                except Exception as exc:  # noqa: BLE001 写盘失败继续下一个候选
                    errors.append(f"{candidate.get('title') or '候选'}：写入失败 {exc}")
                    continue
                chosen = candidate
                break
            if chosen:
                song = theme.get("song") or chosen.get("title") or ""
                _record_audio(media_id, {**theme, "song": song}, dest, chosen.get("slug") or "")
                result["downloaded"] += 1
                result["items"].append({
                    "song": song, "path": str(dest), "status": "downloaded",
                    "source": chosen.get("slug") or "", "score": chosen.get("score"),
                })
            else:
                result["items"].append({
                    "song": theme.get("song") or "", "path": str(dest),
                    "status": "failed", "error": "；".join(errors) or "无可用候选",
                })
        result["message"] = _summary(result, root)
        return result
    except Exception as exc:  # noqa: BLE001 任何异常都收敛，不影响主刮削
        result["message"] = f"主题曲音频下载失败：{exc}"
        return result


def load_audio_status(media_id):
    """返回该条目每首主题曲的音频落盘状态（文件是否存在）。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, kind, order_no, song, local_path, audio_source, audio_updated_at "
            "FROM media_themes WHERE title_id=? "
            "ORDER BY CASE kind WHEN 'op' THEN 0 WHEN 'ed' THEN 1 "
            "WHEN 'in' THEN 2 WHEN 'theme' THEN 3 ELSE 4 END, order_no, id",
            (media_id,),
        ).fetchall()
    items = []
    for row in rows:
        item = row_to_dict(row)
        path = Path(item.get("local_path") or "")
        item["exists"] = bool(item.get("local_path")) and path.is_file()
        items.append(item)
    return {"media_id": media_id, "count": sum(1 for it in items if it["exists"]), "items": items}
