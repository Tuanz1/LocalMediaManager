"""Offline mock provider (decision 1A fallback).

Used automatically when no TMDB API key is configured, so the full
search -> score -> detail -> write -> artwork -> NFO flow stays testable and
demoable without a personal credential. It derives deterministic candidates
from the query text and never touches the network.
"""
import hashlib
import re

from .base import VideoProvider, normalize_candidate, normalize_detail


def _clean(text):
    text = re.sub(r"[._]+", " ", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


class MockProvider(VideoProvider):
    name = "mock"
    label = "离线示例数据"
    supports_search = True
    supports_images = False
    is_mock = True

    # Remember candidates by external_id so detail() returns a matching title.
    _candidates = {}

    def __init__(self, settings=None):
        super().__init__(settings)

    def _external_id(self, title, media_type):
        seed = f"{media_type}:{title}".encode("utf-8")
        return str(int(hashlib.md5(seed).hexdigest()[:8], 16) % 900000 + 100000)

    def search(self, query, media_type="movie", limit=20):
        year_match = re.search(r"(?<!\d)(19|20)\d{2}(?!\d)", query or "")
        year = year_match.group(0) if year_match else "2019"
        # Strip the year from the title so scoring behaves like real TMDB results.
        title_text = re.sub(r"(?<!\d)(19|20)\d{2}(?!\d)", " ", query or "")
        title = _clean(title_text) or ("示例影片" if media_type == "movie" else "示例剧集")
        ext = self._external_id(title, media_type)
        cand = normalize_candidate({
            "external_id": ext,
            "media_type": media_type,
            "title": title,
            "original_title": title,
            "year": year,
            "release_date": f"{year}-01-01",
            "overview": f"《{title}》的离线示例简介（未配置 TMDB Key，用于验证刮削流程）。",
            "vote_average": 7.5,
            "vote_count": 100,
            "original_language": "zh",
            "origin_country": ["CN"],
            "imdb_id": "",
        }, self.name, media_type)
        # A second lower-scoring candidate to exercise scoring/choice UI.
        other = normalize_candidate({
            "external_id": self._external_id(title + " 续集", media_type),
            "media_type": media_type,
            "title": title + " 续集",
            "year": str(int(year) + 2),
            "overview": "示例候选：同名系列续集。",
            "vote_average": 6.2,
            "vote_count": 30,
        }, self.name, media_type)
        results = [cand, other][:limit]
        for item in results:
            self._candidates[str(item["external_id"])] = item
        return results

    def detail(self, external_id, media_type="movie"):
        cache_key = f"mock:{media_type}:{external_id}"
        from .cache import cache_get, cache_set
        cached = cache_get(cache_key)
        if cached:
            return cached
        # Prefer the exact candidate produced by search so the title matches.
        base = self._candidates.get(str(external_id))
        if not base:
            # Cold start (e.g. direct detail call) -> synthesize from the id.
            base = self.search("示例标题", media_type)[0]
            base["external_id"] = str(external_id)
        title = base["title"]
        year = base.get("year") or "2019"
        raw = {
            "external_id": external_id,
            "media_type": media_type,
            "title": title,
            "original_title": title,
            "year": year,
            "release_date": base.get("release_date") or f"{year}-01-01",
            "overview": f"《{title}》的离线示例详情。配置 TMDB API Key 后可获取真实元数据。",
            "tagline": "离线示例副标题",
            "vote_average": 7.5,
            "vote_count": 100,
            "original_language": "zh",
            "genres": [{"name": "剧情"}, {"name": "冒险"}],
            "production_countries": [{"name": "中国"}],
            "spoken_languages": [{"name": "中文"}],
            "production_companies": [{"name": "示例制片厂"}],
            "networks": [{"name": "示例电视台"}],
            "status": "Ended" if media_type == "tv" else "Released",
            "runtime": 120,
            "imdb_id": "",
            "credits": {
                "cast": [{"name": "示例演员", "character": "主角", "profile_path": ""}],
                "crew": [{"name": "示例导演", "job": "Director", "profile_path": ""}],
            },
            "images": {},
            "seasons": ([{"season_number": 1, "name": "第一季", "overview": "示例季", "episodes": []}]
                        if media_type == "tv" else []),
            "collection": {},
        }
        detail = normalize_detail(raw, self.name, media_type)
        cache_set(cache_key, detail)
        return detail

    def images(self, external_id, media_type="movie"):
        return {}

    def map_ids(self, detail):
        return {"tmdb_id": "", "imdb_id": "", "tvdb_id": ""}
