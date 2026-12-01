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

from config import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS
from db import connect, get_settings, set_setting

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

def _unit_files(path):
    """遍历一个顶层条目，收集扩展名统计与未完成标记。"""
    stats = {"audio": 0, "video": 0, "other": 0, "size": 0,
             "incomplete": False, "season_dirs": set(), "videos": [],
             "audios": []}
    if path.is_file():
        targets = [path]
    else:
        targets = []
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            current = Path(dirpath)
            for name in dirnames:
                if re.match(r"^(?:season|s)[\s._-]*0*\d{1,2}$", name, re.I) or \
                        name.lower() in ("specials", "special", "extras"):
                    stats["season_dirs"].add(name)
            for name in filenames:
                targets.append(current / name)
    for file in targets:
        lower = file.name.lower()
        if lower.endswith(INCOMPLETE_SUFFIXES):
            stats["incomplete"] = True
            continue
        if file.name.startswith("."):
            continue
        suffix = file.suffix.lower()
        try:
            stats["size"] += file.stat().st_size
        except OSError:
            pass
        if suffix in AUDIO_EXTENSIONS:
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


def classify_unit(path):
    """判定顶层条目属于 音乐 / 电影 / 节目。

    返回 dict：kind、confidence、title_guess、year、season_count、reason。
    kind 为 unknown 时交给人工在待办清单里指定。
    """
    from video_scanner import parse_video_name

    stats = _unit_files(path)
    name = path.name
    name_info = parse_video_name(name if path.is_file() else name)
    title_guess = str(name_info.get("title") or name).strip() or name
    year = str(name_info.get("year") or "")

    # 扩展名层级：音频=音乐，视频=待细分
    if stats["video"] == 0 and stats["audio"] > 0:
        return {
            "kind": "music", "confidence": 0.95, "title_guess": title_guess,
            "year": year, "season_count": 0,
            "reason": f"目录内只有音频文件（{stats['audio']} 个）",
        }
    if stats["video"] == 0 and stats["audio"] == 0:
        return {
            "kind": "unknown", "confidence": 0.0, "title_guess": title_guess,
            "year": year, "season_count": 0,
            "reason": "没有可识别的音视频文件",
        }
    if stats["video"] > 0 and stats["audio"] > 0:
        return {
            "kind": "unknown", "confidence": 0.2, "title_guess": title_guess,
            "year": year, "season_count": 0,
            "reason": "目录内音视频混装，需要人工指定类型",
        }

    signals = _video_signals(stats["videos"])
    seasons = set(signals["seasons"]) - {0}
    season_count = len(seasons) or (1 if signals["seasons"] else 0)

    if stats["season_dirs"]:
        return {
            "kind": "tv", "confidence": 0.95, "title_guess": title_guess,
            "year": year, "season_count": len(stats["season_dirs"]) or season_count,
            "reason": f"存在季目录（{', '.join(sorted(stats['season_dirs'])[:3])}）",
        }
    if signals["episodes"] >= 2:
        return {
            "kind": "tv", "confidence": 0.9, "title_guess": title_guess,
            "year": year, "season_count": max(1, season_count),
            "reason": f"{signals['episodes']} 个文件带连续集号",
        }
    numeric = signals.get("numeric")
    if numeric and len(numeric["numbers"]) >= 2:
        # 从「一周的朋友 1…8」里提炼公共标题，刮削时直接用它搜索。
        return {
            "kind": "tv", "confidence": 0.9,
            "title_guess": numeric["prefix"], "clean_title": numeric["prefix"],
            "year": year, "season_count": 1,
            "reason": (f"文件名「{numeric['prefix']}」有 {len(numeric['numbers'])} 个连续编号"
                       f"（1-{numeric['numbers'][-1]}）"),
        }
    if stats["video"] == 1:
        # 单视频 + 无集号 → 电影；但文件名明确带季号时按节目处理
        if int(name_info.get("season") or 0) > 0:
            return {
                "kind": "tv", "confidence": 0.75, "title_guess": title_guess,
                "year": year, "season_count": 1,
                "reason": "文件名带季集标记",
            }
        return {
            "kind": "movie", "confidence": 0.9, "title_guess": title_guess,
            "year": year, "season_count": 0,
            "reason": "单个视频且无集号，视为电影",
        }
    return {
        "kind": "unknown", "confidence": 0.35, "title_guess": title_guess,
        "year": year, "season_count": 0,
        "reason": f"{stats['video']} 个视频但无集号结构，可能是影片合集，需人工确认",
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


def scan_intake(report=None, cancelled=None):
    """扫描全部下载目录，重建待办清单。"""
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
            if entry.name.startswith("."):
                continue
            if entry.is_dir() and entry.name in category_names:
                continue  # 分类子目录本身不参与扫描
            if entry.is_file() and entry.suffix.lower() in (".tmp", ".qkdownloading"):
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
        stats = _unit_files(entry)
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            mtime = 0
        old = known.pop(path_str, None)
        # 已处理（已迁移/跳过）且内容未变的条目不再打扰
        if old and abs(float(old.get("mtime") or 0) - mtime) < 0.001 and \
                old.get("status") in ("moved", "skipped"):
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

    # 目录里已不存在的条目直接清掉（已迁移条目保留记录用于追溯）
    with connect() as conn:
        for path_str, row in known.items():
            if row.get("status") in ("moved", "skipped"):
                continue
            conn.execute("DELETE FROM intake_items WHERE id=?", (row["id"],))

    message = f"扫描完成：新增 {added} 项，更新 {updated} 项，共 {total} 项"
    if report:
        report(done=total, total=total, message=message)
    return {"added": added, "updated": updated, "total": total, "message": message}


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


def _movie_folder_name(row):
    choice = json.loads(row.get("choice_json") or "{}")
    title = (choice.get("title") or row.get("clean_title")
             or row.get("title_guess") or row.get("name") or "").strip()
    year = str(choice.get("year") or row.get("year") or "").strip()
    from video_naming import sanitize_name
    title = sanitize_name(title) or row.get("name") or "未命名"
    return f"{title} ({year})" if year else title


def _music_target_parts(row):
    choice = json.loads(row.get("choice_json") or "{}")
    artist = (choice.get("artist") or "").strip()
    album = (choice.get("album") or "").strip()
    if not album:
        tags = _unit_audio_tags(Path(row["path"]))
        artist = artist or tags.get("artist") or ""
        album = album or tags.get("album") or ""
    from video_naming import sanitize_name
    artist = sanitize_name(artist) or "未知艺术家"
    album = sanitize_name(album) or sanitize_name(row.get("name") or "") or "未知专辑"
    return artist, album


def apply_intake(ids=None, report=None, cancelled=None):
    """执行迁移：把确认过的条目移动到本下载目录的分类子目录。"""
    config = get_config()
    categories = config["categories"]
    roots = [Path(d) for d in config["dirs"]]
    with connect() as conn:
        if ids:
            # 显式勾选的条目：即便还没识别（pending）也允许执行，
            # 例如用户手动改好类型和标题后直接迁移。
            sql = ("SELECT * FROM intake_items WHERE id IN ("
                   + ",".join("?" * len(ids)) + ") "
                   "AND status NOT IN ('moved','incomplete')")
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
        try:
            if not source.exists():
                raise FileNotFoundError("源文件/目录已不存在")
            if not _is_within(source, roots):
                raise ValueError("源路径不在已配置的下载目录内，拒绝操作")
            kind = row.get("kind") or "unknown"
            if kind in ("movie", "tv"):
                category = categories["movie" if kind == "movie" else "tv"]
                folder_name = _movie_folder_name(row)
                dest_dir = Path(row["download_dir"]) / category
                target, notes = _move_renamed(source, dest_dir, folder_name)
                if kind == "movie" and target.is_dir():
                    notes += _normalize_movie_folder(target, folder_name)
                elif kind == "tv" and target.is_dir():
                    # 纯数字编号先改成 S01E NN，再按季归入 Season 01
                    notes += _normalize_tv_episode_names(target, folder_name)
                    notes += _organize_tv_seasons(target)
            elif kind == "music":
                artist, album = _music_target_parts(row)
                dest_dir = Path(row["download_dir"]) / categories["music"] / artist
                target, notes = _move_renamed(source, dest_dir, album)
            else:
                raise ValueError("类型未确定，请先在清单中选择音乐/电影/节目")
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

def _ensure_intake_source(root, media_type, category_name):
    """按需把下载目录的分类子目录登记为数据源，供刮削界面写入 NFO/海报。"""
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
            "created_at,is_cloud,cloud_auto) VALUES(?,?,?,0,'',?,0,0)",
            (str(root), f"下载整理 · {category_name}", media_type, _now()),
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


def _register_intake_media(item, target, source_id, source_root):
    """把单个已归集条目的文件登记进媒体库，返回 media_titles.id。"""
    from video_scanner import normalize_title, parse_tv_path, parse_video_name

    kind = item.get("kind")
    choice = json.loads(item.get("choice_json") or "{}") or {}
    title = str(choice.get("title") or item.get("clean_title")
                or item.get("title_guess") or item.get("name") or "").strip()
    year = str(choice.get("year") or item.get("year") or "").strip()
    if not title:
        raise ValueError("没有可用的媒体标题，无法进入刮削")

    show_dir = Path(target)
    if show_dir.is_file():
        show_dir = show_dir.parent
    if not show_dir.is_dir():
        raise FileNotFoundError(f"归集目录不存在：{show_dir}")
    videos = [
        p for p in show_dir.rglob("*")
        if p.is_file() and not p.name.startswith(".")
        and p.suffix.lower() in VIDEO_EXTENSIONS
        and not p.name.lower().endswith(INCOMPLETE_SUFFIXES)
    ]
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
            found = conn.execute(
                "SELECT id FROM media_titles WHERE source_id=? AND media_key=?",
                (source_id, media_key),
            ).fetchone()
            if found:
                media_id = found["id"]
                conn.execute(
                    "UPDATE media_titles SET title=?,year=?,updated_at=? WHERE id=?",
                    (title, year, _now(), media_id),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO media_titles(source_id,media_key,media_type,title,year,"
                    "file_count,updated_at) VALUES(?,?,?,?,?,1,?)",
                    (source_id, media_key, "movie", title, year, _now()),
                )
                media_id = cur.lastrowid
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

    media_key = "tv:" + normalize_title(title).lower() + "|" + year
    with connect() as conn:
        found = conn.execute(
            "SELECT id FROM media_titles WHERE source_id=? AND media_key=?",
            (source_id, media_key),
        ).fetchone()
        if found:
            media_id = found["id"]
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
        if not candidates:
            raise ValueError(f"按「{name}」没有搜到候选，请先修改识别名称后再试")
        best = candidates[0]
        choice = {"title": best["title"], "year": best["year"],
                  "external_id": best["id"], "score": best["score"]}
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
    if not choice.get("external_id"):
        raise ValueError("还没有可用的候选媒体，请先点「批量识别」或在清单里选择候选")
    with connect() as conn:
        conn.execute(
            "UPDATE intake_items SET choice_json=?,status='confirmed',error='',updated_at=? WHERE id=?",
            (json.dumps(choice, ensure_ascii=False), _now(), item_id),
        )
    item["choice_json"] = json.dumps(choice, ensure_ascii=False)

    target = str(item.get("target_name") or "")
    if not target or not Path(target).exists():
        if report:
            report(message="先把媒体归集到分类目录…")
        result = apply_intake([item_id], report=report)
        if result.get("failed"):
            raise RuntimeError("归集失败：" + "；".join(result.get("errors") or []))
        with connect() as conn:
            item = dict(conn.execute("SELECT * FROM intake_items WHERE id=?", (item_id,)).fetchone())
        target = str(item.get("target_name") or "")

    config = get_config()
    category_name = config["categories"]["movie" if kind == "movie" else "tv"]
    category_dir = Path(item["download_dir"]) / category_name
    if not category_dir.is_dir():
        raise FileNotFoundError(f"分类目录不存在：{category_dir}")
    source_id = _ensure_intake_source(category_dir, kind, category_name)
    if report:
        report(message="登记媒体文件，准备打开刮削界面…")
    media_id = _register_intake_media(item, target, source_id, category_dir)
    with connect() as conn:
        conn.execute(
            "UPDATE intake_items SET status='confirmed',media_id=?,error='',updated_at=? WHERE id=?",
            (media_id, _now(), item_id),
        )
    label = choice.get("title") or item.get("title_guess") or item["name"]
    return {
        "item_id": item_id, "media_id": media_id, "media_type": kind,
        "title": label, "folder": target,
        "message": f"已确认「{label}」并归集，可继续刮削与命名",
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
                   "AND status NOT IN ('moved','skipped','incomplete')")
            params = tuple(ids)
        else:
            sql = ("SELECT * FROM intake_items WHERE kind IN ('movie','tv') "
                   "AND status IN ('pending','identified','confirmed','failed')")
            params = ()
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY id", params).fetchall()]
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
            if str(settings.get("auto_organize") or "0").lower() in ("1", "true", "yes", "on"):
                import video_naming
                video_naming.auto_organize(media_id)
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

def list_items():
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM intake_items ORDER BY "
            "CASE status WHEN 'incomplete' THEN 2 WHEN 'moved' THEN 3 WHEN 'skipped' THEN 4 "
            "ELSE 1 END, confidence DESC, id").fetchall()]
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
            "scraped": sum(1 for i in items if i["media_scraped"]),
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
    if not fields:
        return {"ok": True}
    fields.append("updated_at=?")
    values.append(_now())
    values.append(item_id)
    with connect() as conn:
        conn.execute(f"UPDATE intake_items SET {', '.join(fields)} WHERE id=?", values)
    return {"ok": True}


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
