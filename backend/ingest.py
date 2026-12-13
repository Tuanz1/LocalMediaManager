"""下载目录整理器（Ingest）。

场景：一个或多个「下载目录」里混装音乐 / 电影 / 节目，命名可能是谐音或
拼音首字母缩写。流程：

    扫描（顶层条目为最小单元）→ 分类（音乐 / 电影 / 节目）→ 识别标题
    → 待办清单人工确认 → 迁移到「本目录下的 电影 / 节目 / 音乐 子目录」

一期范围：目录内迁移（不迁往媒体库 sources），同卷 rename；目标已存在时
按内容合并（多季分文件夹场景）。
"""
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from config import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS, is_junk_file_name
from db import connect, get_settings, set_setting
import intake_classify
import media_roots

# 未完成下载的标记：出现任意一个都不参与整理，避免把半成品搬走
INCOMPLETE_SUFFIXES = (".qkdownloading", ".downloading", ".part", ".crdownload",
                       ".aria2", "!qb", ".tmp")
DEFAULT_CATEGORY_DIRS = {"movie": "电影", "tv": "节目", "music": "音乐"}
SETTING_DIRS = "intake_dirs"
SETTING_CAT = "intake_category_dirs"
ITEM_STATUSES = ("pending", "identified", "confirmed", "moved", "skipped",
                 "incomplete", "failed")


def _now():
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 配置

def get_config():
    """下载目录列表 + 分类子目录名。"""
    settings = get_settings()
    try:
        dirs = json.loads(settings.get(SETTING_DIRS) or "[]")
    except ValueError:
        dirs = []
    try:
        cats = json.loads(settings.get(SETTING_CAT) or "{}")
    except ValueError:
        cats = {}
    categories = {**DEFAULT_CATEGORY_DIRS, **{k: v for k, v in (cats or {}).items() if v}}
    return {
        "dirs": [d for d in dirs if isinstance(d, str) and d.strip()],
        "categories": categories,
    }


def save_config(dirs=None, categories=None):
    current = get_config()
    if dirs is not None:
        cleaned = []
        for value in dirs:
            text = str(value or "").strip()
            if not text:
                continue
            path = Path(text).expanduser()
            if not path.is_absolute():
                raise ValueError(f"目录必须是绝对路径：{text}")
            if str(path) not in cleaned:
                cleaned.append(str(path))
        set_setting(SETTING_DIRS, json.dumps(cleaned, ensure_ascii=False))
    if categories:
        merged = {**current["categories"]}
        for key in ("movie", "tv", "music"):
            value = str((categories or {}).get(key) or "").strip()
            if value:
                if "/" in value or "\\" in value:
                    raise ValueError("分类子目录名不能包含路径分隔符")
                merged[key] = value
        set_setting(SETTING_CAT, json.dumps(merged, ensure_ascii=False))
    return get_config()


# ---------------------------------------------------------------- 扫描

def _unit_files(path, max_depth=None):
    """遍历一个顶层条目，收集扩展名统计与未完成标记。

    max_depth 限制目录遍历深度（相对条目根），避免超大目录把扫描卡死。
    """
    from video_scanner import _dir_episode_info
    stats = {"audio": 0, "video": 0, "other": 0, "size": 0,
             "incomplete": False, "season_dirs": set(), "videos": [],
             "audios": []}
    if path.is_file():
        targets = [path]
    else:
        targets = []
        root_parts = len(path.parts)
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            current = Path(dirpath)
            depth = len(current.parts) - root_parts
            for name in dirnames:
                dir_season, _ = _dir_episode_info(name)
                if dir_season is not None or name.lower() in ("specials", "special", "extras"):
                    stats["season_dirs"].add(name)
            for name in filenames:
                targets.append(current / name)
            if max_depth is not None and depth >= max_depth:
                dirnames[:] = []
    for file in targets:
        lower = file.name.lower()
        if lower.endswith(INCOMPLETE_SUFFIXES):
            stats["incomplete"] = True
            continue
        if is_junk_file_name(file.name):
            continue
        suffix = file.suffix.lower()
        try:
            stats["size"] += file.stat().st_size
        except OSError:
            pass
        # .mp4 同时在音频/视频扩展名表里（音乐库兼容 m4a 式的 mp4 音频），
        # 但在下载目录里绝大多数是视频；先按视频归类，避免整部剧被误判为音乐。
        if suffix in AUDIO_EXTENSIONS and suffix not in VIDEO_EXTENSIONS:
            stats["audio"] += 1
            stats["audios"].append(str(file))
        elif suffix in VIDEO_EXTENSIONS:
            stats["video"] += 1
            stats["videos"].append(str(file))
        else:
            stats["other"] += 1
    return stats


# 「一周的朋友 1.mkv」「一周的朋友第08集.mp4」这类纯数字编号，
# parse_video_name 不认（它会把尾巴的数字留在标题里），单独识别。
_NUM_EP_RE = re.compile(r"^(?P<prefix>.+?)[\s._\-]*(?:第)?(?P<num>\d{1,4})(?:集)?$")


def _parse_numeric_episode(name):
    """返回 (公共标题, 集号)，不是纯数字结尾时返回 None。"""
    stem = Path(name).stem
    match = _NUM_EP_RE.match(stem)
    if not match:
        return None
    prefix = re.sub(r"[\s._\-]+$", "", match.group("prefix")).strip()
    number = int(match.group("num"))
    if not prefix or len(prefix) < 2 or not 0 < number <= 9999:
        return None
    return prefix, number


def _numeric_episode_signals(videos):
    """把同名的纯数字编号文件聚成一组，返回最像剧集的一组。"""
    groups = {}
    for raw in videos[:200]:
        found = _parse_numeric_episode(Path(raw).name)
        if not found:
            continue
        prefix, number = found
        groups.setdefault(prefix, {}).setdefault(Path(raw).stem, number)
    best = None
    for prefix, files in groups.items():
        numbers = sorted(set(files.values()))
        # 至少两集、编号从 1/2 起步且足够连续，避免把「精选 3 / 精选 99」误判为剧集。
        if len(numbers) < 2 or numbers[0] > 2 or len(numbers) < numbers[-1] * 0.5:
            continue
        score = (len(numbers), -len(prefix))
        if best is None or score > best[0]:
            best = (score, {"prefix": prefix, "numbers": numbers, "files": files})
    return best[1] if best else None


def _video_signals(videos):
    """从视频文件名提炼剧集信号：集号数量、季目录、季数。"""
    from video_scanner import parse_video_name
    episodes = 0
    seasons = set()
    parsed = []
    for raw in videos[:200]:
        info = parse_video_name(Path(raw).name)
        parsed.append((raw, info))
        if int(info.get("episode") or 0) > 0:
            episodes += 1
            seasons.add(int(info.get("season") or 0))
    return {"episodes": episodes, "seasons": seasons, "parsed": parsed,
            "numeric": _numeric_episode_signals(videos)}


def _build_unit(entry):
    """组装一个顶层条目的结构单元，供 ``intake_classify.classify`` 使用。

    只做本地结构遍历（文件名/扩展名计数/体积/季目录/命名特征），零 Provider 请求。
    """
    stats = _unit_files(entry)
    signals = _video_signals(stats["videos"])
    sizes = {}
    for raw in stats["videos"]:
        try:
            sizes[raw] = Path(raw).stat().st_size
        except OSError:
            sizes[raw] = 0
    return {
        "name": entry.name,
        "video": stats["video"],
        "audio": stats["audio"],
        "other": stats["other"],
        "season_dirs": sorted(stats["season_dirs"]),
        "videos": stats["videos"],
        "episodes": signals["episodes"],
        "numeric": signals.get("numeric"),
        "parsed": signals["parsed"],
        "sizes": sizes,
        "durations": {},
    }


# 新 media_kind → 旧 kind 映射（保持 auto_scrape / identify / apply 流程兼容）
_MEDIA_KIND_TO_LEGACY = {
    "music": "music", "tv": "tv", "movie": "movie",
    "movie_series": "movie", "mixed": "unknown", "unknown": "unknown",
}


def _library_kind(row):
    """迁移目标类目用哪个类型：动漫 / 剧场版动画 走 media_kind，其余沿用旧 kind。"""
    media_kind = str(row.get("media_kind") or "").strip()
    if media_kind in ("anime", "anime_movie"):
        return media_kind
    return str(row.get("kind") or "")


def classify_unit(path):
    """判定顶层条目属于 音乐 / 电影 / 节目，并附带新的 media_kind 分类。

    返回 dict：kind（旧）、media_kind（新）、confidence、title_guess、
    clean_title、year、season_count、reason、children（mixed 时非空）。
    """
    from video_scanner import parse_video_name

    unit = _build_unit(path)
    result = intake_classify.classify(unit)
    name = path.name
    name_info = parse_video_name(name)
    title_guess = str(name_info.get("title") or name).strip() or name
    year = str(name_info.get("year") or "")
    media_kind = result["media_kind"]

    numeric = unit.get("numeric")
    clean_title = (
        numeric["prefix"]
        if numeric and len(numeric.get("numbers") or []) >= 2
        else ""
    )
    seasons = {int(i.get("season") or 0) for _, i in unit["parsed"]
               if int(i.get("season") or 0) > 0}
    season_count = len(seasons) or len(unit.get("season_dirs") or [])
    if media_kind in ("movie", "movie_series", "mixed", "unknown"):
        season_count = 0

    return {
        "kind": _MEDIA_KIND_TO_LEGACY[media_kind],
        "media_kind": media_kind,
        "confidence": result["confidence"],
        "title_guess": title_guess,
        "clean_title": clean_title or title_guess,
        "year": year,
        "season_count": season_count,
        "reason": result["reason"],
        "children": result.get("children") or [],
    }


