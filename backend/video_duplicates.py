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

from db import connect, row_to_dict
from file_ops import trash_paths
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


_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
              "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_number(text):
    text = str(text or "").strip()
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if text.startswith("十"):
        return 10 + _CN_DIGITS.get(text[1:], 0)
    if "十" in text:
        left, right = text.split("十", 1)
        return _CN_DIGITS.get(left, 1) * 10 + _CN_DIGITS.get(right, 0)
    return _CN_DIGITS.get(text, 0)


def _path_season_markers(rows):
    """从文件路径的目录名里提取季标记，用来拆开「第一季 SP / 第二季 SP」这类误报。

    只看目录名中的「第X季 / Season NN / SNN」，不扫文件名里的 ``[S1-S3 Fin]``
    这类合集标签，否则所有季都会拿到同一组标记。
    """
    markers = set()
    for row in rows or []:
        path = str(row.get("path") or "")
        for part in Path(path).parts[:-1]:
            match = re.search(r"第([一二三四五六七八九十\d]+)季", part)
            if match:
                number = _cn_number(match.group(1))
                if number:
                    markers.add(number)
                continue
            match = re.fullmatch(r"(?:season\s*|s)\s*0*(\d{1,2})", part, re.I)
            if match:
                markers.add(int(match.group(1)))
    return markers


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
            season_marks = {tid: _path_season_markers(files.get(tid, [])) for tid in ids}
            if any(ep_sets.values()):
                sub = _DSU(ids)
                for i, left in enumerate(ids):
                    for right in ids[i + 1:]:
                        # 第一季 SP 与第二季 SP 虽然都是 S00E01，但目录季标记不同，
                        # 不能当作同一集重复；缺失标记时才退回按集号判断。
                        lmark, rmark = season_marks[left], season_marks[right]
                        season_ok = (not lmark or not rmark or bool(lmark & rmark))
                        episode_ok = (ep_sets[left] & ep_sets[right]
                                      or not ep_sets[left] or not ep_sets[right])
                        if episode_ok and season_ok:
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
        file_sets = [files.get(tid, []) for tid in members]
        shared_id = _shared_external_id([by_id[tid] for tid in members])
        same_bytes = _content_identical(file_sets)
        same_metadata = _metadata_identical(file_sets)
        exact = shared_id or same_bytes
        confidence = "exact" if exact else "likely"
        evidence = []
        if shared_id:
            evidence.append("外部 ID 一致")
        if same_bytes:
            evidence.append("采样哈希一致")
        if same_metadata:
            evidence.append("体积/时长一致")
        match_strength = "strong" if exact else ("medium" if same_metadata else "weak")
        # 已锁定条目 keep 优先：排在最前，只提示、不进待删集合。
        items.sort(key=lambda x: (
            int(x.get("locked") or 0), quality_score(x),
            int(x.get("episode_count") or x.get("file_count") or 0),
            int(x.get("total_size") or 0), -int(x["id"]),
        ), reverse=True)
        for index, item in enumerate(items):
            item["recommended"] = index == 0 or bool(item.get("locked"))
        key = f"{kind}:{':'.join(str(i) for i in sorted(members))}"
        keep_id = next((i["id"] for i in items if i.get("locked")), items[0]["id"])
        result.append({
            "key": key,
            "media_type": kind,
            "confidence": confidence,
            "match_strength": match_strength,
            "evidence": evidence,
            "count": len(items),
            "keep_id": keep_id,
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
        "locked": int(title.get("locked") or 0),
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


def _video_metadata_match(left, right):
    """二级校验：体积接近 + 时长接近 + 技术规格一致，降低同名误判。

    只使用扫描时已经入库的字段，不额外读视频文件，适合全库范围使用。
    """
    sa, sb = int(left.get("size") or 0), int(right.get("size") or 0)
    if not sa or not sb:
        return False
    if abs(sa - sb) / max(sa, sb) > 0.02:  # 同片不同压制通常体积差很多
        return False
    da, db = float(left.get("duration") or 0), float(right.get("duration") or 0)
    if da and db and abs(da - db) > 2:
        return False
    for key in ("resolution", "codec", "audio_codec"):
        a, b = str(left.get(key) or "").lower(), str(right.get(key) or "").lower()
        if a and b and a != b:
            return False
    return True


def _metadata_identical(file_sets):
    """任两条目的视频在体积/时长/规格上高度一致 → 中等强度证据。"""
    for i, left in enumerate(file_sets):
        for right in file_sets[i + 1:]:
            for a in left[:12]:
                for b in right[:12]:
                    if _video_metadata_match(a, b):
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
        trashed = trash_paths(
            paths, report=None, cancelled=cancelled, workers=4, task_id=task_id,
            label="移到废纸篓",
            before={"title": title.get("title", ""), "title_id": title_id},
        )
        errors.extend(f"{Path(p).name}: {reason}" for p, reason in trashed["errors"])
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
            conn.execute("DELETE FROM media_themes WHERE title_id=?", (title_id,))
            conn.execute("DELETE FROM media_titles WHERE id=?", (title_id,))
        done += 1
        if report:
            report(done=done, message=f"已删除重复条目 {done}/{total}：{title.get('title', '')}")
    return {
        "done": done,
        "errors": errors,
        "message": f"已移入废纸篓并移除索引 {done}/{total} 个重复条目",
    }
