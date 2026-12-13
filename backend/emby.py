"""Emby server integration: connection test, audio item lookup, playlist sync.

All communication uses the Emby REST API with an API key (X-Emby-Token header).
Only metadata and playlist operations are performed; no audio content is uploaded.
"""
import urllib.parse

import httpx

from db import connect, get_settings, now, row_to_dict


class EmbyError(Exception):
    pass


def _config():
    s = get_settings()
    url = (s.get("emby_url") or "").strip().rstrip("/")
    key = (s.get("emby_api_key") or "").strip()
    if not url or not key:
        raise EmbyError("请先在设置中填写 Emby 服务器地址和 API Key")
    return url, key


def _client(url, key):
    return httpx.Client(
        timeout=30,
        headers={"X-Emby-Token": key, "Accept": "application/json"},
        base_url=url,
    )


def _get_user_id(client, configured=""):
    if configured:
        return configured
    r = client.get("/emby/Users/Query")
    r.raise_for_status()
    users = (r.json() or {}).get("Items") or []
    if not users:
        raise EmbyError("Emby 服务器没有可用用户，请在设置中手动填写 UserId")
    return users[0]["Id"]


def test_connection():
    url, key = _config()
    try:
        with _client(url, key) as client:
            r = client.get("/emby/System/Info")
            r.raise_for_status()
            info = r.json() or {}
            user_id = _get_user_id(client, (get_settings().get("emby_user_id") or "").strip())
            return {
                "ok": True,
                "server": info.get("ServerName", ""),
                "version": info.get("Version", ""),
                "user_id": user_id,
            }
    except EmbyError:
        raise
    except Exception as exc:
        raise EmbyError(f"连接 Emby 失败：{exc}")


def _path_map_pairs():
    """读取「本机=>Emby」前缀映射，长前缀优先。"""
    raw = get_settings().get("emby_path_map") or ""
    pairs = []
    for line in str(raw).splitlines():
        if "=>" not in line:
            continue
        local, remote = line.split("=>", 1)
        local, remote = local.strip(), remote.strip().replace("\\", "/").rstrip("/")
        if local and remote:
            pairs.append((local.rstrip("/"), remote))
    return sorted(pairs, key=lambda item: -len(item[0]))


def to_emby_path(path):
    """把本机媒体路径转换为 Emby 里看到的路径。"""
    raw = str(path or "").replace("\\", "/")
    norm = _norm_path(raw)
    for local, remote in _path_map_pairs():
        lnorm = _norm_path(local)
        if norm == lnorm or norm.startswith(lnorm + "/"):
            return remote + raw[len(local):]
    return raw


def refresh_item(media_id, media_type="", local_path=""):
    """按路径在 Emby 中定位单个条目并触发 Refresh，而不是整库重扫。"""
    url, key = _config()
    with connect() as conn:
        row = conn.execute("SELECT id,media_type,title FROM media_titles WHERE id=?", (media_id,)).fetchone()
    if not row:
        raise EmbyError("影视条目不存在")
    media_type = media_type or row["media_type"]
    if not local_path:
        try:
            from video_artwork import _media_root
            local_path, _ = _media_root(media_type, media_id)
        except Exception:
            local_path = ""
    if not local_path:
        raise EmbyError("找不到该条目的本机目录，无法在 Emby 中定位")
    emby_path = to_emby_path(local_path)
    target_norm = _norm_path(emby_path)
    user_id = _get_user_id(_client(url, key), (get_settings().get("emby_user_id") or "").strip())
    found = None
    start, limit = 0, 2000
    with _client(url, key) as client:
        while True:
            r = client.get("/emby/Items", params={
                "Recursive": "true",
                "IncludeItemTypes": "Movie,Series,Episode",
                "Fields": "Path",
                "StartIndex": start,
                "Limit": limit,
                "UserId": user_id,
            })
            r.raise_for_status()
            items = (r.json() or {}).get("Items") or []
            for item in items:
                path = _norm_path(item.get("Path") or "")
                if path == target_norm:
                    found = item
                    break
            if found or len(items) < limit:
                break
            start += limit
        if not found:
            # 兜底：目标目录（剧集/电影文件夹）本身没有独立媒体项时，刷新其中一集。
            for item in items:
                path = _norm_path(item.get("Path") or "")
                if path.startswith(target_norm + "/"):
                    found = item
                    break
        if not found:
            raise EmbyError(
                f"Emby 中找不到对应条目：{emby_path}。请检查 Emby 路径映射与媒体库扫描范围。"
            )
        params = {
            "Recursive": "true",
            "MetadataRefreshMode": "FullRefresh",
            "ImageRefreshMode": "Default",
            "ReplaceAllMetadata": "false",
            "ReplaceAllImages": "false",
        }
        r = client.post(f"/emby/Items/{found['Id']}/Refresh", params=params)
        r.raise_for_status()
    return {
        "ok": True,
        "item_id": found["Id"],
        "item_name": found.get("Name") or "",
        "emby_path": found.get("Path") or emby_path,
        "mapped_path": emby_path,
        "message": f"已通知 Emby 刷新「{found.get('Name') or row['title']}」",
    }


