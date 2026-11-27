"""Migu Music metadata provider (best-effort public search endpoint)."""
from .base import BaseScraper

HEADERS = {"Referer": "https://m.music.migu.cn/", "Accept": "application/json"}


class MiguScraper(BaseScraper):
    name = "migu"
    label = "咪咕音乐"

    def search(self, query, kind="album", limit=20):
        try:
            with self._client(HEADERS) as client:
                response = client.get(
                    "https://m.music.migu.cn/migu/remoting/scr_search_tag",
                    params={"keyword": query, "type": 2, "pgc": 1, "rows": limit},
                )
                response.raise_for_status()
                data = response.json()
            items = data.get("musicList") or data.get("data") or []
            candidates = []
            for item in items:
                candidates.append(self.candidate(
                    self.name,
                    item.get("songId") or item.get("id") or "",
                    item.get("songName") or item.get("name") or "",
                    item.get("singerName") or item.get("artist") or "",
                    str(item.get("year") or "")[:4],
                    item.get("picUrl") or item.get("cover") or "",
                    "song", item,
                ))
            return {"candidates": candidates, "error": "" if candidates else "咪咕音乐未返回匹配结果"}
        except Exception as exc:
            return {"candidates": [], "error": f"咪咕音乐接口不可用：{exc}"}

    def detail(self, candidate):
        item = candidate.get("raw") or {}
        artist = item.get("singerName") or item.get("artist") or ""
        album = item.get("albumName") or ""
        return {
            "album": album, "album_artist": artist,
            "year": str(item.get("year") or "")[:4],
            "cover_url": item.get("picUrl") or item.get("cover") or "",
            "tracks": [{
                "title": candidate.get("name", ""), "artist": artist, "album": album,
                "album_artist": artist, "year": str(item.get("year") or "")[:4],
                "track": "", "disc": "", "song_id": candidate.get("id", ""),
            }],
        }
