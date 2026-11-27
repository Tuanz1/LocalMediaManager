"""Video metadata providers (M2).

Provider registry. All providers implement the ``VideoProvider`` interface from
``base.py`` and return normalized candidate/detail dictionaries so the service
layer never deals with provider-specific field names.

Key selection (decision 1A): when ``tmdb_api_key`` is empty the factory returns
the offline ``MockProvider`` so the full scrape flow can be exercised without a
personal API credential. Real TMDB is used as soon as a key is configured.
"""
from .base import VideoProvider, normalize_candidate
from .cache import cache_get, cache_set, CACHE_DIR, CACHE_TTL
from .tmdb import TMDBProvider
from .imdb import IMDbEnricher
from .mock import MockProvider

PROVIDERS = {
    "tmdb": TMDBProvider,
    "imdb": IMDbEnricher,
    "mock": MockProvider,
}


def list_providers():
    return sorted(PROVIDERS.keys())


def cache_get(key):
    """Read a cached detail payload if it is younger than CACHE_TTL."""
    path = CACHE_DIR / (key.replace("/", "_").replace(":", "_") + ".json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - payload.get("_cached_at", 0) > CACHE_TTL:
            return None
        return payload.get("data")
    except Exception:
        return None


def cache_set(key, value):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = CACHE_DIR / (key.replace("/", "_").replace(":", "_") + ".json")
        path.write_text(
            json.dumps({"_cached_at": time.time(), "data": value}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


def get_provider(name, settings=None):
    """Factory. Falls back to mock when a provider cannot be instantiated."""
    settings = settings or {}
    cls = PROVIDERS.get((name or "").lower())
    if not cls:
        return None
    if name == "tmdb" and not (settings.get("tmdb_api_key") or "").strip():
        # No personal key -> offline mock keeps the whole flow testable.
        return MockProvider()
    try:
        return cls(settings=settings)
    except Exception:
        if name == "tmdb":
            return MockProvider()
        return None


def active_provider(settings=None):
    """Return the primary search provider based on settings/key availability."""
    settings = settings or {}
    configured = [p.strip() for p in (settings.get("video_provider_order") or "tmdb,imdb").split(",") if p.strip()]
    primary = configured[0] if configured else "tmdb"
    # IMDb is an enricher, never a standalone search provider.
    if primary == "imdb":
        primary = "tmdb"
    return get_provider(primary, settings)


def enrich_imdb(detail, settings=None):
    """Decision 2B: enrich TMDB detail with OMDb rating after imdb_id is known."""
    settings = settings or {}
    imdb_id = (detail or {}).get("imdb_id") or ""
    if not imdb_id or not (settings.get("omdb_api_key") or "").strip():
        return detail
    try:
        return IMDbEnricher(settings=settings).enrich(detail)
    except Exception:
        return detail
