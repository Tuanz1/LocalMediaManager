"""Disk-backed 7-day cache for provider detail payloads."""
import json
import time

from config import DATA_DIR

CACHE_DIR = DATA_DIR / "cache" / "video_provider"
CACHE_TTL = 7 * 24 * 3600  # 7 days


def _path(key):
    safe = key.replace("/", "_").replace(":", "_")
    return CACHE_DIR / f"{safe}.json"


def cache_get(key):
    """Read a cached payload if it is younger than CACHE_TTL, else None."""
    try:
        payload = json.loads(_path(key).read_text(encoding="utf-8"))
        if time.time() - payload.get("_cached_at", 0) > CACHE_TTL:
            return None
        return payload.get("data")
    except Exception:
        return None


def cache_set(key, value):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _path(key).write_text(
            json.dumps({"_cached_at": time.time(), "data": value}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass
