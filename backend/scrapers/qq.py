"""QQ Music metadata provider (public search endpoints, query only)."""
import re

from .base import BaseScraper

HEADERS = {"Referer": "https://y.qq.com/", "Accept": "application/json"}


class QQMusicScraper(BaseScraper):
    name = "qq"
    label = "QQ音乐"

    def search(self, query, kind="album", limit=20):
        t = 8 if kind == "album" else 0
        try:
            with self._client(HEADERS) as client:
                response = client.get(
                    "https://c.y.qq.com/soso/fcgi-bin/client_search_cp",
                    params={"w": query, "p": 1, "n": limit, "format": "json", "t": t},
                )
                response.raise_for_status()
                data = response.json().get("data") or {}
            candidates = []
            if kind == "album":
                for item in (data.get("album") or {}).get("list") or []:
                    mid = item.get("albumMID") or item.get("albummid")
                    singer = item.get("singerName") or ",".join(s.get("name", "") for s in item.get("singer_list") or [])
                    candidates.append(self.candidate(
                        self.name, mid, item.get("albumName") or item.get("albumname", ""), singer,
                        str(item.get("publicTime", ""))[:4], self.cover_url(mid),
                        "album", item,
                    ))
            else:
                for item in (data.get("song") or {}).get("list") or []:
                    album = item.get("album") or {}
                    singer = ",".join(s.get("name", "") for s in item.get("singer") or [])
                    candidates.append(self.candidate(
                        self.name, item.get("songmid"), item.get("songname", ""), singer,
                        "", self.cover_url(album.get("albummid")), "song", item,
                    ))
            return {"candidates": candidates, "error": ""}
        except Exception as exc:
            return {"candidates": [], "error": f"QQ音乐接口不可用：{exc}"}

    @staticmethod
    def cover_url(mid):
        if not mid:
            return ""
        return f"https://y.qq.com/music/photo_new/T002R300x300M000{mid}.jpg"

    def detail(self, candidate):
        if candidate.get("kind") == "song":
            song = candidate.get("raw") or {}
            album = song.get("album") or {}
            singer = ",".join(s.get("name", "") for s in song.get("singer") or [])
            return {
                "album": album.get("albumname", ""),
                "album_artist": singer,
                "year": str(song.get("year", "")),
                "cover_url": self.cover_url(album.get("albummid")),
                "tracks": [{
                    "title": song.get("songname", ""), "artist": singer,
                    "album": album.get("albumname", ""), "album_artist": singer,
                    "year": str(song.get("year", "")), "track": "", "disc": "",
                    "song_id": song.get("songmid", ""),
                }],
            }
        try:
            with self._client(HEADERS) as client:
                response = client.get(
                    "https://c.y.qq.com/v8/fcg-bin/fcg_v8_album_info_cp.fcg",
                    params={"albummid": candidate["id"], "format": "json"},
                )
                response.raise_for_status()
                data = response.json().get("data") or {}
            singer = data.get("singername") or ",".join(s.get("name", "") for s in data.get("singer") or [])
            year = str(data.get("aDate") or data.get("publicTime") or "")[:4]
            album_name = data.get("name") or data.get("albumname") or ""
            tracks = []
            for i, song in enumerate(data.get("list") or [], 1):
                track_singer = ",".join(s.get("name", "") for s in song.get("singer") or [])
                tracks.append({
                    "title": song.get("songname", ""), "artist": track_singer,
                    "album": album_name, "album_artist": singer,
                    "year": year, "track": str(i), "disc": str(song.get("disc") or "1"),
                    "song_id": song.get("songmid", ""),
                })
            return {
                "album": album_name, "album_artist": singer, "year": year,
                "cover_url": self.cover_url(candidate["id"]), "tracks": tracks,
            }
        except Exception as exc:
            return {"error": f"读取QQ音乐专辑失败：{exc}", "tracks": []}

    def artist_image(self, name):
        """Search singer via smartbox (t=7 main search omits singers) and fetch avatar."""
        if not name:
            return None
        try:
            with self._client(HEADERS) as client:
                response = client.get(
                    "https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg",
                    params={"key": name, "format": "json"},
                )
                response.raise_for_status()
                singers = ((response.json().get("data") or {}).get("singer") or {}).get("itemlist") or []
            match = self._exact_match(name, [
                {"name": s.get("name") or s.get("singer"), "pic": s.get("pic")}
                for s in singers
            ])
            if not match or not match.get("pic"):
                return None
            url = re.sub(r"R\d+x\d+", "R800x800", match["pic"])
            data = self.fetch_bytes(url, headers={"Referer": "https://y.qq.com/"})
            if not data:
                data = self.fetch_bytes(match["pic"], headers={"Referer": "https://y.qq.com/"})
            if not data:
                return None
            return {"name": match["name"], "url": match["pic"], "bytes": data}
        except Exception:
            return None

    def fetch_lyrics(self, song_id):
        try:
            with self._client({**HEADERS, "Referer": "https://y.qq.com/n/ryqq/"}) as client:
                response = client.get(
                    "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg",
                    params={"songmid": song_id, "format": "json", "nobase64": 1},
                )
                response.raise_for_status()
                return response.json().get("lyric", "") or ""
        except Exception:
            return ""
