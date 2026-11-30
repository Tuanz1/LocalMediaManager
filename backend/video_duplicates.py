"""影视重复候选检测与安全删除。

设计约束（对应 docs/影视模块需求规格说明书 FR-DUP-01..06）：

* 分组只是「候选」：标题归一 + 年份，或共享外部 ID（TMDB/IMDb/TVDB）。
* 节目额外要求季集有交集，避免把同名不同季合成一组（误删风险最高的一类）。
* 每组给出 exact / likely 置信度与质量排序，推荐项仅作建议，**不自动删除**。
* 真正删除前重新检测并逐项校验：被删条目必须仍在重复组里、不能是用户指定的
  保留项、每组至少留一个。任一项不满足则整批拒绝。
* 文件一律走系统废纸篓，并写 operations 记录。
"""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from db import connect, log_operation, row_to_dict
from send2trash import send2trash
from video_naming import _same_file_content
from video_scrape import clean_search_title

SIDECAR_EXTS = {".nfo", ".srt", ".ass", ".ssa", ".sub", ".idx", ".jpg", ".jpeg", ".png", ".webp"}
_SEASON_WORD_RE = re.compile(
    r"(第[一二三四五六七八九十百零\d]+季|season\s*\d+|s\d{1,2}\b)", re.I
)


# ---------------------------------------------------------------- 纯函数（可单测）

def norm_title(value):
    """归一片名：去技术标签 / 标点 / 季序号，用于同名候选分组。"""
    text = clean_search_title(value or "")
    text = _SEASON_WORD_RE.sub(" ", text)
    text = re.sub(r"[（(]\s*(?:19|20)\d{2}\s*[)）]", " ", text)
    return re.sub(r"[\s\W_]+", "", text.lower())


def norm_year(value):
    match = re.search(r"(19|20)\d{2}", str(value or ""))
    return match.group(0) if match else ""


def group_keys(title):
    """一个条目可命中多个候选桶（同名同年 / 各外部 ID）。"""
    keys = set()
    name = norm_title(title.get("title"))
    if name:
        keys.add(f"name:{name}|{norm_year(title.get('year'))}")
    for column in ("tmdb_id", "imdb_id", "tvdb_id"):
        value = str(title.get(column) or "").strip()
        if value:
            keys.add(f"{column}:{value}")
    return keys


def resolution_score(value):
    match = re.search(r"(\d{3,4})\s*p", str(value or ""), re.I)
    height = int(match.group(1)) if match else 0
    if height >= 2160:
        return 30
    if height >= 1080:
        return 24
    if height >= 720:
        return 15
    if height >= 480:
        return 8
    return 0


def _hdr_score(value):
    text = str(value or "").lower()
    if "dolby" in text or "dovi" in text or "dv" == text:
        return 15
    if "hdr10" in text or "hdr" in text:
        return 12
    if "hlg" in text:
        return 8
    return 0


def _codec_score(value):
    text = str(value or "").lower()
    if "av1" in text or "hevc" in text or "h265" in text or "x265" in text:
        return 15
    if "h264" in text or "avc" in text or "x264" in text:
        return 9
    return 5 if text else 0


def _audio_score(codec, channels):
    text = str(codec or "").lower()
    ch = int(channels or 0)
    if any(k in text for k in ("truehd", "dts", "flac", "pcm", "opus")):
        return 15 if ch >= 6 else 12
    if ch >= 6:
        return 11
    if text:
        return 6
    return 0


def quality_score(item):
    """规格附录的加权评分：分辨率 30 / HDR 15 / 编码 15 / 音频 15 /
    码率 10 / 体积 5 / 完整度 10。仅用于排序建议，不触发删除。"""
    score = resolution_score(item.get("resolution"))
    score += _hdr_score(item.get("hdr"))
    score += _codec_score(item.get("codec"))
    score += _audio_score(item.get("audio_codec"), item.get("audio_channels"))
    # 库里 bitrate 来自 ffprobe 的 bit_rate，单位是 bit/s。
    mbps = int(item.get("bitrate") or 0) / 1_000_000
    if mbps >= 40:
        score += 10
    elif mbps >= 15:
        score += 8
    elif mbps >= 8:
        score += 5
    elif mbps >= 3:
        score += 3
    size = int(item.get("total_size") or 0)
    if size >= 20 * 1024 ** 3:
        score += 5
    elif size >= 8 * 1024 ** 3:
        score += 3
    elif size >= 2 * 1024 ** 3:
        score += 1
    if item.get("has_nfo"):
        score += 4
    if item.get("has_subtitle"):
        score += 4
    if item.get("file_count", 0) > 0:
        score += 2
    return score


