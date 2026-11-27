"""Pluggable metadata provider interface."""
import httpx

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


class BaseScraper:
    name = "base"
    label = "Base"

    def _client(self, headers=None):
        return httpx.Client(
            timeout=12,
            follow_redirects=True,
            headers={"User-Agent": UA, **(headers or {})},
        )

    def search(self, query, kind="album", limit=20):
        raise NotImplementedError

    def detail(self, candidate):
        raise NotImplementedError

    def fetch_lyrics(self, song_id):
        return ""

    def artist_image(self, name):
        """Fetch a square artist photo for *name*.

        Returns ``{"name": <matched name>, "url": <image url>, "bytes": <png/jpg bytes>}``
        or ``None`` when no confident match / image is available. Providers should
        prefer an exact (case-insensitive) name match to avoid saving a wrong face.
        """
        return None

    @staticmethod
    def _exact_match(name, candidates):
        """Pick the candidate whose name exactly equals *name* (normalized), else None."""
        import re
        def norm(value):
            return re.sub(r"\s+", "", (value or "")).lower()
        target = norm(name)
        for item in candidates:
            if norm(item.get("name")) == target:
                return item
        return None

    def fetch_bytes(self, url, headers=None):
        if not url:
            return None
        if url.startswith("//"):
            url = "https:" + url
        try:
            with self._client(headers) as client:
                response = client.get(url)
                response.raise_for_status()
                return response.content
        except Exception:
            return None

    @staticmethod
    def candidate(provider, cid, name, artist="", year="", cover_url="", kind="album", raw=None):
        return {
            "provider": provider,
            "id": str(cid),
            "name": name,
            "artist": artist,
            "year": str(year),
            "cover_url": cover_url,
            "kind": kind,
            "raw": raw or {},
        }