def refresh_library():
    """通知 Emby 立即扫描媒体库，让重命名后的磁盘文件与 NFO 生效。"""
    url, key = _config()
    try:
        with _client(url, key) as client:
            # POST /emby/Library/Refresh 触发全库扫描；Emby 会重新读取磁盘
            # 文件名与 NFO <title>，修正刮削/重命名后仍显示旧名的问题。
            r = client.post("/emby/Library/Refresh")
            r.raise_for_status()
            return {"ok": True, "message": "已通知 Emby 开始扫描媒体库"}
    except EmbyError:
        raise
    except Exception as exc:
        raise EmbyError(f"通知 Emby 刷新失败：{exc}")


def list_audio_items():
    """Return {normalized_path: emby_item_id} for all audio items in Emby."""
    url, key = _config()
    user_id = _get_user_id(_client(url, key), (get_settings().get("emby_user_id") or "").strip())
    mapping = {}
    start = 0
    limit = 2000
    with _client(url, key) as client:
        while True:
            r = client.get(
                "/emby/Items",
                params={
                    "Recursive": "true",
                    "IncludeItemTypes": "Audio",
                    "Fields": "Path",
                    "StartIndex": start,
                    "Limit": limit,
                    "UserId": user_id,
                },
            )
            r.raise_for_status()
            items = (r.json() or {}).get("Items") or []
            for item in items:
                path = item.get("Path")
                if path:
                    mapping[_norm_path(path)] = item["Id"]
            if len(items) < limit:
                break
            start += limit
    return mapping, user_id


def _norm_path(path):
    import os
    import unicodedata
    path = unicodedata.normalize("NFC", (path or "")).replace("\\", "/")
    return os.path.normpath(path).lower()


def _existing_playlist_id(client, name, user_id):
    r = client.get(
        "/emby/Items",
        params={
            "Recursive": "true",
            "IncludeItemTypes": "Playlist",
            "StartIndex": 0,
            "Limit": 500,
            "UserId": user_id,
        },
    )
    r.raise_for_status()
    for item in (r.json() or {}).get("Items") or []:
        if item.get("Name") == name and (item.get("MediaType") or "").lower() == "audio":
            return item["Id"]
    return None


def sync_playlist(playlist):
    """Create or replace a playlist on Emby. Returns a result summary."""
    url, key = _config()
    mapping, user_id = list_audio_items()
    tracks = playlist["tracks"]
    matched_ids, missing = [], []
    for t in tracks:
        item_id = mapping.get(_norm_path(t["path"]))
        if item_id:
            matched_ids.append(item_id)
        else:
            missing.append(t["title"] or t["path"])
    if not matched_ids:
        raise EmbyError(
            "没有曲目能匹配到 Emby 媒体库。请确认这些文件已加入 Emby 音乐库且路径一致。"
        )

    name = playlist["name"]
    with _client(url, key) as client:
        existing = _existing_playlist_id(client, name, user_id)
        if existing:
            # 删除旧条目后重建，保证顺序与内容一致
            r = client.get(f"/emby/Playlists/{existing}/Items", params={"UserId": user_id})
            r.raise_for_status()
            entries = [
                it["PlaylistItemId"]
                for it in (r.json() or {}).get("Items") or []
                if it.get("PlaylistItemId")
            ]
            if entries:
                r = client.request(
                    "DELETE",
                    f"/emby/Playlists/{existing}/Items",
                    params={"EntryIds": ",".join(entries)},
                )
                r.raise_for_status()
        # 分批添加，减少 URL 长度
        playlist_id = existing
        batch_size = 200
        for i in range(0, len(matched_ids), batch_size):
            batch = matched_ids[i:i + batch_size]
            if playlist_id:
                r = client.post(
                    f"/emby/Playlists/{playlist_id}/Items",
                    params={"Ids": ",".join(batch), "UserId": user_id},
                )
                r.raise_for_status()
            else:
                r = client.post(
                    "/emby/Playlists",
                    params={
                        "Name": name,
                        "Ids": ",".join(batch),
                        "UserId": user_id,
                        "MediaType": "Audio",
                    },
                )
                r.raise_for_status()
                playlist_id = (r.json() or {}).get("Id")
                if not playlist_id:
                    raise EmbyError("Emby 创建播放列表未返回 Id")

    return {
        "playlist_id": playlist_id,
        "synced": len(matched_ids),
        "missing": missing,
        "replaced": bool(existing),
    }