def quality_label(item):
    parts = []
    if item.get("resolution"):
        parts.append(item["resolution"])
    if item.get("codec"):
        parts.append(str(item["codec"]).upper())
    if item.get("hdr"):
        parts.append(str(item["hdr"]).upper())
    if item.get("bit_depth") and int(item["bit_depth"]) > 8:
        parts.append(f"{item['bit_depth']}bit")
    if item.get("frame_rate"):
        parts.append(f"{item['frame_rate']}fps")
    if item.get("audio_codec"):
        audio = str(item["audio_codec"]).upper()
        if item.get("audio_channels"):
            audio += f" {item['audio_channels']}ch"
        parts.append(audio)
    if item.get("bitrate"):
        parts.append(f"{int(item['bitrate']) / 1_000_000:.1f}Mbps")
    if item.get("media_type") == "tv" and item.get("episode_count"):
        parts.append(f"{item['episode_count']}集/{item.get('season_count') or 1}季")
    return " · ".join(parts) or "暂无技术信息"


class _DSU:
    def __init__(self, ids):
        self.parent = {i: i for i in ids}

    def find(self, item):
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, left, right):
        a, b = self.find(left), self.find(right)
        if a != b:
            self.parent[b] = a


# ---------------------------------------------------------------- 检测

def detect(media_type=None):
    """返回重复候选组列表，按组内条目数降序。"""
    with connect() as conn:
        sql = "SELECT * FROM media_titles WHERE media_type IN ('movie','tv')"
        params = []
        if media_type in ("movie", "tv"):
            sql += " AND media_type=?"
            params.append(media_type)
        titles = [row_to_dict(r) for r in conn.execute(sql, params).fetchall()]
        files = defaultdict(list)
        for table in ("movie_files", "tv_episodes"):
            for row in conn.execute(f"SELECT * FROM {table}"):
                item = row_to_dict(row)
                item["_table"] = table
                files[item["title_id"]].append(item)

    by_id = {t["id"]: t for t in titles}
    buckets = defaultdict(list)
    for title in titles:
        for key in group_keys(title):
            buckets[key].append(title["id"])

    dsu = _DSU(by_id)
    for ids in buckets.values():
        for other in ids[1:]:
            dsu.union(ids[0], other)
    raw_groups = defaultdict(list)
    for title_id in by_id:
        raw_groups[dsu.find(title_id)].append(title_id)

    def episode_keys(title_id):
        return {
            f"{int(f.get('season_number') or 0)}|{int(f.get('episode_number') or 0)}"
            for f in files.get(title_id, [])
            if f["_table"] == "tv_episodes"
        }

    groups = []
    for ids in raw_groups.values():
        ids = sorted(ids)
        if len(ids) < 2:
            continue
        kind = by_id[ids[0]]["media_type"]
        members = ids
        # 节目：同名但季集完全不相交时拆开，防止把「第一季」「第二季」当成重复。
        if kind == "tv":
            ep_sets = {tid: episode_keys(tid) for tid in ids}
            if any(ep_sets.values()):
                sub = _DSU(ids)
                for i, left in enumerate(ids):
                    for right in ids[i + 1:]:
                        if ep_sets[left] & ep_sets[right] or not ep_sets[left] or not ep_sets[right]:
                            sub.union(left, right)
                parts = defaultdict(list)
                for tid in ids:
                    parts[sub.find(tid)].append(tid)
                members = max(parts.values(), key=len)
                if len(members) < 2:
                    continue
            # 不同 media_type 不会进同一组；这里只可能为 tv。
        groups.append((kind, members))

    result = []
    for kind, members in groups:
        items = [_summarize(by_id[tid], files.get(tid, [])) for tid in members]
        exact = _shared_external_id([by_id[tid] for tid in members]) or _content_identical(
            [files.get(tid, []) for tid in members]
        )
        confidence = "exact" if exact else "likely"
        items.sort(key=lambda x: (
            quality_score(x), int(x.get("episode_count") or x.get("file_count") or 0),
            int(x.get("total_size") or 0), -int(x["id"]),
        ), reverse=True)
        for index, item in enumerate(items):
            item["recommended"] = index == 0
        key = f"{kind}:{':'.join(str(i) for i in sorted(members))}"
        result.append({
            "key": key,
            "media_type": kind,
            "confidence": confidence,
            "count": len(items),
            "keep_id": items[0]["id"],
            "items": items,
        })
    result.sort(key=lambda g: (-int(g["confidence"] == "exact"), -g["count"], g["key"]))
    return result


