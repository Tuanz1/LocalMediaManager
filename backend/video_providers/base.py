"""Provider abstraction and normalized data structures for video scraping.

A provider only knows how to fetch remote data. Scoring, field mapping and
writing are the service layer's responsibility. Every provider returns dicts in
the normalized shapes documented here.
"""
import re
import time
import threading

import httpx

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


class RateLimiter:
    """Simple thread-safe limiter: at most ``rate`` calls per second with 429 backoff."""

    def __init__(self, rate=20):
        self.min_interval = 1.0 / rate
        self._last = 0.0
        self._lock = threading.Lock()

    def wait(self):
        with self._lock:
            now = time.monotonic()
            delay = self.min_interval - (now - self._last)
            if delay > 0:
                time.sleep(delay)
            self._last = time.monotonic()


class VideoProvider:
    name = "base"
    label = "Base"
    supports_search = False
    supports_images = False
    is_mock = False

    def __init__(self, settings=None):
        self.settings = settings or {}
        self._limiter = RateLimiter(20)
        self._clients: dict[tuple, object] = {}

    def _client(self, headers=None):
        # Optional per-app proxy: httpx does not read macOS system proxy
        # settings, so scraping needs an explicit address when TMDB is blocked.
        # trust_env=False 很关键：系统里残留的全局代理会让图片 CDN 直接
        # Connection refused，而 TMDB API 与 image.tmdb.org 可能走不同线路。
        proxy = (self.settings.get("video_proxy") or "").strip()
        kwargs = {"trust_env": False}
        if proxy:
            if "://" not in proxy:
                proxy = "http://" + proxy
            kwargs["proxy"] = proxy
        return httpx.Client(timeout=15, follow_redirects=True,
                            headers={"User-Agent": UA, **(headers or {})}, **kwargs)

    def _shared_client(self, headers=None):
        """复用连接池：一次详情要发几十个请求，重建 TLS 连接非常昂贵。"""
        key = tuple(sorted((headers or {}).items()))
        client = self._clients.get(key)
        if client is None or client.is_closed:
            client = self._client(headers)
            self._clients[key] = client
        return client

    def _get_json(self, url, params=None, headers=None, retries=3):
        """GET with rate limiting and exponential backoff on 429/5xx."""
        last_error = None
        client = self._shared_client(headers)
        for attempt in range(retries):
            self._limiter.wait()
            try:
                resp = client.get(url, params=params)
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_error = f"HTTP {resp.status_code}"
                    time.sleep(2 ** attempt)
                    continue
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                last_error = str(exc)
                if attempt < retries - 1:
                    time.sleep(2 ** attempt)
        raise RuntimeError(f"{self.name} 请求失败：{last_error}")

    def fetch_bytes(self, url, headers=None):
        if not url:
            return None
        if url.startswith("//"):
            url = "https:" + url
        try:
            resp = self._shared_client(headers).get(url)
            resp.raise_for_status()
            return resp.content
        except Exception:
            return None

    def search(self, query, media_type="movie", limit=20):
        raise NotImplementedError

    def detail(self, external_id, media_type="movie"):
        raise NotImplementedError

    def images(self, external_id, media_type="movie"):
        raise NotImplementedError

    def map_ids(self, detail):
        return {k: (detail or {}).get(k, "") for k in ("tmdb_id", "imdb_id", "tvdb_id")}


def normalize_candidate(raw, provider="tmdb", media_type="movie"):
    """Coerce a provider result into the standard candidate shape."""
    raw = raw or {}
    year = str(raw.get("year") or "")
    release = str(raw.get("release_date") or raw.get("first_air_date") or "")
    if not year and release:
        year = release[:4]
    return {
        "provider": provider,
        "external_id": str(raw.get("external_id") or raw.get("id") or ""),
        "media_type": raw.get("media_type") or media_type,
        "title": raw.get("title") or raw.get("name") or "",
        "original_title": raw.get("original_title") or raw.get("original_name") or "",
        "year": year,
        "release_date": release,
        "overview": raw.get("overview") or "",
        "poster_url": raw.get("poster_url") or raw.get("poster_path") or "",
        "vote_average": float(raw.get("vote_average") or 0),
        "vote_count": int(raw.get("vote_count") or 0),
        "original_language": raw.get("original_language") or "",
        "origin_country": raw.get("origin_country") or [],
        "imdb_id": raw.get("imdb_id") or "",
        "collection_id": str(raw.get("collection_id") or ""),
    }


def normalize_detail(raw, provider="tmdb", media_type="movie"):
    """Candidate shape plus extended fields used by the write layer."""
    detail = normalize_candidate(raw, provider, media_type)
    detail.update({
        "tagline": raw.get("tagline") or "",
        "genres": raw.get("genres") or [],
        "countries": raw.get("production_countries") or [],
        "languages": raw.get("spoken_languages") or [],
        "studios": raw.get("production_companies") or [],
        "networks": raw.get("networks") or [],
        "status": raw.get("status") or "",
        "runtime": int(raw.get("runtime") or 0),
        "certification": raw.get("certification") or "",
        "credits": raw.get("credits") or {},
        "images": raw.get("images") or {},
        "seasons": raw.get("seasons") or [],
        "collection": raw.get("collection") or raw.get("belongs_to_collection") or {},
    })
    return detail


def names(items):
    """Extract ``name`` from a list of TMDB objects."""
    result = []
    for item in items or []:
        if isinstance(item, str):
            result.append(item)
        elif isinstance(item, dict) and item.get("name"):
            result.append(item["name"])
    return result


def clean_article(title):
    """Drop leading articles for sort titles / fuzzy matching."""
    return re.sub(r"^(the|a|an)\s+", "", (title or ""), flags=re.I).strip()