def _is_within(path, roots):
    for root in roots:
        try:
            path.resolve().relative_to(Path(root).resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def _unit_audio_tags(unit_path):
    """音乐单元读取首个音频文件的标签，用于专辑级命名。"""
    from metadata import read_metadata
    if unit_path.is_file():
        candidates = [unit_path] if unit_path.suffix.lower() in AUDIO_EXTENSIONS else []
    else:
        candidates = []
        for dirpath, dirnames, filenames in os.walk(unit_path):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for name in sorted(filenames):
                file = Path(dirpath) / name
                if file.suffix.lower() in AUDIO_EXTENSIONS:
                    candidates.append(file)
                    break
            if candidates:
                break
    if not candidates:
        return {}
    meta = {}
    try:
        meta = read_metadata(candidates[0]) or {}
    except Exception:
        meta = {}
    return {
        "artist": (meta.get("album_artist") or meta.get("artist") or "").strip(),
        "album": (meta.get("album") or "").strip(),
        "year": str(meta.get("year") or "").strip(),
    }


def _repair_legacy_mp4_stats():
    """修正旧库里 mp4 被计成音频的已迁移条目统计（不产生新待办）。"""
    fixed = 0
    with connect() as conn:
        stale = conn.execute(
            "SELECT id,target_name,reason FROM intake_items "
            "WHERE status='moved' AND video_count=0 AND audio_count>0 "
            "AND target_name!=''").fetchall()
        for row in stale:
            target = Path(row["target_name"])
            if not target.exists():
                continue
            stats = _unit_files(target)
            if not stats["video"]:
                continue
            reason = row["reason"]
            if "只有音频" in (reason or ""):
                reason = "已修正统计：mp4 按视频计算"
            conn.execute(
                "UPDATE intake_items SET video_count=?,audio_count=?,file_count=?,size=?,"
                "reason=?,updated_at=? WHERE id=?",
                (stats["video"], stats["audio"],
                 stats["audio"] + stats["video"] + stats["other"],
                 stats["size"], reason, _now(), row["id"]),
            )
            fixed += 1
    return fixed


def _delete_intake_item(conn, item_id):
    """删除条目及其拆分出的子条目（只动 intake_items 记录，不动磁盘文件）。"""
    conn.execute("DELETE FROM intake_items WHERE parent_id=?", (item_id,))
    conn.execute("DELETE FROM intake_items WHERE id=?", (item_id,))


def _is_hidden_entry(raw_path):
    """条目名以 . 开头即视为隐藏（如 .subtitle-backups），不参与扫描也不保留历史。"""
    name = Path(raw_path).name
    return bool(name) and name.startswith(".")


def scan_intake(report=None, cancelled=None, depth=2, max_items=0):
    """扫描全部下载目录，重建待办清单。

    只做目录结构遍历（零 Provider 请求）；depth 限制单元内目录遍历深度，
    max_items 限制本轮处理的顶层条目数（0 = 不限制），避免大目录卡死。
    """
    config = get_config()
    dirs = [Path(d) for d in config["dirs"]]
    category_names = set(config["categories"].values())
    existing_dirs = [d for d in dirs if d.is_dir()]
    if report:
        report(message=f"扫描 {len(existing_dirs)} 个下载目录")

    found = []
    for root in existing_dirs:
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if cancelled and cancelled():
                break
            if max_items and len(found) >= max_items:
                break
            if is_junk_file_name(entry.name):
                continue
            # 隐藏目录/文件（.subtitle-backups、.DS_Store 之类）不参与扫描，
            # 也不为它们保留任何历史记录。
            if entry.name.startswith("."):
                continue
            if entry.is_dir() and entry.name in category_names:
                continue  # 分类子目录本身不参与扫描
            if entry.is_file() and entry.suffix.lower() in (".tmp", ".qkdownloading"):
                continue
            # .lrc 是音频的歌词侧车：随主音频一起迁移，不单独列为待整理条目。
            # 没有同名音频的孤儿歌词同样无整理意义，一并跳过。
            if entry.is_file() and entry.suffix.lower() == ".lrc":
                continue
            found.append((root, entry))

    with connect() as conn:
        known = {r["path"]: dict(r) for r in conn.execute(
            "SELECT * FROM intake_items").fetchall()}

    total = len(found)
    added = updated = 0
    for index, (root, entry) in enumerate(found, 1):
        if cancelled and cancelled():
            break
        if report and index % 10 == 1:
            report(done=index, total=total, message=f"扫描 {index}/{total}：{entry.name[:20]}")
        path_str = str(entry)
        stats = _unit_files(entry, max_depth=depth)
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            mtime = 0
        old = known.pop(path_str, None)
        # 空目录 / 只有非媒体文件：不再写入 skipped 历史，已有旧记录直接清掉。
        # （多部影片分别归集后留下的空壳目录因此不会重新混进清单。）
        if not stats["incomplete"] and not stats["video"] and not stats["audio"]:
            if old:
                with connect() as conn:
                    _delete_intake_item(conn, old["id"])
            continue
        # 已处理（已迁移/跳过）且内容未变的条目不再打扰
        if old and abs(float(old.get("mtime") or 0) - mtime) < 0.001 and \
                old.get("status") in ("moved", "skipped", "scraped"):
            continue
        if stats["incomplete"]:
            values = {
                "status": "incomplete", "kind": "unknown", "confidence": 0,
                "title_guess": entry.name, "error": "下载未完成（存在临时分块文件）",
                "reason": "下载未完成，不参与整理",
                "file_count": stats["audio"] + stats["video"] + stats["other"],
                "video_count": stats["video"], "audio_count": stats["audio"],
                "size": stats["size"], "mtime": mtime,
                "is_dir": 1 if entry.is_dir() else 0,
                "media_kind": "unknown",
            }
        else:
            result = classify_unit(entry)
            values = {
                "status": "pending", "kind": result["kind"],
                "confidence": result["confidence"],
                "title_guess": result["title_guess"],
                "clean_title": result.get("clean_title") or result["title_guess"],
                "year": result["year"], "season_count": result["season_count"],
                "error": "", "file_count": stats["audio"] + stats["video"] + stats["other"],
                "video_count": stats["video"], "audio_count": stats["audio"],
                "size": stats["size"], "mtime": mtime,
                "is_dir": 1 if entry.is_dir() else 0,
                "reason": result["reason"],
                "media_kind": result["media_kind"],
                "children_json": json.dumps(result.get("children") or [], ensure_ascii=False),
            }
            # 人工改过的标题/类型不能被重扫覆盖，已识别结果也一并保留。
            if old and old.get("manual_title"):
                for key in ("title_guess", "clean_title", "year", "kind"):
                    if old.get(key):
                        values[key] = old[key]
                if old.get("status") in ("identified", "confirmed", "failed"):
                    for key in ("status", "confidence", "candidate_json",
                                "choice_json", "media_id", "target_name", "error"):
                        values[key] = old.get(key) or values.get(key, "" if key != "confidence" else 0)
                values["manual_title"] = 1
        # 人工分类（user_kind）一旦设定，自动分类不得覆盖 media_kind。
        user_kind = (old or {}).get("user_kind") or ""
        if user_kind:
            values["media_kind"] = user_kind
        values["user_kind"] = user_kind
        values.setdefault("children_json", "[]")
        values.update({"download_dir": str(root), "path": path_str,
                       "name": entry.name, "updated_at": _now(),
                       "file_count": values["file_count"]})
        with connect() as conn:
            if old:
                sets = ", ".join(f"{k}=?" for k in values if k != "path")
                conn.execute(
                    f"UPDATE intake_items SET {sets} WHERE path=?",
                    (*[values[k] for k in values if k != "path"], path_str),
                )
                updated += 1
            else:
                keys = list(values)
                conn.execute(
                    f"INSERT INTO intake_items({', '.join(keys)}) "
                    f"VALUES({', '.join('?' for _ in keys)})",
                    [values[k] for k in keys],
                )
                added += 1

    # 以前 .mp4 被音频扩展名表抢先命中，这里按已归集的目标路径修正旧统计。
    _repair_legacy_mp4_stats()

    # 源路径已不存在的条目直接清掉：不再为 moved/skipped 保留历史记录。
    # 扫描时本就不收的条目（隐藏目录、垃圾文件、孤儿歌词、分类子目录）同样不留历史。
    # 只删 intake_items 记录，磁盘上的媒体文件/下载目录不受影响。
    with connect() as conn:
        for path_str, row in known.items():
            raw = str(row.get("path") or "")
            path = Path(raw) if raw else None
            stale = (
                not raw
                or _is_hidden_entry(raw)
                or is_junk_file_name(path.name)
                or (path.is_file() and path.suffix.lower() == ".lrc")
                or (path.is_dir() and path.name in category_names)
                or not path.exists()
            )
            if stale:
                _delete_intake_item(conn, row["id"])

    with connect() as conn:
        auto_count = conn.execute(
            "SELECT COUNT(*) FROM intake_items WHERE media_kind='music' "
            "AND confidence>=0.9 AND status='pending'").fetchone()[0]
    message = f"已完成初步整理：新增 {added} 项，更新 {updated} 项，{auto_count} 条可自动入库"
    if report:
        report(done=total, total=total, message=message)
    return {"added": added, "updated": updated, "total": total,
            "auto_count": auto_count, "message": message}


# ---------------------------------------------------------------- 扫描后自动入队刮削
def _probe_music_match(row, settings):
    """预判一个音乐单元能否刮到元数据（只搜索、不写库、不迁移）。

    返回 (ok, reason)。与正式刮削用同一个数据源、同一个查询与打分函数，
    保证「预判能刮到」和「实际刮到」结果一致。
    """
    from scrapers import get_scraper
    from services import _match_score

    provider_name = str(settings.get("scraper_provider") or "netease")
    try:
        scraper = get_scraper(provider_name)
    except Exception:
        return False, "刮削源不可用"
    tags = _unit_audio_tags(Path(row["path"]))
    file_artist, file_title = _music_name_parts(row.get("name") or row.get("path") or "")
    title = (tags.get("title") or "") or file_title or row.get("clean_title") or ""
    artist = (tags.get("artist") or "") or file_artist or ""
    if not title:
        return False, "无法从文件名解析曲名"
    query = " ".join(part for part in (artist, title) if part)
    try:
        search = scraper.search(query, "song", limit=10)
    except Exception as exc:  # noqa: BLE001 网络/接口异常视为刮不到，保留待整理
        return False, f"搜索失败：{str(exc)[:60]}"
    candidates = search.get("candidates") or []
    if not candidates:
        return False, "未找到匹配候选"
    best = max(candidates,
               key=lambda c: _match_score(title, artist, c.get("name") or "", c.get("artist") or ""))
    score = _match_score(title, artist, best.get("name") or "", best.get("artist") or "")
    # 与 batch_scrape 的默认 min_score 保持一致，确保「预判能刮到 = 实际能刮到」。
    threshold = 0.6
    if score < threshold:
        return False, f"最佳匹配仅 {score:.0%}，低于阈值"
    return True, ""


def _probe_tv_match(row, settings):
    """预判一个节目单元能否通过影视源找到候选（只搜索、不写库、不迁移）。"""
    from video_providers import active_provider

    provider = active_provider(settings)
    if not provider or getattr(provider, "is_mock", False):
        return False, "没有可用的TMDB刮削源"
    candidates, confidence, _ = _identify_video(row, provider, settings)
    if not candidates:
        return False, "未找到TMDB候选"
    return True, ""


def auto_scrape_intake(report=None, cancelled=None, ids=None):
    """扫描后自动入队刮削：音乐/节目识别到元数据即迁移入库并从待整理移除，
    未能刮削到的条目保留在待整理清单里，等人工处理。

    ids 非空时只处理指定条目（供「自动初步整理」按分类筛选后调用）。
    """
    settings = get_settings()
    with connect() as conn:
        sql = ("SELECT * FROM intake_items WHERE status IN ('pending','identified') "
               "AND kind IN ('music','tv')")
        params: list = []
        if ids:
            sql += f" AND id IN ({','.join('?' * len(ids))})"
            params.extend(int(i) for i in ids)
        sql += " ORDER BY id"
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    if not rows:
        return {"done": 0, "scraped": 0, "kept": 0,
                "message": "没有需要自动刮削的音乐/节目"}

    total = len(rows)
    scraped = kept = 0
    notes = []
    for index, row in enumerate(rows, 1):
        if cancelled and cancelled():
            break
        label = row.get("clean_title") or row.get("title_guess") or row["name"]
        if report:
            report(done=index - 1, total=total,
                   message=f"自动刮削 {index}/{total}：{label[:22]}")
        try:
            if row["kind"] == "music":
                ok, reason = _probe_music_match(row, settings)
            else:
                ok, reason = _probe_tv_match(row, settings)
            if not ok:
                kept += 1
                with connect() as conn:
                    conn.execute(
                        "UPDATE intake_items SET status='failed', error=?, updated_at=? WHERE id=?",
                        (f"未能刮削到元数据，保留待整理：{reason}", _now(), row["id"]),
                    )
                notes.append(f"{row['name']}：{reason}")
                continue
            # 刮得到：走既有迁移流程（音乐迁移后自动入库刮削；节目先刮削再迁移）。
            if row["kind"] == "tv":
                scrape_result = batch_scrape_intake([row["id"]], report, cancelled)
                if not scrape_result.get("scraped"):
                    # 预判通过但实际刮削失败（网络/接口等）：保留待整理，不迁移。
                    kept += 1
                    reason = "; ".join((scrape_result.get("errors") or []))[:140] or "实际刮削未成功"
                    with connect() as conn:
                        conn.execute(
                            "UPDATE intake_items SET status='failed', error=?, updated_at=? WHERE id=?",
                            (f"未能刮削到元数据，保留待整理：{reason}", _now(), row["id"]),
                        )
                    notes.append(f"{row['name']}：{reason}")
                    continue
            result = apply_intake([row["id"]], report, cancelled)
            if result.get("moved"):
                scraped += 1
            else:
                kept += 1
                notes.append(f"{row['name']}：{result.get('message') or '迁移未完成'}")
        except BaseException as exc:  # noqa: BLE001 单条失败不打断整批
            if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
                raise
            kept += 1
            message = str(exc)[:140]
            with connect() as conn:
                conn.execute(
                    "UPDATE intake_items SET status='failed', error=?, updated_at=? WHERE id=?",
                    (f"未能刮削到元数据，保留待整理：{message}", _now(), row["id"]),
                )
            notes.append(f"{row['name']}：{message}")

    message = f"自动刮削完成：已整理 {scraped}，保留待整理 {kept}"
    if notes:
        message += "；" + "；".join(notes[:3])
    if report:
        report(done=total, total=total, message=message)
    return {"done": total, "scraped": scraped, "kept": kept,
            "message": message}


# ---------------------------------------------------------------- 识别

def _identify_video(unit, provider, settings):
    """用 TMDB 搜索候选。返回 (candidates, confidence)。"""
    local = {
        "query": unit.get("clean_title") or unit.get("title_guess") or unit.get("name"),
        "clean_title": unit.get("clean_title") or unit.get("title_guess") or "",
        "year": unit.get("year") or "",
        "media_type": unit.get("kind"),
        "season_count": int(unit.get("season_count") or 0),
        "tmdb_language": settings.get("tmdb_language"),
    }
    import video_scrape
    queries = video_scrape.search_query_variants(local)
    candidates = []
    used = ""
    for query in queries:
        used = query
        candidates = provider.search(query, unit.get("kind"), limit=10)
        if candidates:
            break
    ranked = video_scrape.ranked_candidates(local, candidates)[:6]
    reduced = [{
        # provider 归一化后字段是 external_id（TMDB numeric id），老数据兼容 id。
        "id": str(c.get("external_id") or c.get("id") or ""),
        "title": c.get("title") or "",
        "year": str(c.get("year") or ""),
        "score": c.get("score") or 0,
        "reasons": c.get("reasons") or "",
        "poster": c.get("poster_url") or c.get("poster_path") or "",
        "overview": (c.get("overview") or "")[:160],
    } for c in ranked]
    confidence = float(reduced[0]["score"]) if reduced else 0.0
    return reduced, confidence / 100.0, used


def identify_intake(ids=None, report=None, cancelled=None):
    """为待办条目生成识别候选（视频走 TMDB，音乐读标签）。"""
    from video_providers import active_provider
    settings = get_settings()
    provider = active_provider(settings)
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM intake_items WHERE status IN ('pending','identified') "
            + ("AND id IN (" + ",".join("?" * len(ids)) + ")" if ids else "")
            + " ORDER BY id", tuple(ids or ())).fetchall()]
    if not rows:
        return {"done": 0, "message": "没有需要识别的条目"}

    total = len(rows)
    done = failed = 0
    for index, row in enumerate(rows, 1):
        if cancelled and cancelled():
            break
        if report:
            report(done=index, total=total,
                   message=f"识别 {index}/{total}：{row['name'][:20]}")
        kind = row.get("kind") or "unknown"
        candidates, confidence, query = [], 0.0, ""
        error = ""
        choice = {}
        try:
            if kind in ("movie", "tv"):
                if not provider:
                    raise RuntimeError("没有可用的影视刮削源（请先配置 TMDB Key）")
                candidates, confidence, query = _identify_video(row, provider, settings)
                if candidates:
                    best = candidates[0]
                    choice = {"title": best["title"], "year": best["year"],
                              "external_id": best["id"], "score": best["score"]}
                else:
                    error = "没有搜到候选，请在清单里手动修改标题后重新识别"
            elif kind == "music":
                tags = _unit_audio_tags(Path(row["path"]))
                if tags.get("album") or tags.get("artist"):
                    confidence = 0.9 if (tags.get("album") and tags.get("artist")) else 0.6
                    choice = {"artist": tags.get("artist") or "",
                              "album": tags.get("album") or "",
                              "year": tags.get("year") or ""}
                    candidates = [{
                        "id": "tag", "title": tags.get("album") or tags.get("artist") or "",
                        "year": tags.get("year") or "", "score": round(confidence * 100, 1),
                        "reasons": "本地音频标签", "artist": tags.get("artist") or "",
                    }]
                else:
                    confidence = 0.3
                    error = "音频没有可用标签，需人工命名"
            else:
                error = "类型未确定，需人工选择音乐/电影/节目"
        except Exception as exc:
            failed += 1
            error = str(exc)[:160]
        with connect() as conn:
            conn.execute(
                "UPDATE intake_items SET status=?, confidence=?, candidate_json=?, "
                "choice_json=?, error=?, updated_at=? WHERE id=?",
                ("identified" if (candidates or choice) else row.get("status") or "pending",
                 confidence, json.dumps(candidates, ensure_ascii=False),
                 json.dumps(choice, ensure_ascii=False), error, _now(), row["id"]),
            )
        done += 1

    message = f"识别完成 {done}/{total}" + (f"，失败 {failed}" if failed else "")
    return {"done": done, "failed": failed, "message": message}


