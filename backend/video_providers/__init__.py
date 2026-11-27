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


# cache_get / cache_set are implemented in .cache; do not redefine them here.
# The previous duplicates shadowed the real implementation without importing
# json/time, so every read/write silently failed and the 7-day cache never worked.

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