def _summarize(title, rows):
    videos = [r for r in rows if r["_table"] in ("movie_files", "tv_episodes")]
    seasons = {int(r.get("season_number") or 0) for r in rows if r["_table"] == "tv_episodes"}
    best = {"resolution": "", "codec": "", "hdr": "", "bit_depth": 0, "frame_rate": "",
            "audio_codec": "", "audio_channels": 0, "bitrate": 0}
    size = 0
    for row in videos:
        size += int(row.get("size") or 0)
        if resolution_score(row.get("resolution")) > resolution_score(best["resolution"]):
            best["resolution"] = row.get("resolution") or ""
        if _codec_score(row.get("codec")) > _codec_score(best["codec"]):
            best["codec"] = row.get("codec") or ""
        if _hdr_score(row.get("hdr")) > _hdr_score(best["hdr"]):
            best["hdr"] = row.get("hdr") or ""
        best["bit_depth"] = max(best["bit_depth"], int(row.get("bit_depth") or 0))
        best["frame_rate"] = best["frame_rate"] or (row.get("frame_rate") or "")
        if _audio_score(row.get("audio_codec"), row.get("audio_channels")) > _audio_score(
                best["audio_codec"], best["audio_channels"]):
            best["audio_codec"] = row.get("audio_codec") or ""
            best["audio_channels"] = int(row.get("audio_channels") or 0)
        best["bitrate"] = max(best["bitrate"], int(row.get("bitrate") or 0))
    episode_nums = sorted(
        int(r.get("episode_number") or 0) for r in videos if r["_table"] == "tv_episodes"
    )
    first = videos[0] if videos else {}
    path = first.get("path") or ""
    item = {
        "id": title["id"],
        "title": title.get("title") or "",
        "year": title.get("year") or "",
        "media_type": title["media_type"],
        "tmdb_id": title.get("tmdb_id") or "",
        "folder": str(Path(path).parent) if path else "",
        "rel_path": first.get("rel_path") or "",
        "file_count": len(videos),
        "episode_count": len(episode_nums) if title["media_type"] == "tv" else 0,
        "season_count": len(seasons) if title["media_type"] == "tv" else 0,
        "episode_summary": (
            f"S{min(seasons):02d}E{min(episode_nums):02d}–S{max(seasons):02d}E{max(episode_nums):02d}"
            if episode_nums and seasons else ""
        ),
        "total_size": size,
        "has_nfo": any(int(r.get("has_nfo") or 0) for r in videos),
        "has_subtitle": any(int(r.get("has_subtitle") or 0) for r in videos),
        **best,
    }
    item["quality_score"] = quality_score(item)
    item["quality_label"] = quality_label(item)
    return item


def _shared_external_id(titles):
    for column in ("tmdb_id", "imdb_id", "tvdb_id"):
        values = [str(t.get(column) or "").strip() for t in titles]
        if values and all(values) and len(set(values)) == 1:
            return True
    return False


def _content_identical(file_sets):
    """任两条目的视频存在同内容文件 → 强证据（同 inode / 采样哈希一致）。"""
    sets = []
    for rows in file_sets:
        paths = [Path(r["path"]) for r in rows if r.get("path")]
        if paths:
            sets.append(paths[:12])  # 大剧集只取前若干集做证据，避免过多 IO
    for i, left in enumerate(sets):
        for right in sets[i + 1:]:
            for a in left:
                for b in right:
                    if a.exists() and b.exists() and a.stat().st_size == b.stat().st_size:
                        if _same_file_content(a, b):
                            return True
    return False


# ---------------------------------------------------------------- 删除

