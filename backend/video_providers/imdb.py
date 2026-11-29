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
        def _num(text):
            """'6.3' / '49,658' / '37%' / '47/100' → float，失败返回 0。"""
            try:
                s = str(text or "").strip().replace(",", "")
                if not s or s == "N/A":
                    return 0
                if "/" in s:
                    s = s.split("/", 1)[0]
                s = s.rstrip("%")
                return float(s)
            except Exception:
                return 0

        detail["imdb_rating"] = _num(data.get("imdbRating"))
        detail["imdb_votes"] = int(_num(data.get("imdbVotes")))
        # OMDb 的 Ratings 数组同时给出烂番茄/Metacritic，归一到 0-100 整数。
        for source in (data.get("Ratings") or []):
            name = str(source.get("Source") or "")
            val = _num(source.get("Value"))
            if "rotten" in name.lower() or "tomato" in name.lower():
                detail["rotten_tomatoes"] = int(val)
            elif "metacritic" in name.lower():
                detail["metacritic"] = int(val)
        if not detail.get("overview") and data.get("Plot"):
            detail["overview"] = data["Plot"]
        if not detail.get("runtime") and data.get("Runtime"):
            try:
                detail["runtime"] = int(str(data["Runtime"]).split()[0])
            except Exception:
                pass
        return detail
