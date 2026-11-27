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
        extra = {"query": q, "page": 1}
        if media_type == "movie" and self.region:
            extra["region"] = self.region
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
            append = "credits,images,release_dates"
            path = f"/movie/{external_id}"
        else:
            append = "credits,images,content_ratings"
            path = f"/tv/{external_id}"
        raw = self._get_json(API + path, params=self._params({"append_to_response": append}))
        detail = self._to_detail(raw, media_type)

        # TV: fetch each season so episode-level fields can be written.
        if media_type == "tv":
            seasons = []
            for season in detail.get("seasons") or []:
                number = season.get("season_number")
                if number is None or number < 1:
                    continue  # skip "Specials" season 0 for now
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
        # Certification from release_dates / content_ratings.
        if media_type == "movie":
            for item in (raw.get("release_dates") or {}).get("results") or []:
                if item.get("iso_3166_1") in ("CN", "US"):
                    for rel in item.get("release_dates") or []:
                        if rel.get("certification"):
                            detail["certification"] = rel["certification"]
                            break
                if detail["certification"]:
                    break
        else:
            for item in (raw.get("content_ratings") or {}).get("results") or []:
                if item.get("iso_3166_1") in ("CN", "US"):
                    detail["certification"] = item.get("rating") or ""
                    break
        return detail

    def images(self, external_id, media_type="movie"):
        return (self.detail(external_id, media_type) or {}).get("images") or {}

    def map_ids(self, detail):
        return {
            "tmdb_id": str((detail or {}).get("external_id") or (detail or {}).get("id") or ""),
            "imdb_id": (detail or {}).get("imdb_id") or "",
            "tvdb_id": (detail or {}).get("tvdb_id") or "",
        }
