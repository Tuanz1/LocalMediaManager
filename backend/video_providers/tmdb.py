"""TMDB provider (decision 1A: primary source, personal API key).

Endpoints and field mapping follow docs/M2-影视刮削与编辑-详细设计.md §3.2.
Detail payloads are cached for 7 days by the factory layer.
"""
from concurrent.futures import ThreadPoolExecutor

from .base import VideoProvider, normalize_candidate, normalize_detail
from .cache import cache_get, cache_set

API = "https://api.themoviedb.org/3"
# api.themoviedb.org 在国内网络经常被阻断（DNS/SNI 均不通），而
# api.tmdb.org 是同一套接口的备用域名，可直连。请求失败时自动切换。
API_FALLBACK = "https://api.tmdb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p/"

# 进程内记住当前可用的 API 域名，避免每次请求都先撞一次被墙的域名。
_ACTIVE_BASE = {"url": API}


class TMDBProvider(VideoProvider):
    name = "tmdb"
    label = "TMDB"
    supports_search = True
    supports_images = True

    def __init__(self, settings=None):
        super().__init__(settings)
        self.api_key = (self.settings.get("tmdb_api_key") or "").strip()
        self.language = (self.settings.get("tmdb_language") or "zh-CN").strip() or "zh-CN"
        self.region = (self.settings.get("tmdb_region") or "CN").strip() or "CN"
        if not self.api_key:
            raise RuntimeError("TMDB API Key 未配置")

    def _params(self, extra=None):
        params = {"api_key": self.api_key, "language": self.language}
        if extra:
            params.update(extra)
        return params

    def _get_json(self, url, params=None, headers=None, retries=3):
        """主域名失败时自动切到备用域名，并记住可用的那个。"""
        base = _ACTIVE_BASE["url"]
        for prefix in (API, API_FALLBACK):
            if url.startswith(prefix):
                url = base + url[len(prefix):]
                break
        try:
            return super()._get_json(url, params, headers, retries)
        except Exception as exc:
            other = API_FALLBACK if base == API else API
            alt = other + url[len(base):] if url.startswith(base) else ""
            if not alt:
                raise
            try:
                data = super()._get_json(alt, params, headers, retries)
            except Exception:
                raise exc
            _ACTIVE_BASE["url"] = other
            return data

    def _image_url(self, path, size="w780"):
        if not path:
            return ""
        return f"{IMAGE_BASE}{size}{path}"

    def search(self, query, media_type="movie", limit=20):
        q = (query or "").strip()
        if not q:
            return []
        path = "/search/movie" if media_type == "movie" else "/search/tv"
        # Do NOT send region here: TMDB then returns the local (sometimes
        # re-release) date instead of the original release year, which wrecks
        # year-based match scoring. Region is only useful for certifications.
        extra = {"query": q, "page": 1}
        data = self._get_json(API + path, params=self._params(extra))
        results = (data or {}).get("results") or []
        out = []
        for raw in results[:limit]:
            cand = normalize_candidate(raw, self.name, media_type)
            cand["poster_url"] = self._image_url(raw.get("poster_path"), "w500")
            out.append(cand)
        return out

    def season_counts(self, external_id):
        """只取 /tv/{id} 基础响应的季集摘要，不拉每季详情/图片/演职员。

        ingest v2 判断单源季是否完整时只需要 episode_count，原实现为此调用
        完整 detail（冷缓存会触发 N 次季请求 + 图片请求），这里降到 1 次。
        """
        cache_key = f"tmdb:seasons:{external_id}:{self.language}"
        cached = cache_get(cache_key)
        if cached:
            return cached
        try:
            raw = self._get_json(API + f"/tv/{external_id}", params=self._params()) or {}
        except Exception:
            return {"title": "", "seasons": []}
        seasons = []
        for season in raw.get("seasons") or []:
            number = season.get("season_number")
            if number is None:
                continue
            seasons.append({
                "season_number": int(number),
                "episode_count": int(season.get("episode_count") or 0),
                "name": str(season.get("name") or ""),
            })
        result = {"title": str(raw.get("name") or ""), "seasons": seasons}
        cache_set(cache_key, result)
        return result

    def detail(self, external_id, media_type="movie"):
        cache_key = f"tmdb:{media_type}:{external_id}:{self.language}"
        cached = cache_get(cache_key)
        if cached:
            return cached
        if media_type == "movie":
            append = "credits,images,release_dates,videos"
            path = f"/movie/{external_id}"
        else:
            append = "credits,images,content_ratings,external_ids,videos"
            path = f"/tv/{external_id}"
        raw = self._get_json(API + path, params=self._params({"append_to_response": append}))
        detail = self._to_detail(raw, media_type)

        # TV: fetch each season so episode-level fields can be written.
        # 季请求彼此独立，串行 30 季会把冷缓存详情拖到几十秒；限流器的锁本身
        # 保证并发不会突破 TMDB 的 QPS 上限。
        if media_type == "tv":
            season_specs = []
            for season in detail.get("seasons") or []:
                number = season.get("season_number")
                if number is not None:
                    season_specs.append(number)

            def fetch_season(number):
                try:
                    sraw = self._get_json(
                        API + f"/tv/{external_id}/season/{number}",
                        params=self._params(),
                    )
                except Exception:
                    sraw = {}
                return sraw or {"season_number": number}

            if season_specs:
                with ThreadPoolExecutor(max_workers=min(6, len(season_specs))) as pool:
                    detail["seasons"] = list(pool.map(fetch_season, season_specs))
            else:
                detail["seasons"] = []
        # Collection detail for franchise backfill.
        collection = (raw or {}).get("belongs_to_collection") or {}
        if collection.get("id"):
            try:
                detail["collection"] = self._get_json(
                    API + f"/collection/{collection['id']}", params=self._params()
                ) or collection
            except Exception:
                detail["collection"] = collection
        # append_to_response=images 默认只返回当前语言的图片，中文条目经常
        # 只有几张海报、没有背景图。背景图/Logo 需要单独带语言参数再取一次。
        if not (detail.get("images") or {}).get("backdrops"):
            try:
                lang = (self.language or "zh-CN").split("-")[0]
                detail["images"] = self._get_json(
                    API + f"/{media_type}/{external_id}/images",
                    params=self._params({"include_image_language": f"{lang},en,null"}),
                ) or detail.get("images") or {}
            except Exception:
                pass
        cache_set(cache_key, detail)
        return detail

    def _to_detail(self, raw, media_type):
        detail = normalize_detail(raw, self.name, media_type)
        detail["poster_url"] = self._image_url(raw.get("poster_path"))
        # TV detail needs external_ids appended to expose IMDb / TVDB IDs.
        ext = raw.get("external_ids") or {}
        if ext.get("imdb_id"):
            detail["imdb_id"] = ext["imdb_id"]
        if ext.get("tvdb_id"):
            detail["tvdb_id"] = str(ext["tvdb_id"])
        if ext.get("wikidata_id"):
            detail["wikidata_id"] = ext["wikidata_id"]
        # Certification: honour the user's country priority instead of CN/US only.
        countries = [
            c.strip().upper()
            for c in str(self.settings.get("certification_country") or "CN,US").split(",")
            if c.strip()
        ]
        if media_type == "movie":
            blocks = (raw.get("release_dates") or {}).get("results") or []
            for country in countries:
                for item in blocks:
                    if str(item.get("iso_3166_1") or "").upper() != country:
                        continue
                    for rel in item.get("release_dates") or []:
                        if rel.get("certification"):
                            detail["certification"] = rel["certification"]
                            break
                    if detail.get("certification"):
                        break
                if detail.get("certification"):
                    break
        else:
            blocks = (raw.get("content_ratings") or {}).get("results") or []
            for country in countries:
                for item in blocks:
                    if str(item.get("iso_3166_1") or "").upper() == country and item.get("rating"):
                        detail["certification"] = item["rating"]
                        break
                if detail.get("certification"):
                    break
        # Trailers: expose YouTube trailers for the 预告片 tab.
        videos = (raw.get("videos") or {}).get("results") or []
        trailers = []
        for v in videos:
            if v.get("site") != "YouTube" or not v.get("key"):
                continue
            if v.get("type") not in ("Trailer", "Teaser"):
                continue
            trailers.append({
                "name": v.get("name") or "",
                "type": v.get("type") or "Trailer",
                "url": f"https://www.youtube.com/watch?v={v['key']}",
                "thumb": f"https://i.ytimg.com/vi/{v['key']}/hqdefault.jpg",
            })
        detail["trailers"] = trailers
        return detail

    def images(self, external_id, media_type="movie"):
        return (self.detail(external_id, media_type) or {}).get("images") or {}

    def map_ids(self, detail):
        return {
            "tmdb_id": str((detail or {}).get("external_id") or (detail or {}).get("id") or ""),
            "imdb_id": (detail or {}).get("imdb_id") or "",
            "tvdb_id": (detail or {}).get("tvdb_id") or "",
        }
