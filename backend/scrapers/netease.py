"""NetEase Cloud Music metadata provider (public web endpoints, query only)."""
from datetime import datetime

from db import get_settings

from .base import BaseScraper

BASE = "https://music.163.com"
BASE_HEADERS = {"Referer": BASE, "Cookie": "appver=2.0.2", "Accept": "application/json"}


class NeteaseScraper(BaseScraper):
    name = "netease"
    label = "网易云音乐"

    @staticmethod
    def _headers():
        """Build request headers, attaching the user's NetEase cookie when configured.

        A logged-in cookie greatly reduces the -462 risk-control response on the
        album detail endpoint. It is read from local settings on every call so an
        updated cookie takes effect without restarting the server.
        """
        headers = dict(BASE_HEADERS)
        cookie = (get_settings().get("netease_cookie") or "").strip()
        if cookie:
            base_cookie = BASE_HEADERS["Cookie"]
            headers["Cookie"] = f"{base_cookie}; {cookie}" if base_cookie else cookie
        return headers

    def search(self, query, kind="album", limit=20):
        type_code = 10 if kind == "album" else 1
        try:
            with self._client(self._headers()) as client:
                response = client.post(
                    f"{BASE}/api/cloudsearch/pc",
                    data={"s": query, "type": type_code, "offset": 0, "limit": limit},
                )
                response.raise_for_status()
                result = response.json().get("result") or {}
            items = result.get("albums") or [] if kind == "album" else result.get("songs") or []
            candidates = []
            for item in items:
                name = item.get("name") or ""
                if "\n" in name or len(name) > 80:
                    continue
                if kind == "album":
                    artist = (item.get("artist") or {}).get("name", "")
                    stamp = item.get("publishTime")
                    year = datetime.fromtimestamp(stamp / 1000).year if stamp else ""
                    candidates.append(self.candidate(
                        self.name, item.get("id"), item.get("name", ""), artist,
                        year, item.get("picUrl", ""), "album", item,
                    ))
                else:
                    # Web 搜索接口(type=1)使用简写字段 ar/al，详情页才用 artists/album
                    album = item.get("album") or item.get("al") or {}
                    artists = item.get("artists") or item.get("ar") or []
                    artist = ",".join(a.get("name", "") for a in artists)
                    stamp = album.get("publishTime")
                    year = datetime.fromtimestamp(stamp / 1000).year if stamp else ""
                    candidates.append(self.candidate(
                        self.name, item.get("id"), item.get("name", ""), artist,
                        year, album.get("picUrl", ""), "song", item,
                    ))
            return {"candidates": candidates, "error": ""}
        except Exception as exc:
            return {"candidates": [], "error": f"网易云音乐接口不可用：{exc}"}

    def detail(self, candidate):
        kind = candidate.get("kind", "album")
        if kind == "song":
            song = candidate.get("raw") or {}
            # Web search results (type=1) omit publishTime; the song detail
            # endpoint supplies the album release date and full artist list.
            song_id = str(song.get("id") or candidate.get("id") or "")
            if song_id:
                try:
                    with self._client(self._headers()) as client:
                        response = client.get(
                            f"{BASE}/api/song/detail", params={"ids": f"[{song_id}]"}
                        )
                    full = (response.json().get("songs") or [])[:1]
                    if full:
                        song = full[0]
                except Exception:
                    pass
            album = song.get("album") or song.get("al") or {}
            artists = ",".join(
                a.get("name", "") for a in (song.get("artists") or song.get("ar") or [])
            )
            return {
                "album": album.get("name", "") or candidate.get("name", ""),
                "album_artist": artists or candidate.get("artist", ""),
                "year": self._year(album) or candidate.get("year", ""),
                "cover_url": album.get("picUrl", "") or candidate.get("cover_url", ""),
                "tracks": [{
                    "title": song.get("name", "") or candidate.get("name", ""),
                    "artist": artists or candidate.get("artist", ""),
                    "album": album.get("name", "") or candidate.get("name", ""),
                    "album_artist": artists or candidate.get("artist", ""),
                    "year": self._year(album) or candidate.get("year", ""),
                    "track": "", "disc": "",
                    "song_id": str(song.get("id", "")),
                }],
            }
        album, songs = {}, []
        error = ""
        try:
            with self._client(self._headers()) as client:
                response = client.get(f"{BASE}/api/album/{candidate['id']}")
                response.raise_for_status()
                data = response.json()
            album = data.get("album") or {}
            songs = data.get("songs") or []
        except Exception as exc:
            error = str(exc)
        # 详情接口常被风控拦截（code -462），用搜索候选的数据兜底，保证至少能保存专辑级元数据
        raw = candidate.get("raw") or {}
        album_name = album.get("name") or candidate.get("name") or ""
        artist = (album.get("artist") or {}).get("name") or candidate.get("artist") or ""
        stamp = album.get("publishTime") or raw.get("publishTime")
        year = str(datetime.fromtimestamp(stamp / 1000).year) if stamp else str(candidate.get("year") or "")
        cover_url = album.get("picUrl") or candidate.get("cover_url") or ""
        tracks = []
        for i, song in enumerate(songs, 1):
            tracks.append({
                "title": song.get("name", ""),
                "artist": ",".join(a.get("name", "") for a in song.get("artists") or []),
                "album": album_name,
                "album_artist": artist,
                "year": year,
                "track": str(song.get("no", i)),
                "disc": str(song.get("disc", "1")),
                "song_id": str(song.get("id", "")),
            })
        result = {
            "album": album_name, "album_artist": artist, "year": year,
            "cover_url": cover_url, "tracks": tracks,
        }
        if not tracks:
            result["degraded"] = True
            result["error"] = (
                "网易云专辑详情接口受限，已用搜索结果补全专辑/年份/封面。"
                "曲目需手动核对后写入。"
            )
        return result

    @staticmethod
    def _year(album):
        stamp = (album or {}).get("publishTime")
        return str(datetime.fromtimestamp(stamp / 1000).year) if stamp else ""

    def artist_image(self, name):
        """Search the artist by name (type=100) and fetch their avatar."""
        if not name:
            return None
        try:
            with self._client(self._headers()) as client:
                response = client.post(
                    f"{BASE}/api/cloudsearch/pc",
                    data={"s": name, "type": 100, "offset": 0, "limit": 5},
                )
                response.raise_for_status()
                artists = (response.json().get("result") or {}).get("artists") or []
            match = self._exact_match(name, [
                {"name": a.get("name"), "id": a.get("id"), "picUrl": a.get("picUrl")}
                for a in artists
            ])
            if not match:
                return None
            url = match.get("picUrl") or ""
            if not url:
                # Exact-named artist may lack picUrl in search; try detail endpoint
                try:
                    with self._client(self._headers()) as client:
                        detail = client.get(f"{BASE}/api/artist/{match['id']}").json()
                    url = (detail.get("artist") or {}).get("picUrl") or ""
                except Exception:
                    pass
            if not url:
                return None
            sized = url.split("?")[0] + "?param=500y500"
            data = self.fetch_bytes(sized, headers={"Referer": BASE})
            if not data or not data.startswith(b"\x89PNG") and not data.startswith(b"\xff\xd8"):
                data = self.fetch_bytes(url, headers={"Referer": BASE})
            if not data:
                return None
            return {"name": match["name"], "url": url, "bytes": data}
        except Exception:
            return None

    def fetch_lyrics(self, song_id):
        try:
            with self._client(self._headers()) as client:
                response = client.get(f"{BASE}/api/song/lyric", params={"id": song_id, "lv": 1})
                response.raise_for_status()
                return (response.json().get("lrc") or {}).get("lyric", "") or ""
        except Exception:
            return ""