# ---------------------------------------------------------------- 迁移

def _unique_child(target_dir, name):
    """合并时给同名子项找一个不冲突的名字。"""
    dest = target_dir / name
    if not dest.exists():
        return dest
    stem, suffix = (dest.stem, dest.suffix) if dest.is_file() else (name, "")
    index = 2
    while True:
        candidate = target_dir / (f"{stem} ({index}){suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def _merge_into(source, target):
    """把 source 的内容并入已存在的 target（同部剧的后续季 / 同名专辑）。"""
    notes = []
    if source.is_dir() and target.is_dir():
        for child in sorted(source.iterdir(), key=lambda p: p.name.lower()):
            dest = _unique_child(target, child.name)
            if dest.name != child.name:
                notes.append(f"{child.name} → {dest.name}")
            shutil.move(str(child), str(dest))
        try:
            source.rmdir()
        except OSError:
            pass
        return target, notes
    raise FileExistsError(f"目标已存在同名文件：{target}")


def _move_renamed(source, dest_dir, folder_name):
    """移动到目标目录并按规范名落位；同名目录存在时合并进去。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    desired = dest_dir / folder_name
    if source.is_dir():
        if not desired.exists():
            shutil.move(str(source), str(desired))
            return desired, []
        if _norm_path(source) == _norm_path(desired):
            return desired, []
        return _merge_into(source, desired)
    # 单文件：新建标准目录并把文件改成规范名
    desired.mkdir(parents=True, exist_ok=True)
    ext = source.suffix.lower()
    dest = _unique_child(desired, f"{folder_name}{ext}")
    shutil.move(str(source), str(dest))
    return desired, []


def _norm_path(path):
    try:
        return os.path.normcase(os.path.realpath(str(path)))
    except OSError:
        return os.path.normcase(str(path))


def _normalize_movie_folder(folder, folder_name):
    """电影目录内的主视频改成「电影名 (年份).mkv」，附属文件跟随改名。"""
    try:
        entries = [p for p in folder.iterdir() if p.is_file()]
    except OSError:
        return []
    videos = [p for p in entries if p.suffix.lower() in VIDEO_EXTENSIONS]
    if len(videos) != 1:
        return []
    video = videos[0]
    if video.stem == folder_name:
        return []
    dest = folder / (folder_name + video.suffix.lower())
    if dest.exists():
        return []
    notes = []
    stem = video.stem
    video.rename(dest)
    notes.append(f"{video.name} → {dest.name}")
    for sibling in entries:
        if sibling == video or not sibling.is_file():
            continue
        if not sibling.name.startswith(stem):
            continue
        tail = sibling.name[len(stem):]
        target = folder / (folder_name + tail)
        if target.exists():
            continue
        try:
            sibling.rename(target)
            notes.append(f"{sibling.name} → {target.name}")
        except OSError:
            continue
    return notes


def _organize_tv_seasons(folder):
    """节目目录根上的散集按季号归入 Season NN（已分季的目录不动）。"""
    from video_scanner import parse_video_name
    try:
        entries = [p for p in folder.iterdir() if p.is_file()]
    except OSError:
        return []
    notes = []
    for video in entries:
        if video.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        info = parse_video_name(video.name)
        episode = int(info.get("episode") or 0)
        if episode <= 0:
            continue
        season = int(info.get("season") or 0)
        if season < 0:
            continue
        from video_naming import season_dir_name
        season_dir = folder / season_dir_name(season)
        season_dir.mkdir(parents=True, exist_ok=True)
        stem = video.stem
        group = [video] + [
            p for p in entries
            if p != video and p.is_file() and p.name.startswith(stem)
        ]
        for file in group:
            dest = season_dir / file.name
            if dest.exists() or _norm_path(dest) == _norm_path(file):
                continue
            try:
                file.rename(dest)
                notes.append(f"{file.name} → {season_dir.name}/{file.name}")
            except OSError:
                continue
    return notes


def _normalize_tv_episode_names(folder, folder_name):
    """把「剧名 1.mkv」这类纯数字分集改成 Emby 可识别的「剧名 - S01E01.mkv」。"""
    from video_scanner import normalize_title, parse_video_name

    title = str(folder_name or "").strip()
    # 目录名常带年份后缀，文件名里不必重复
    title = re.sub(r"\s*\(\d{4}\)\s*$", "", title).strip()
    if len(title) < 2:
        return []
    notes = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in sorted(filenames):
            source = Path(dirpath) / name
            if source.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            if int(parse_video_name(name).get("episode") or 0) > 0:
                continue
            found = _parse_numeric_episode(name)
            if not found:
                continue
            prefix, number = found
            a, b = normalize_title(prefix), normalize_title(title)
            if a != b and a not in b and b not in a:
                continue  # 文件名与剧名无关，不改（例如 sample）
            new_stem = f"{title} - S01E{number:02d}"
            dest = source.with_name(new_stem + source.suffix.lower())
            if dest.exists() or _norm_path(dest) == _norm_path(source):
                continue
            old_stem = source.stem
            source.rename(dest)
            notes.append(f"{name} → {dest.name}")
            for sibling in sorted(Path(dirpath).iterdir()):
                if not sibling.is_file() or sibling == dest or sibling.stem != old_stem:
                    continue
                new_sibling = sibling.with_name(new_stem + sibling.suffix)
                if new_sibling.exists():
                    continue
                sibling.rename(new_sibling)
                notes.append(f"{sibling.name} → {new_sibling.name}")
    return notes


_LEADING_ORDINAL = re.compile(r"^\s*\d{1,2}\s*(?:[.、,，\-–—_]+\s*|\s+)(?=\S)")


def _folder_title_for_video(video, root=""):
    """文件是 00.mp4 这种无意义编号时，用所在文件夹名当片名。

    典型结构：`空之境界 1-10 影版/1 俯瞰风景/00.mp4`。
    文件夹前的顺序号（`1 `、`02.`）去掉，剩下的才是能拿去搜 TMDB 的片名。
    """
    path = Path(video)
    parent = path.parent
    if root:
        try:
            root_path = Path(root)
            if parent == root_path or root_path not in parent.parents:
                return ""
        except (OSError, ValueError):
            return ""
    name = re.sub(r"\s+", " ", parent.name or "").strip()
    if len(name) < 2:
        return ""
    name = _LEADING_ORDINAL.sub("", name).strip()
    return name if len(name) >= 2 else ""


def _movie_title_from_video(video, fallback="", root=""):
    """从单片文件名提炼片名；保留续集序号，「钢铁侠 2.mkv」→「钢铁侠 2」。"""
    name = Path(video).name
    from video_scanner import parse_video_name
    title = str(parse_video_name(name).get("title") or "").strip()
    # 合集里「一部片一个子文件夹」时，文件夹名比文件名可靠：
    # 里面可能叫 00.mp4，也可能是一长串「[BD 1920x1080 AVC FLAC]」压制参数。
    folder = _folder_title_for_video(video, root)
    if folder:
        return folder
    if len(title) >= 2 and not title.isdigit():
        return title
    found = _parse_numeric_episode(name)
    if found and len(found[0]) >= 2:
        return found[0]
    return fallback or Path(video).stem


def _natural_key(text):
    """把 1、2、10 按数字大小排序，避免 10 排在 2 前面。"""
    key = []
    for part in re.split(r"(\d+)", str(text or "").lower()):
        key.append((0, int(part)) if part.isdigit() else (1, part))
    return key


def _movie_unit_videos(item):
    """合集单元里的全部视频文件，按「子目录 + 文件名」自然顺序排（钢铁侠 1/2/3）。"""
    path = Path(item.get("path") or "")
    if not path.is_dir():
        return []
    videos = [Path(p) for p in _unit_files(path)["videos"]]

    def key(video):
        try:
            rel = str(video.relative_to(path))
        except ValueError:
            rel = video.name
        return _natural_key(rel)

    return sorted(videos, key=key)


def split_movie_unit(item_id, report=None):
    """多视频单元被人工指定为「电影」时，拆成每部影片一个独立待办条目。

    典型场景：一个「钢铁侠 1/2/3」文件夹被自动识别为连续编号的节目，
    用户改选「电影」后，应得到 3 个可分别刮削的电影条目，而不是只登记最大
    的那个文件、另外两部消失。原单元标记为已跳过，避免重复出现在清单里。
    """
    with connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise ValueError("整理条目不存在")
    item = dict(row)
    if item.get("kind") != "movie":
        return {"created": [], "reason": "不是电影条目"}
    if item.get("status") in ("moved", "skipped"):
        return {"created": [], "reason": "条目已处理"}
    videos = _movie_unit_videos(item)
    if len(videos) < 2:
        return {"created": [], "reason": "只有一个视频，无需拆分"}

    # 视频分散在不同子文件夹时（空之境界 1-10 影版/1 俯瞰风景/00.mp4），
    # 一个子文件夹就是一部影片；同一文件夹里的多个文件（分卷/多版本）合成
    # 一个条目，交给电影工作台判断「多版本 / 合集」，不要拆成两部片。
    root = Path(item.get("path") or "")
    by_folder: dict[Path, list[Path]] = {}
    for video in videos:
        by_folder.setdefault(video.parent, []).append(video)
    units: list[tuple[Path, list[Path]]] = []
    multi_folder = len(by_folder) > 1
    for folder, files in by_folder.items():
        if multi_folder and len(files) > 1:
            units.append((folder, files))
        else:
            units.extend((video, [video]) for video in files)

    created = []
    for unit_path, unit_videos in units:
        unit = str(unit_path)
        with connect() as conn:
            existing = conn.execute(
                "SELECT id FROM intake_items WHERE path=?", (unit,)).fetchone()
            if existing:
                created.append(existing["id"])
                continue
        first = unit_videos[0]
        title = _movie_title_from_video(
            first, item.get("clean_title") or item.get("title_guess") or "",
            item.get("path") or "")
        # 文件名只是 00/01 时，列表里也带上子目录名，一眼知道这是哪一部
        display_name = unit_path.name
        try:
            display_name = str(unit_path.relative_to(root))
        except (ValueError, OSError):
            display_name = unit_path.name
        try:
            size = sum(v.stat().st_size for v in unit_videos)
            mtime = max(v.stat().st_mtime for v in unit_videos)
        except OSError:
            size, mtime = 0, 0
        from video_scanner import parse_video_name
        info = parse_video_name(first.name)
        fields = {
            "download_dir": item.get("download_dir") or "",
            "path": unit,
            "name": display_name,
            "is_dir": 1 if unit_path.is_dir() else 0,
            "kind": "movie",
            "status": "pending",
            "title_guess": title,
            "clean_title": title,
            "year": str(info.get("year") or item.get("year") or ""),
            "season_count": 0,
            "file_count": len(unit_videos),
            "video_count": len(unit_videos),
            "audio_count": 0,
            "size": size,
            "confidence": 0,
            "parent_id": item_id,
            "manual_title": 0,
            "reason": f"从「{item.get('name') or ''}」拆出的单部电影",
            "mtime": mtime,
            "updated_at": _now(),
        }
        with connect() as conn:
            cur = conn.execute(
                "INSERT INTO intake_items(" + ", ".join(fields) + ") VALUES("
                + ", ".join("?" for _ in fields) + ")", tuple(fields.values()))
            created.append(cur.lastrowid)

    message = f"已拆分为 {len(created)} 个电影条目，请分别识别并刮削"
    with connect() as conn:
        conn.execute(
            "UPDATE intake_items SET status='skipped', reason=?, error='', updated_at=? WHERE id=?",
            (message, _now(), item_id))
    if report:
        report(message=f"「{item.get('name') or ''}」{message}")
    return {"created": created, "parent_id": item_id, "message": message}


def _move_movie_sidecars(source_video, target_dir, folder_name):
    """单片电影的同名字幕/NFO/图片跟着视频一起改名搬进目标目录。"""
    notes = []
    source = Path(source_video)
    parent, stem = source.parent, source.stem
    if not parent.is_dir():
        return notes
    try:
        siblings = list(parent.glob(f"{stem}.*"))
    except OSError:
        return notes
    for file in siblings:
        if not file.is_file() or is_junk_file_name(file.name):
            continue
        if file.suffix.lower() in VIDEO_EXTENSIONS:
            continue
        dest = target_dir / f"{folder_name}{file.suffix.lower()}"
        if dest.exists() or _norm_path(dest) == _norm_path(file):
            continue
        try:
            shutil.move(str(file), str(dest))
            notes.append(f"{file.name} → {dest.name}")
        except OSError:
            continue
    return notes


def _movie_folder_name(row):
    choice = json.loads(row.get("choice_json") or "{}")
    title = (choice.get("title") or row.get("clean_title")
             or row.get("title_guess") or row.get("name") or "").strip()
    year = str(choice.get("year") or row.get("year") or "").strip()
    from video_naming import sanitize_name
    title = sanitize_name(title) or row.get("name") or "未命名"
    return f"{title} ({year})" if year else title


def _music_name_parts(name):
    """从文件名拆出歌手与标题：'Maroon 5 - Maps.flac' -> ('Maroon 5', 'Maps')。"""
    stem = Path(str(name or "")).stem
    for sep in (" - ", " – ", " — ", "_", "-"):
        if sep in stem:
            left, _, right = stem.partition(sep)
            if left.strip() and right.strip():
                return left.strip(), right.strip()
    return "", stem.strip()


def _music_target_parts(row):
    choice = json.loads(row.get("choice_json") or "{}")
    artist = (choice.get("artist") or "").strip()
    album = (choice.get("album") or "").strip()
    if not album:
        tags = _unit_audio_tags(Path(row["path"]))
        artist = artist or tags.get("artist") or ""
        album = album or tags.get("album") or ""
    # 本地标签为空（网盘无损文件常见）：用文件名兜底，避免落到「未知艺术家/未知专辑」。
    if not artist or not album:
        file_artist, file_title = _music_name_parts(row.get("name") or row.get("path") or "")
        artist = artist or file_artist
        album = album or file_title
    from video_naming import sanitize_name
    artist = sanitize_name(artist) or "未知艺术家"
    album = sanitize_name(album) or sanitize_name(row.get("name") or "") or "未知专辑"
    return artist, album


def _music_lyrics_move(source, album_dir):
    """Move same-name .lrc files into the album dir and embed lyrics in audio tags."""
    notes = []
    audio_files = []
    if source.is_dir():
        audio_files = [p for p in album_dir.iterdir()
                       if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS]
    else:
        audio = next((p for p in album_dir.iterdir()
                      if p.is_file() and p.suffix.lower() == source.suffix.lower()), None)
        if audio:
            audio_files = [audio]
            for side in list(source.parent.iterdir()):
                if not side.is_file() or side.suffix.lower() != ".lrc":
                    continue
                if not side.name.startswith(source.stem):
                    continue
                tail = side.name[len(source.stem):]
                dst = audio.with_name(audio.stem + tail)
                if dst.exists():
                    continue
                try:
                    shutil.move(str(side), str(dst))
                    notes.append(f"歌词 {side.name} 已随音频迁移")
                except OSError:
                    pass
    # 写入内嵌歌词并同步已入库曲目的路径/歌词，后续刮削会优先用本地 .lrc。
    try:
        from services import read_local_lyrics
        from metadata import write_metadata
    except ImportError:
        return notes
    for audio in audio_files:
        lyrics = read_local_lyrics(audio)
        if not lyrics:
            continue
        try:
            write_metadata(str(audio), {"lyrics": lyrics})
            notes.append(f"{audio.name} 已写入本地歌词")
        except Exception:
            pass
        old = str(source / audio.relative_to(album_dir)) if source.is_dir() else str(source)
        try:
            with connect() as conn:
                conn.execute("UPDATE tracks SET path=?, lyrics=? WHERE path=?",
                             (str(audio), lyrics, old))
        except Exception:
            pass
    return notes


def _scrape_intake_music(album_dir, category_root, report=None, cancelled=None,
                         source_id=None):
    """音乐迁移完成后：登记音乐源 -> 扫描入库 -> 按曲名自动刮削。刮削失败不影响迁移结果。"""
    try:
        source_id = source_id or _ensure_intake_source(category_root, "music", "音乐")
        from scanner import scan_source
        scan_source(source_id, str(category_root), report, cancelled)
        from services import batch_scrape
        with connect() as conn:
            rows = conn.execute(
                "SELECT id FROM tracks WHERE path LIKE ? ORDER BY id",
                (str(album_dir) + "%",),
            ).fetchall()
        ids = [r["id"] for r in rows]
        if not ids:
            return "未找到入库曲目，跳过自动刮削"
        result = batch_scrape(ids, {"kind": "song"}, report, cancelled)
        return f"已自动刮削 {result.get('done') or 0} 首"
    except Exception as exc:  # noqa: BLE001 刮削失败只提示，不回滚已完成的迁移
        return f"自动刮削未完成：{str(exc)[:90]}"


def apply_intake(ids=None, report=None, cancelled=None):
    """执行迁移：把确认过的条目从待整理目录移到同一块硬盘的媒体类目目录。"""
    config = get_config()
    roots = [Path(d) for d in config["dirs"]]
    with connect() as conn:
        if ids:
            # 显式勾选的条目：即便还没识别（pending）也允许执行，
            # 例如用户手动改好类型和标题后直接迁移。
            sql = ("SELECT * FROM intake_items WHERE id IN ("
                   + ",".join("?" * len(ids)) + ") "
                   "AND status NOT IN ('moved','scraped','incomplete')")
            params = tuple(ids)
        else:
            sql = "SELECT * FROM intake_items WHERE status IN ('identified','confirmed')"
            params = ()
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY id", params).fetchall()]
    if not rows:
        return {"done": 0, "moved": 0, "message": "没有待迁移的条目"}

    total = len(rows)
    moved = failed = 0
    errors = []
    for index, row in enumerate(rows, 1):
        if cancelled and cancelled():
            break
        if report:
            report(done=index, total=total, message=f"迁移 {index}/{total}：{row['name'][:20]}")
        source = Path(row["path"])
        source_is_file = source.is_file()
        # 目标已属于锁定条目时禁止整目录移动，避免破坏已整理好的资源。
        if row.get("media_id"):
            with connect() as conn:
                locked = conn.execute(
                    "SELECT locked FROM media_titles WHERE id=?", (row["media_id"],)
                ).fetchone()
            if locked and locked["locked"]:
                errors.append(f"{row['name']}：目标条目已锁定，拒绝移动")
                failed += 1
                continue
        try:
            if not source.exists():
                raise FileNotFoundError("源文件/目录已不存在")
            if not _is_within(source, roots):
                raise ValueError("源路径不在已配置的下载目录内，拒绝操作")
            kind = row.get("kind") or "unknown"
            relink = None
            if kind in ("movie", "tv"):
                # 目标固定在同一块硬盘的媒体类目目录，绝不跨盘
                dest_dir, source_id = media_roots.target_library_root(
                    source, _library_kind(row))
                folder_name = _movie_folder_name(row)
                target, notes = _move_renamed(source, dest_dir, folder_name)
                if kind == "movie" and target.is_dir():
                    notes += _normalize_movie_folder(target, folder_name)
                    # 单文件/拆分出的单片电影：同名字幕、NFO、海报一并跟着改名搬走。
                    if source_is_file or row.get("parent_id"):
                        notes += _move_movie_sidecars(source, target, folder_name)
                elif kind == "tv" and target.is_dir():
                    # 纯数字编号先改成 S01E NN，再按季归入 Season 01
                    notes += _normalize_tv_episode_names(target, folder_name)
                    notes += _organize_tv_seasons(target)
                # 单条刮削时媒体登记在原路径上；这里迁移完必须重挂到媒体库类目源，
                # 否则详情页还指向旧文件，媒体库里也看不到。
                relink = (source_id, dest_dir)
            elif kind == "music":
                category_root, source_id = media_roots.target_library_root(source, "music")
                artist, album = _music_target_parts(row)
                dest_dir = category_root / artist
                target, notes = _move_renamed(source, dest_dir, album)
                # 同名 .lrc 必须跟着音频进专辑目录，并写入歌词标签。
                notes += _music_lyrics_move(source, target)
                # 迁移完成后立即登记音乐源、扫描入库并自动刮削，不必再去音乐库手动触发。
                notes.append(_scrape_intake_music(
                    target, category_root, report, cancelled, source_id=source_id))
            else:
                raise ValueError("类型未确定，请先在清单中选择音乐/电影/节目")
            if relink and row.get("media_id"):
                try:
                    _register_intake_media(
                        row, str(target), relink[0], relink[1],
                        media_id=row["media_id"], replace=True,
                    )
                except Exception as exc:  # 迁移已完成，重挂失败只记录不回滚
                    errors.append(f"{row['name']}：媒体路径重挂失败：{str(exc)[:90]}")
            with connect() as conn:
                conn.execute(
                    "UPDATE intake_items SET status='moved', target_name=?, error='', "
                    "updated_at=? WHERE id=?",
                    (str(target), _now(), row["id"]),
                )
            moved += 1
        except BaseException as exc:  # noqa: BLE001 单个失败不打断整批
            if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
                raise
            failed += 1
            message = str(exc)[:160]
            errors.append(f"{row['name']}：{message}")
            with connect() as conn:
                conn.execute(
                    "UPDATE intake_items SET status='failed', error=?, updated_at=? WHERE id=?",
                    (message, _now(), row["id"]),
                )
    message = f"迁移完成：成功 {moved}，失败 {failed}"
    if report:
        report(done=total, total=total, message=message)
    return {"done": total, "moved": moved, "failed": failed,
            "errors": errors, "message": message}


# ---------------------------------------------------------------- 刮削衔接

def _ensure_intake_source(root, media_type, category_name, role="library", category=""):
    """按需把下载目录的分类子目录登记为数据源，供刮削界面写入 NFO/海报。

    迁移前的临时登记用 role='download'：文件还在待整理里，媒体库扫描不能碰它，
    `/api/sources` 默认查询也不会把它列成媒体库目录。
    """
    with connect() as conn:
        row = conn.execute(
            "SELECT id, media_type FROM sources WHERE path=?", (str(root),)
        ).fetchone()
    if row:
        if row["media_type"] != media_type:
            raise ValueError(
                f"「{root.name}」已登记为其它类型的数据源，无法作为{media_type}目录使用"
            )
        return row["id"]
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO sources(path,name,media_type,min_size_mb,exclude_patterns,"
            "created_at,is_cloud,cloud_auto,role,category) VALUES(?,?,?,0,'',?,0,0,?,?)",
            (str(root), f"下载整理 · {category_name}", media_type, _now(), role, category),
        )
        return cur.lastrowid


def _file_values(path, parsed):
    """登记媒体文件所需的技术字段；不做 ffprobe，避免进入刮削时长时间等待。"""
    from video_scanner import _technical
    try:
        stat = path.stat()
        tech = _technical(parsed, {}, path, stat)
        return {
            "mtime": stat.st_mtime, "size": stat.st_size,
            "format": path.suffix.lower().lstrip("."),
            "resolution": tech.get("resolution") or "",
            "codec": tech.get("codec") or "", "hdr": tech.get("hdr") or "",
            "audio_codec": tech.get("audio_codec") or "",
            "audio_channels": tech.get("audio_channels") or "",
            "frame_rate": tech.get("frame_rate") or "",
            "bitrate": tech.get("bitrate") or 0,
            "bit_depth": tech.get("bit_depth") or 0,
            "duration": tech.get("duration") or 0,
            "edition": tech.get("edition") or "",
            "source_tag": tech.get("source_tag") or "",
            "group_tag": tech.get("group_tag") or "",
        }
    except OSError:
        return {"mtime": 0, "size": 0, "format": path.suffix.lower().lstrip(".")}


def _adopt_source(conn, media_id, source_id, media_key):
    """迁移后把媒体条目改挂到媒体库类目源（不再留在下载区那份源上）。

    目标源里已有同键条目时保持原归属，避免撞 UNIQUE(source_id, media_key)。
    """
    row = conn.execute(
        "SELECT source_id FROM media_titles WHERE id=?", (media_id,)).fetchone()
    if not row or row["source_id"] == source_id:
        return
    dup = conn.execute(
        "SELECT id FROM media_titles WHERE source_id=? AND media_key=? AND id<>?",
        (source_id, media_key, media_id),
    ).fetchone()
    if dup:
        return
    conn.execute(
        "UPDATE media_titles SET source_id=? WHERE id=?", (source_id, media_id))


def _register_intake_media(item, target, source_id, source_root, media_id=None, replace=False):
    """把单个条目的文件登记进媒体库，返回 media_titles.id。

    media_id/replace 用于迁移后重挂：沿用同一个影视条目，删掉旧路径的文件行并按新路径重建。
    """
    from video_scanner import normalize_title, parse_tv_path, parse_video_name

    kind = item.get("kind")
    choice = json.loads(item.get("choice_json") or "{}") or {}
    title = str(choice.get("title") or item.get("clean_title")
                or item.get("title_guess") or item.get("name") or "").strip()
    year = str(choice.get("year") or item.get("year") or "").strip()
    if not title:
        raise ValueError("没有可用的媒体标题，无法进入刮削")

    target_path = Path(target)
    show_dir = target_path if target_path.is_dir() else target_path.parent
    if not show_dir.is_dir():
        raise FileNotFoundError(f"媒体目录不存在：{show_dir}")
    if target_path.is_dir():
        videos = [
            p for p in show_dir.rglob("*")
            if p.is_file() and not is_junk_file_name(p.name)
            and p.suffix.lower() in VIDEO_EXTENSIONS
            and not p.name.lower().endswith(INCOMPLETE_SUFFIXES)
        ]
    else:
        # 单条刮削阶段文件还在下载目录顶层：只登记这一个文件，不把整目录卷进来。
        videos = [target_path] if (target_path.is_file()
                                   and target_path.suffix.lower() in VIDEO_EXTENSIONS) else []
    if not videos:
        raise RuntimeError(f"「{show_dir.name}」中没有可用的视频文件，无法进入刮削")

    root = Path(source_root)
    def rel_to_source(path):
        try:
            return str(path.relative_to(root))
        except ValueError:
            return str(path)

    if kind == "movie":
        video = max(videos, key=lambda p: (p.stat().st_size if p.exists() else 0))
        parsed = parse_video_name(video.name)
        media_key = "movie:" + rel_to_source(video)
        with connect() as conn:
            found = (conn.execute("SELECT id FROM media_titles WHERE id=?", (media_id,)).fetchone()
                     if media_id else None)
            if not found:
                found = conn.execute(
                    "SELECT id FROM media_titles WHERE source_id=? AND media_key=?",
                    (source_id, media_key),
                ).fetchone()
            if found:
                media_id = found["id"]
                if replace:
                    _adopt_source(conn, media_id, source_id, media_key)
                conn.execute(
                    "UPDATE media_titles SET title=?,year=?,media_key=?,updated_at=? WHERE id=?",
                    (title, year, media_key, _now(), media_id),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO media_titles(source_id,media_key,media_type,title,year,"
                    "file_count,updated_at) VALUES(?,?,?,?,?,1,?)",
                    (source_id, media_key, "movie", title, year, _now()),
                )
                media_id = cur.lastrowid
            if replace:
                conn.execute("DELETE FROM movie_files WHERE title_id=?", (media_id,))
            values = _file_values(video, parsed)
            old = conn.execute(
                "SELECT id FROM movie_files WHERE source_id=? AND path=?",
                (source_id, str(video)),
            ).fetchone()
            if old:
                conn.execute(
                    "UPDATE movie_files SET title_id=?,rel_path=?,mtime=?,size=?,format=?,"
                    "resolution=?,codec=?,hdr=?,audio_codec=?,audio_channels=?,frame_rate=?,"
                    "bitrate=?,bit_depth=?,duration=?,edition=?,source_tag=?,group_tag=?,"
                    "updated_at=? WHERE id=?",
                    (media_id, rel_to_source(video), values["mtime"], values["size"],
                     values.get("format", ""), values.get("resolution", ""), values.get("codec", ""),
                     values.get("hdr", ""), values.get("audio_codec", ""),
                     values.get("audio_channels", ""), values.get("frame_rate", ""),
                     values.get("bitrate", 0), values.get("bit_depth", 0),
                     values.get("duration", 0), values.get("edition", ""),
                     values.get("source_tag", ""), values.get("group_tag", ""),
                     _now(), old["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO movie_files(title_id,source_id,path,rel_path,mtime,size,format,"
                    "resolution,codec,hdr,audio_codec,audio_channels,frame_rate,bitrate,bit_depth,"
                    "duration,edition,source_tag,group_tag,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (media_id, source_id, str(video), rel_to_source(video),
                     values["mtime"], values["size"], values.get("format", ""),
                     values.get("resolution", ""), values.get("codec", ""), values.get("hdr", ""),
                     values.get("audio_codec", ""), values.get("audio_channels", ""),
                     values.get("frame_rate", ""), values.get("bitrate", 0),
                     values.get("bit_depth", 0), values.get("duration", 0),
                     values.get("edition", ""), values.get("source_tag", ""),
                     values.get("group_tag", ""), _now()),
                )
        return media_id

    # 节目：按剧集根目录的相对路径解析季/集，逐集登记
    found_episodes = []
    for video in videos:
        info = parse_tv_path(str(video.relative_to(show_dir)))
        season = int(info.get("season") or 0)
        episode = int(info.get("episode") or 0)
        if episode > 0:
            found_episodes.append((video, season, episode, info))
    if not found_episodes and len(videos) == 1:
        found_episodes.append((videos[0], 1, 1, parse_video_name(videos[0].name)))
    if not found_episodes:
        raise RuntimeError("没能从文件名识别出任何集号，请先在待办清单里确认剧集名称")
    # 整批都是 season 0 且集号从 1 连续 → 这是没有显式季号的正片整季，不是特别篇。
    # 例：噬魂师 51 集只有「01/02…」集号，被默认判成 S0，刮削时又撞上 TMDB
    # season 0（特别篇）恰好也是 51 集，于是整季被写进 Specials，节目详情里
    # 看不到正片季、看起来像「文件没了」。少量 SP 夹杂在正片里时 season 非全 0，
    # 不会被这里误伤。
    if found_episodes and all(s == 0 for _, s, _, _ in found_episodes):
        eps = sorted({e for _, _, e, _ in found_episodes if e > 0})
        if len(eps) >= 2 and eps[0] == 1 and eps[-1] == len(eps):
            found_episodes = [(v, 1, e, i) for v, s, e, i in found_episodes]

    media_key = "tv:" + normalize_title(title).lower() + "|" + year
    with connect() as conn:
        found = (conn.execute("SELECT id FROM media_titles WHERE id=?", (media_id,)).fetchone()
                 if media_id else None)
        if not found:
            found = conn.execute(
                "SELECT id FROM media_titles WHERE source_id=? AND media_key=?",
                (source_id, media_key),
            ).fetchone()
        if found:
            media_id = found["id"]
            if replace:
                _adopt_source(conn, media_id, source_id, media_key)
            conn.execute(
                "UPDATE media_titles SET title=?,year=?,updated_at=? WHERE id=?",
                (title, year, _now(), media_id),
            )
        else:
            cur = conn.execute(
                "INSERT INTO media_titles(source_id,media_key,media_type,title,year,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (source_id, media_key, "tv", title, year, _now()),
            )
            media_id = cur.lastrowid
        kept_meta = {}
        if replace:
            # 重挂路径时别丢掉已经刮削写入的分集标题/剧照标记。
            for old in conn.execute(
                "SELECT season_number,episode_number,title,original_title,air_date,runtime,"
                "overview,imdb_id,tmdb_id,still_path,scraped FROM tv_episodes WHERE title_id=?",
                (media_id,),
            ).fetchall():
                kept_meta[(old["season_number"], old["episode_number"])] = dict(old)
            conn.execute("DELETE FROM tv_episodes WHERE title_id=?", (media_id,))
        season_ids = {}
        seen_episodes = set()
        for video, season, episode, info in found_episodes:
            if (season, episode) in seen_episodes:
                continue
            seen_episodes.add((season, episode))
            if season not in season_ids:
                row = conn.execute(
                    "SELECT id FROM tv_seasons WHERE title_id=? AND season_number=?",
                    (media_id, season),
                ).fetchone()
                if row:
                    season_ids[season] = row["id"]
                else:
                    cur = conn.execute(
                        "INSERT INTO tv_seasons(title_id,season_number,updated_at) VALUES(?,?,?)",
                        (media_id, season, _now()),
                    )
                    season_ids[season] = cur.lastrowid
            values = _file_values(video, parse_video_name(video.name))
            episode_title = str(info.get("episode_title") or "")
            old = conn.execute(
                "SELECT id FROM tv_episodes WHERE source_id=? AND path=?",
                (source_id, str(video)),
            ).fetchone()
            if old:
                conn.execute(
                    "UPDATE tv_episodes SET title_id=?,season_id=?,season_number=?,episode_number=?,"
                    "title=?,rel_path=?,mtime=?,size=?,format=?,resolution=?,codec=?,hdr=?,"
                    "audio_codec=?,audio_channels=?,frame_rate=?,bitrate=?,bit_depth=?,duration=?,"
                    "updated_at=? WHERE id=?",
                    (media_id, season_ids[season], season, episode, episode_title,
                     rel_to_source(video), values["mtime"], values["size"],
                     values.get("format", ""), values.get("resolution", ""),
                     values.get("codec", ""), values.get("hdr", ""),
                     values.get("audio_codec", ""), values.get("audio_channels", ""),
                     values.get("frame_rate", ""), values.get("bitrate", 0),
                     values.get("bit_depth", 0), values.get("duration", 0),
                     _now(), old["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO tv_episodes(title_id,season_id,source_id,season_number,"
                    "episode_number,title,path,rel_path,mtime,size,format,resolution,codec,hdr,"
                    "audio_codec,audio_channels,frame_rate,bitrate,bit_depth,duration,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (media_id, season_ids[season], source_id, season, episode, episode_title,
                     str(video), rel_to_source(video), values["mtime"], values["size"],
                     values.get("format", ""), values.get("resolution", ""),
                     values.get("codec", ""), values.get("hdr", ""),
                     values.get("audio_codec", ""), values.get("audio_channels", ""),
                     values.get("frame_rate", ""), values.get("bitrate", 0),
                     values.get("bit_depth", 0), values.get("duration", 0), _now()),
                )
        if kept_meta:
            for (season, episode), meta in kept_meta.items():
                conn.execute(
                    "UPDATE tv_episodes SET title=?,original_title=?,air_date=?,runtime=?,"
                    "overview=?,imdb_id=?,tmdb_id=?,still_path=?,scraped=? "
                    "WHERE title_id=? AND season_number=? AND episode_number=?",
                    (meta.get("title") or "", meta.get("original_title") or "",
                     meta.get("air_date") or "", meta.get("runtime") or 0,
                     meta.get("overview") or "", meta.get("imdb_id") or "",
                     meta.get("tmdb_id") or "", meta.get("still_path") or "",
                     meta.get("scraped") or 0, media_id, season, episode),
                )
        # 回填每季集数：INSERT tv_episodes 不会自动维护 tv_seasons.episode_count，
        # 少了这步新迁移进来的季在媒体库里会显示「0 集」（即使分集已经入库）。
        conn.execute(
            "UPDATE tv_seasons SET episode_count=(SELECT COUNT(*) FROM tv_episodes te "
            "WHERE te.season_id=tv_seasons.id) WHERE title_id=?",
            (media_id,),
        )
        conn.execute(
            "UPDATE media_titles SET file_count=?,season_count=?,episode_count=? WHERE id=?",
            (len(seen_episodes), len(season_ids), len(seen_episodes), media_id),
        )
    return media_id


def prepare_scrape_entry(item_id, report=None):
    """确认候选 → 必要时归集 → 登记媒体文件，返回可打开刮削界面的 media_id。"""
    with connect() as conn:
        row = conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise ValueError("整理条目不存在")
    item = dict(row)
    kind = item.get("kind")
    if kind not in ("movie", "tv"):
        raise ValueError("只有电影和节目能从候选进入影视刮削界面；音乐请在音乐页刮削")
    # 老数据/直接调接口的情况：电影合集里还有多部影片时先拆行，避免只刮最大的一部。
    if kind == "movie" and not item.get("parent_id"):
        split = split_movie_unit(item_id)
        if split.get("created"):
            raise ValueError(split["message"])

    candidates = json.loads(item.get("candidate_json") or "[]") or []
    choice = json.loads(item.get("choice_json") or "{}") or {}
    # 清单里直接点「去刮削」时尚未识别：按当前（可能是人工改过的）名字即时搜索。
    if not candidates and not choice.get("external_id"):
        from video_providers import active_provider
        provider = active_provider(get_settings())
        if not provider:
            raise RuntimeError("没有可用的影视刮削源（请先配置 TMDB Key）")
        name = item.get("clean_title") or item.get("title_guess") or item["name"]
        if report:
            report(message=f"按「{name}」搜索候选…")
        candidates, confidence, _ = _identify_video(item, provider, get_settings())
        if candidates:
            best = candidates[0]
            choice = {"title": best["title"], "year": best["year"],
                      "external_id": best["id"], "score": best["score"]}
        else:
            # 自动识别不出来也允许打开刮削窗口人工搜索；不能因为没候选就把条目卡死。
            if report:
                report(message=f"按「{name}」没有自动命中候选，可在刮削窗口里手动比对")
            choice = {"title": name, "year": str(item.get("year") or ""), "external_id": ""}
            confidence = 0
        with connect() as conn:
            conn.execute(
                "UPDATE intake_items SET candidate_json=?, choice_json=?, confidence=?, "
                "status='identified', error='', updated_at=? WHERE id=?",
                (json.dumps(candidates, ensure_ascii=False),
                 json.dumps(choice, ensure_ascii=False), confidence, _now(), item_id),
            )
        item["candidate_json"] = json.dumps(candidates, ensure_ascii=False)
        item["choice_json"] = json.dumps(choice, ensure_ascii=False)
    # 用户没手动选时直接采用相似度最高的候选，并把结果回写到清单（所见即所用）。
    if not choice.get("external_id") and candidates:
        best = candidates[0]
        choice = {
            "title": best.get("title") or "",
            "year": best.get("year") or "",
            "external_id": best.get("id") or "",
            "score": best.get("score") or 0,
        }
        if report:
            report(message=f"采用推荐候选：{choice['title'] or '未命名'}")
    with connect() as conn:
        conn.execute(
            "UPDATE intake_items SET choice_json=?,status='confirmed',error='',updated_at=? WHERE id=?",
            (json.dumps(choice, ensure_ascii=False), _now(), item_id),
        )
    item["choice_json"] = json.dumps(choice, ensure_ascii=False)

    # 单条刮削阶段绝不移动/改名源文件；文件归集只发生在后面的批量整理。
    target = str(item.get("target_name") or "")
    if target and Path(target).exists():
        media_path = Path(target)  # 兼容历史上已经归集过的老条目
    else:
        media_path = Path(item["path"])
    if not media_path.exists():
        raise FileNotFoundError("整理条目的源文件已不存在，无法进入刮削")

    config = get_config()
    category_name = config["categories"]["movie" if kind == "movie" else "tv"]
    category_dir = Path(item["download_dir"]) / category_name
    # 文件此刻还在待整理里：登记成下载源，迁移后再挂到媒体库类目源上
    source_id = _ensure_intake_source(
        category_dir, kind, category_name, role="download", category=kind)
    if report:
        report(message="登记媒体文件，准备打开刮削界面（暂不迁移）…")
    media_id = _register_intake_media(item, str(media_path), source_id, category_dir)
    with connect() as conn:
        conn.execute(
            "UPDATE intake_items SET status='confirmed',media_id=?,error='',updated_at=? WHERE id=?",
            (media_id, _now(), item_id),
        )
    label = choice.get("title") or item.get("title_guess") or item["name"]
    return {
        "item_id": item_id, "media_id": media_id, "media_type": kind,
        "title": label, "folder": str(media_path),
        "message": f"已登记「{label}」，可人工比对与刮削；文件将在批量整理时迁移",
    }


def batch_scrape_intake(ids=None, report=None, cancelled=None):
    """按当前识别名称批量：搜索候选 → 确认 → 归集 → 刮削 → 按需自动命名。"""
    from video_providers import active_provider
    import video_scrape
    import video_write

    settings = get_settings()
    provider = active_provider(settings)
    with connect() as conn:
        if ids:
            sql = ("SELECT * FROM intake_items WHERE id IN ("
                   + ",".join("?" * len(ids)) + ") AND kind IN ('movie','tv') "
                   "AND status NOT IN ('moved','skipped','scraped','incomplete')")
            params = tuple(ids)
        else:
            sql = ("SELECT * FROM intake_items WHERE kind IN ('movie','tv') "
                   "AND status IN ('pending','identified','confirmed','failed')")
            params = ()
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY id", params).fetchall()]
    # 多视频电影合集在批量前展开成单片条目：无论勾选还是全量，都能逐部刮削。
    children, remain = [], []
    for row in rows:
        if row["kind"] == "movie" and not row.get("parent_id"):
            split = split_movie_unit(row["id"])
            got = split.get("created") or []
            if got:
                children.extend(got)
                continue
        remain.append(row)
    if children:
        with connect() as conn:
            remain.extend(dict(r) for r in conn.execute(
                "SELECT * FROM intake_items WHERE id IN ("
                + ",".join("?" * len(children)) + ")", tuple(children)).fetchall())
    rows = remain
    if not rows:
        return {"done": 0, "scraped": 0, "failed": 0, "message": "没有需要批量识别的影视条目"}

    total = len(rows)
    scraped = failed = 0
    errors = []
    for index, row in enumerate(rows, 1):
        if cancelled and cancelled():
            break
        item_id = row["id"]
        label = row.get("clean_title") or row.get("title_guess") or row["name"]
        try:
            if report:
                report(done=index - 1, total=total,
                       message=f"批量识别 {index}/{total}：{label[:22]}")
            with connect() as conn:
                latest = dict(conn.execute(
                    "SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone())
            candidates = json.loads(latest.get("candidate_json") or "[]") or []
            choice = json.loads(latest.get("choice_json") or "{}") or {}
            # 名字被人工改过（或还没识别）时，一律按当前名字重新搜索。
            if not candidates or not choice.get("external_id") or latest.get("manual_title"):
                if not provider:
                    raise RuntimeError("没有可用的影视刮削源（请先配置 TMDB Key）")
                candidates, confidence, _ = _identify_video(latest, provider, settings)
                if not candidates:
                    raise RuntimeError(f"「{label}」没有搜到候选，请修改识别名称后重试")
                best = candidates[0]
                choice = {"title": best["title"], "year": best["year"],
                          "external_id": best["id"], "score": best["score"]}
                with connect() as conn:
                    conn.execute(
                        "UPDATE intake_items SET candidate_json=?,choice_json=?,confidence=?,"
                        "status='identified',error='',updated_at=? WHERE id=?",
                        (json.dumps(candidates, ensure_ascii=False),
                         json.dumps(choice, ensure_ascii=False), confidence, _now(), item_id),
                    )
            prepared = prepare_scrape_entry(item_id, report=report)
            media_id = prepared["media_id"]
            if report:
                report(done=index, total=total,
                       message=f"刮削 {index}/{total}：{choice.get('title') or label}")
            diff = video_scrape.media_detail_diff(
                media_id, diff_provider(settings, provider), str(choice["external_id"]))
            def progress(**kwargs):
                if report and not (cancelled and cancelled()):
                    report(**kwargs)
            video_write.apply_scrape(media_id, diff["incoming"], diff["detail"], {
                "provider": diff.get("provider") or "tmdb",
                "external_id": str(choice["external_id"]),
                "selected_fields": None, "images": {},
                "force_fields": diff.get("locked_fields") or [],
                "query": label, "score": float(choice.get("score") or 0),
                "download_images": True, "generate_nfo": True,
                "progress": progress,
            })
            # 批量刮削只写元数据：改名/迁移统一留给「执行迁移」，避免刮削中途移动目录。
            with connect() as conn:
                conn.execute(
                    "UPDATE intake_items SET status='confirmed',media_id=?,error='',"
                    "manual_title=0,updated_at=? WHERE id=?",
                    (media_id, _now(), item_id),
                )
            scraped += 1
        except BaseException as exc:  # noqa: BLE001 单条失败不打断整批
            if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
                raise
            failed += 1
            errors.append(f"{row['name']}：{str(exc)[:140]}")
            with connect() as conn:
                conn.execute(
                    "UPDATE intake_items SET status='failed',error=?,updated_at=? WHERE id=?",
                    (str(exc)[:160], _now(), item_id),
                )

    message = (f"批量识别刮削完成：成功 {scraped}，失败 {failed}"
               + ("；" + "；".join(errors[:3]) if errors else ""))
    if report:
        report(done=total, total=total, message=message)
    return {"done": total, "scraped": scraped, "failed": failed,
            "errors": errors, "message": message}


def diff_provider(settings, provider):
    """详情接口需要的 provider 名称（优先用全局设置，其次用实例属性）。"""
    name = str(settings.get("video_provider_order") or "tmdb").split(",")[0].strip()
    return name or getattr(provider, "name", "tmdb") or "tmdb"


# ---------------------------------------------------------------- 清单

def _dup_key(text: str) -> str:
    """同一部片的目录名归一：去掉序号/年份/标点，用来找「已迁移的重复目录」。"""
    head = re.split(r"[\[【(（]", str(text or ""))[0]
    return re.sub(r"[\d\W]", "", head).lower()


def _retire_ghost_children():
    """合集拆出的子条目：源文件已被另一份重复目录迁移走时，不再当作待办。

    典型情况是「钢铁侠 1-3」与「钢铁侠 1 3」两份目录：后者被跳过，
    它的子条目却还留在清单里，看起来像没迁移。源文件确实不存在且能找到
    同名的已迁移目录时，把这些子条目标成 moved 收尾。
    """
    with connect() as conn:
        rows = conn.execute(
            "SELECT c.id, c.path, c.name, p.status AS parent_status, p.name AS parent_name "
            "FROM intake_items c JOIN intake_items p ON p.id=c.parent_id "
            "WHERE c.status NOT IN ('moved','skipped') AND c.is_dir=0").fetchall()
        if not rows:
            return
        moved = [dict(r) for r in conn.execute(
            "SELECT id,name,media_id FROM intake_items WHERE status='moved'").fetchall()]
        keys = {}
        for row in moved:
            keys.setdefault(_dup_key(row.get("name")), []).append(row)
        now = _now()
        for row in rows:
            if Path(row["path"] or "").exists():
                continue
            key = _dup_key(row["parent_name"])
            twin = [m for m in keys.get(key, []) if m["id"] != row["id"]]
            if not twin:
                continue
            conn.execute(
                "UPDATE intake_items SET status='moved', media_id=?, target_name=?, "
                "reason=?, error='', updated_at=? WHERE id=?",
                (twin[0].get("media_id") or 0, twin[0].get("name") or "",
                 "源文件已随重复目录一起迁移", now, row["id"]))


def list_items():
    _retire_ghost_children()
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM intake_items ORDER BY "
            "CASE status WHEN 'incomplete' THEN 2 WHEN 'moved' THEN 3 WHEN 'skipped' THEN 4 "
            "WHEN 'scraped' THEN 5 ELSE 1 END, confidence DESC, id").fetchall()]
    items = []
    for row in rows:
        try:
            row["candidates"] = json.loads(row.pop("candidate_json", "") or "[]")
        except ValueError:
            row["candidates"] = []
        try:
            row["choice"] = json.loads(row.pop("choice_json", "") or "{}")
        except ValueError:
            row["choice"] = {}
        try:
            row["children"] = json.loads(row.pop("children_json", "") or "[]")
        except ValueError:
            row["children"] = []
        row.pop("mtime", None)
        items.append(row)
    # 关联的影视库条目：用于清单里展示「已刮削 / 待刮削」状态。
    with connect() as conn:
        media_ids = [i.get("media_id") or 0 for i in items if i.get("media_id")]
        media_rows = {}
        if media_ids:
            media_rows = {
                r["id"]: dict(r) for r in conn.execute(
                    "SELECT id,title,scraped FROM media_titles WHERE id IN ("
                    + ",".join("?" * len(media_ids)) + ")", tuple(media_ids)
                ).fetchall()
            }
    for item in items:
        linked = media_rows.get(item.get("media_id") or 0) or {}
        item["media_id"] = item.get("media_id") or 0
        item["media_title"] = linked.get("title") or ""
        item["media_scraped"] = bool(linked.get("scraped"))
    config = get_config()
    return {
        "items": items,
        "config": config,
        "counts": {
            "total": len(items),
            "scraped": sum(1 for i in items if i["media_scraped"] or i["status"] == "scraped"),
            "pending": sum(1 for i in items if i["status"] == "pending"),
            "identified": sum(1 for i in items if i["status"] == "identified"),
            "confirmed": sum(1 for i in items if i["status"] == "confirmed"),
            "incomplete": sum(1 for i in items if i["status"] == "incomplete"),
            "moved": sum(1 for i in items if i["status"] == "moved"),
            "failed": sum(1 for i in items if i["status"] == "failed"),
        },
    }


def update_item(item_id, payload):
    fields, values = [], []
    for key in ("kind", "status", "title_guess", "clean_title", "year"):
        if key in payload and payload[key] is not None:
            fields.append(f"{key}=?")
            values.append(str(payload[key]))
    # 用户改过识别名称：标记人工值，避免下次扫描覆盖；同时让旧候选失效。
    if any(k in payload for k in ("title_guess", "clean_title", "year")):
        fields.append("manual_title=?")
        values.append(1)
    if payload.get("reset_identification"):
        fields += ["candidate_json=?", "choice_json=?", "confidence=?", "error=?"]
        values += ["[]", "{}", 0, ""]
        if "status" not in payload:
            fields.append("status=?")
            values.append("pending")
    if "choice" in payload and isinstance(payload["choice"], dict):
        fields.append("choice_json=?")
        values.append(json.dumps(payload["choice"], ensure_ascii=False))
    # 人工比对结果回填：刮削窗口里重新搜索/改选的候选直接写回条目，
    # 返回清单时显示的就是用户最终确认的那个结果。
    if "candidates" in payload and isinstance(payload["candidates"], list):
        reduced = []
        for cand in payload["candidates"][:20]:
            if not isinstance(cand, dict):
                continue
            cid = str(cand.get("id") or cand.get("external_id") or "")
            if not cid:
                continue
            reduced.append({
                "id": cid,
                "title": str(cand.get("title") or ""),
                "year": str(cand.get("year") or ""),
                "score": cand.get("score") or 0,
                "reasons": cand.get("reasons") or "",
                "poster": cand.get("poster") or cand.get("poster_url") or "",
                "overview": str(cand.get("overview") or "")[:160],
            })
        fields.append("candidate_json=?")
        values.append(json.dumps(reduced, ensure_ascii=False))
    if "confidence" in payload and payload["confidence"] is not None:
        fields.append("confidence=?")
        values.append(float(payload["confidence"]))
    if payload.get("media_id"):
        fields.append("media_id=?")
        values.append(int(payload["media_id"]))
    if not fields:
        return {"ok": True}
    fields.append("updated_at=?")
    values.append(_now())
    values.append(item_id)
    with connect() as conn:
        conn.execute(f"UPDATE intake_items SET {', '.join(fields)} WHERE id=?", values)
    # 人工指定为「电影」的多视频合集：立即拆成每部影片一个条目，
    # 这样清单的「电影」栏里能看到全部影片，而不是只刮走最大的那个。
    split = None
    if str(payload.get("kind") or "") == "movie":
        split = split_movie_unit(item_id)
    return {"ok": True, "split": split}


def skip_items(ids):
    with connect() as conn:
        for item_id in ids or ():
            conn.execute(
                "UPDATE intake_items SET status='skipped', updated_at=? "
                "WHERE id=? AND status NOT IN ('moved')", (_now(), int(item_id)))
    return {"ok": True, "skipped": len(ids or ())}


def delete_item(item_id):
    with connect() as conn:
        conn.execute("DELETE FROM intake_items WHERE id=?", (item_id,))
    return {"ok": True}


# ---------------------------------------------------------------- 自动分类（任务 4）
_KIND_VALUES = ("movie", "movie_series", "tv", "mixed", "music")


def set_item_kind(item_id, kind):
    """人工标记条目类型：写 user_kind 与 media_kind，此后自动分类不再覆盖。"""
    if kind not in _KIND_VALUES:
        raise ValueError(f"kind 必须是 {sorted(_KIND_VALUES)} 之一")
    with connect() as conn:
        row = conn.execute("SELECT id FROM intake_items WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise ValueError("条目不存在")
        conn.execute(
            "UPDATE intake_items SET user_kind=?, media_kind=?, updated_at=? WHERE id=?",
            (kind, kind, _now(), item_id),
        )
    return {"ok": True, "item_id": item_id, "media_kind": kind}


def reclassify(ids=None, only_auto=True):
    """重算 media_kind。only_auto=True 时只重算 user_kind='' 的条目，返回变化清单。"""
    with connect() as conn:
        sql = "SELECT * FROM intake_items WHERE status NOT IN ('moved','skipped','incomplete')"
        params: list = []
        if ids:
            sql += f" AND id IN ({','.join('?' * len(ids))})"
            params.extend(int(i) for i in ids)
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY id", params).fetchall()]

    changed = []
    for row in rows:
        if only_auto and (row.get("user_kind") or "").strip():
            continue  # 人工标记过，跳过
        path = Path(row["path"])
        if not path.exists():
            continue
        result = classify_unit(path)
        new_kind = result["media_kind"]
        if new_kind == (row.get("media_kind") or ""):
            continue
        with connect() as conn:
            conn.execute(
                "UPDATE intake_items SET media_kind=?, kind=?, confidence=?, reason=?, "
                "season_count=?, children_json=?, updated_at=? WHERE id=?",
                (new_kind, result["kind"], result["confidence"], result["reason"],
                 result["season_count"],
                 json.dumps(result.get("children") or [], ensure_ascii=False),
                 _now(), row["id"]),
            )
        changed.append({"id": row["id"], "name": row.get("name") or "",
                        "from": row.get("media_kind") or "", "to": new_kind})
    return {"changed": changed, "count": len(changed)}


def auto_organize(ids=None, dry_run=False, report=None, cancelled=None):
    """自动初步整理：音乐（confidence≥0.9）全自动匹配→刮削→移动；视频只生成方案。

    - music：走 auto_scrape_intake，完成后从待整理移除。
    - movie / movie_series：默认不移动（settings.auto_ingest_video=1 才开启全自动），
      先标记 stage='planned' 生成识别方案。
    - tv：复用 ingest_v2 流程，先标记 stage='planned' 待确认。
    - mixed：标记待拆分，交给人工。
    """
    settings = get_settings()
    with connect() as conn:
        sql = "SELECT * FROM intake_items WHERE status IN ('pending','identified')"
        params: list = []
        if ids:
            sql += f" AND id IN ({','.join('?' * len(ids))})"
            params.extend(int(i) for i in ids)
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY id", params).fetchall()]

    def kind_of(row):
        return row.get("media_kind") or row.get("kind") or "unknown"

    music = [r for r in rows if kind_of(r) == "music" and float(r.get("confidence") or 0) >= 0.9]
    video = [r for r in rows if kind_of(r) in ("movie", "movie_series", "tv", "mixed")]

    result = {
        "dry_run": dry_run, "music": len(music), "video": len(video),
        "music_organized": 0, "video_planned": 0, "notes": [],
    }

    if dry_run:
        result["message"] = (f"预览：{len(music)} 条音乐可自动入库，{len(video)} 条视频待确认")
        if report:
            report(done=len(rows), total=len(rows), message=result["message"])
        return result

    if music:
        mres = auto_scrape_intake(report, cancelled, ids=[r["id"] for r in music])
        result["music_organized"] = mres.get("scraped") or 0
        result["notes"].append(mres.get("message") or "")

    auto_video = str(settings.get("auto_ingest_video") or "0") == "1"
    for r in video:
        k = kind_of(r)
        with connect() as conn:
            conn.execute(
                "UPDATE intake_items SET stage='planned', updated_at=? WHERE id=?",
                (_now(), r["id"]),
            )
        if k == "tv":
            result["video_planned"] += 1
            result["notes"].append(f"{r['name']}：节目，已生成整理方案待确认")
        elif k in ("movie", "movie_series"):
            result["video_planned"] += 1
            label = "系列电影" if k == "movie_series" else "电影"
            result["notes"].append(f"{r['name']}：{label}，已生成识别方案待确认")
        else:
            result["notes"].append(f"{r['name']}：混合内容，需拆分处理")

    result["message"] = (
        f"自动整理完成：音乐入库 {result['music_organized']}，视频方案 {result['video_planned']}"
        + ("" if auto_video else "（视频未自动移动）"))
    if report:
        report(done=len(rows), total=len(rows), message=result["message"])
    return result