def validate_selection(selections):
    """删除前校验：重新检测，拒绝任何不属于重复组 / 被指定保留 / 删空一组的提交。"""
    if not selections:
        raise ValueError("未选择要删除的条目")
    current = {group["key"]: group for group in detect()}
    errors, to_delete, seen = [], [], set()
    for selection in selections:
        key = str(selection.get("key") or "")
        group = current.get(key)
        if not group:
            errors.append("重复组已变化，请重新检测后再删除")
            continue
        ids = {item["id"] for item in group["items"]}
        keep = selection.get("keep_id")
        if keep not in ids:
            errors.append(f"保留项 {keep} 不在重复组内")
            continue
        try:
            targets = [int(value) for value in (selection.get("delete_ids") or [])]
        except (TypeError, ValueError):
            errors.append("删除项格式错误")
            continue
        if not targets:
            continue
        if len(ids) - len(set(targets)) < 1:
            errors.append("每组至少要保留一个条目")
            continue
        for target in targets:
            if target == keep:
                errors.append("不能删除你指定保留的条目")
            elif target not in ids:
                errors.append(f"条目 {target} 不在重复组内，拒绝删除")
            elif target in seen:
                errors.append(f"条目 {target} 重复提交")
            else:
                seen.add(target)
                to_delete.append(target)
    if errors:
        raise ValueError("；".join(dict.fromkeys(errors)))
    if not to_delete:
        raise ValueError("没有可删除的条目")
    return to_delete


def _files_to_trash(conn, title_id, media_type):
    """只取索引引用的视频及同名词条附属文件，不碰目录里的其他媒体。"""
    paths = set()
    table = "movie_files" if media_type == "movie" else "tv_episodes"
    videos = [row_to_dict(r) for r in conn.execute(
        f"SELECT path, rel_path, has_nfo FROM {table} WHERE title_id=?", (title_id,)
    ).fetchall()]
    for row in videos:
        path = Path(row.get("path") or "")
        if path.exists():
            paths.add(path)
            stem = path.stem
            try:
                for sidecar in path.parent.iterdir():
                    if not sidecar.is_file() or sidecar.suffix.lower() not in SIDECAR_EXTS:
                        continue
                    if sidecar.name.startswith(stem):
                        paths.add(sidecar)
            except OSError:
                pass
    related = [title_id]
    if media_type == "tv":
        related += [r[0] for r in conn.execute(
            "SELECT id FROM tv_seasons WHERE title_id=?", (title_id,)
        ).fetchall()]
    for owner_id in related:
        for row in conn.execute(
            "SELECT local_path FROM media_images WHERE owner_type='title' AND owner_id=?", (owner_id,)
        ).fetchall():
            path = Path(row[0] or "")
            if path.exists():
                paths.add(path)
    return sorted(paths, key=lambda p: str(p))


def delete_titles(title_ids, task_id=None, report=None, cancelled=None):
    """把重复条目引用的文件移入废纸篓，再清理索引；不删除目录本身。"""
    done, errors = 0, []
    total = len(title_ids)
    for title_id in title_ids:
        if cancelled and cancelled():
            break
        with connect() as conn:
            row = conn.execute(
                "SELECT id,title,media_type FROM media_titles WHERE id=?", (title_id,)
            ).fetchone()
            if not row:
                errors.append(f"条目 {title_id} 不在索引中")
                continue
            title = row_to_dict(row)
            paths = _files_to_trash(conn, title_id, title["media_type"])
        for path in paths:
            try:
                send2trash(str(path))
                log_operation("delete", str(path), {
                    "path": str(path), "title": title.get("title", ""), "title_id": title_id,
                }, {}, None, task_id)
            except Exception as exc:
                errors.append(f"{path.name}: {exc}")
        with connect() as conn:
            if title["media_type"] == "movie":
                conn.execute("DELETE FROM movie_files WHERE title_id=?", (title_id,))
            else:
                season_ids = [r[0] for r in conn.execute(
                    "SELECT id FROM tv_seasons WHERE title_id=?", (title_id,)
                ).fetchall()]
                for season_id in season_ids:
                    conn.execute("DELETE FROM tv_episodes WHERE season_id=?", (season_id,))
                conn.execute("DELETE FROM tv_episodes WHERE title_id=?", (title_id,))
                conn.execute("DELETE FROM tv_seasons WHERE title_id=?", (title_id,))
            conn.execute("DELETE FROM media_credits WHERE owner_type='title' AND owner_id=?", (title_id,))
            conn.execute("DELETE FROM media_images WHERE owner_type='title' AND owner_id=?", (title_id,))
            conn.execute("DELETE FROM media_titles WHERE id=?", (title_id,))
        done += 1
        if report:
            report(done=done, message=f"已删除重复条目 {done}/{total}：{title.get('title', '')}")
    return {
        "done": done,
        "errors": errors,
        "message": f"已移入废纸篓并移除索引 {done}/{total} 个重复条目",
    }
