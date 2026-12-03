"""Disk-backed 7-day cache for provider detail payloads, with an in-memory LRU."""
import json
import threading
import time

from config import DATA_DIR

CACHE_DIR = DATA_DIR / "cache" / "video_provider"
CACHE_TTL = 7 * 24 * 3600  # 7 days
_MEMORY_MAX = 256
_MEMORY: dict[str, tuple[float, object]] = {}
_LOCK = threading.Lock()


def _path(key):
    safe = key.replace("/", "_").replace(":", "_")
    return CACHE_DIR / f"{safe}.json"


def _remember(key, value):
    with _LOCK:
        if key in _MEMORY:
            _MEMORY.pop(key)
        elif len(_MEMORY) >= _MEMORY_MAX:
            _MEMORY.pop(next(iter(_MEMORY)))
        _MEMORY[key] = (time.time(), value)


def cache_get(key):
    """Return a cached payload if fresh; serve from memory before touching disk."""
    with _LOCK:
        hit = _MEMORY.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    try:
        payload = json.loads(_path(key).read_text(encoding="utf-8"))
        if time.time() - payload.get("_cached_at", 0) > CACHE_TTL:
            return None
        value = payload.get("data")
    except Exception:
        return None
    _remember(key, value)
    return value


def cache_set(key, value):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _path(key).write_text(
            json.dumps({"_cached_at": time.time(), "data": value}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass
    _remember(key, value)
