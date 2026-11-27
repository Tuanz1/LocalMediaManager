"""IMDb enrichment provider (decision 2B).

IMDb has no free official search API. This provider never searches candidates;
it only enriches a TMDB detail whose ``imdb_id`` is already known:

* default: keep the ``imdb_id`` (already mapped by TMDB detail);
* with ``omdb_api_key``: fetch rating / plot / runtime via OMDb.

Standalone IMDb search and offline dataset import are explicitly P2.
"""
from .base import VideoProvider
from .cache import cache_get, cache_set

OMDB = "https://www.omdbapi.com/"


class IMDbEnricher(VideoProvider):
    name = "imdb"
    label = "IMDb (OMDb 补充)"
    supports_search = False
    supports_images = False

    def __init__(self, settings=None):
        super().__init__(settings)
        self.omdb_key = (self.settings.get("omdb_api_key") or "").strip()

    def search(self, query, media_type="movie", limit=20):
        return []

    def detail(self, external_id, media_type="movie"):
        return {}

    def images(self, external_id, media_type="movie"):
        return {}

    def enrich(self, detail):
        """Return a copy enriched with OMDb rating/plot when configured."""
        detail = dict(detail or {})
        imdb_id = detail.get("imdb_id") or ""
        if not imdb_id or not self.omdb_key:
            return detail
        cache_key = f"omdb:{imdb_id}"
        cached = cache_get(cache_key)
        if cached:
            data = cached
        else:
            try:
                self._limiter.wait()
                data = self._get_json(OMDB, params={"apikey": self.omdb_key, "i": imdb_id, "format": "json"})
                if data and data.get("Response") == "True":
                    cache_set(cache_key, data)
                else:
                    return detail
            except Exception:
                return detail
        detail["imdb_rating"] = data.get("imdbRating") or ""
        detail["imdb_votes"] = data.get("imdbVotes") or ""
        if not detail.get("overview") and data.get("Plot"):
            detail["overview"] = data["Plot"]
        if not detail.get("runtime") and data.get("Runtime"):
            try:
                detail["runtime"] = int(str(data["Runtime"]).split()[0])
            except Exception:
                pass
        return detail
