"""TMDB provider (decision 1A: primary source, personal API key).

Endpoints and field mapping follow docs/M2-影视刮削与编辑-详细设计.md §3.2.
Detail payloads are cached for 7 days by the factory layer.
"""
from .base import VideoProvider, normalize_candidate, normalize_detail
from .cache import cache_get, cache_set

API = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p/"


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
        if media_type == "tv":
            seasons = []
            for season in detail.get("seasons") or []:
                number = season.get("season_number")
                if number is None:
                    continue
                try:
                    sraw = self._get_json(
                        API + f"/tv/{external_id}/season/{number}",
                        params=self._params(),
                    )
                except Exception:
                    sraw = {}
                seasons.append(sraw or {"season_number": number})
            detail["seasons"] = seasons
        # Collection detail for franchise backfill.
        collection = (raw or {}).get("belongs_to_collection") or {}
        if collection.get("id"):
            try:
                detail["collection"] = self._get_json(
                    API + f"/collection/{collection['id']}", params=self._params()
                ) or collection
            except Exception:
                detail["collection"] = collection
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
