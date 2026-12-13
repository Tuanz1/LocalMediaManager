"""Business services: editing, scraping application, organizing and rollback."""
import base64
import hashlib
import json
import re
import shutil
from pathlib import Path

try:
    from zhconv import convert as zh_convert
except ImportError:
    zh_convert = None

from config import BACKUP_DIR
from db import connect, get_settings, log_operation, now, row_to_dict
from metadata import TEXT_FIELDS, field_snapshot, read_metadata, write_metadata
from scanner import _save_cover
from scrapers import get_scraper
from send2trash import send2trash


def get_track(track_id):
    with connect() as conn:
        return row_to_dict(conn.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone())


def is_complete_track(track, fields=None):
    """A track has complete scraped metadata when its core fields are all filled.

    Covers the case where an upstream detail endpoint degraded and only wrote a
    partial record - such tracks stay unmarked so a later run can retry them.
    """
    required = fields or ("title", "artist", "album", "year")
    return all(str((track or {}).get(key) or "").strip() for key in required)


def set_scraped(track_ids, value=1):
    """Set (or clear) the scraped marker for a list of track ids."""
    if not track_ids:
        return 0
    with connect() as conn:
        conn.executemany(
            "UPDATE tracks SET scraped=? WHERE id=?",
            [(1 if value else 0, int(tid)) for tid in track_ids],
        )
        return len(track_ids)


def get_tracks(where="", params=(), limit=200, offset=0, order="album, disc, track, title"):
    sql = (f"SELECT *, CASE WHEN lyrics IS NULL OR TRIM(lyrics)='' THEN 0 ELSE 1 END AS has_lyrics, "
           f"LENGTH(COALESCE(lyrics,'')) AS lyric_len FROM tracks {where} ORDER BY {order} LIMIT ? OFFSET ?")
    with connect() as conn:
        return [row_to_dict(r) for r in conn.execute(sql, (*params, limit, offset)).fetchall()]


def count_tracks(where="", params=()):
    with connect() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM tracks {where}", params).fetchone()[0]


def _backup(path, task_id):
    if get_settings().get("backup_enabled", "1") != "1":
        return None
    source = Path(path)
    digest = hashlib.md5(str(source).encode("utf-8")).hexdigest()[:10]
    target_dir = BACKUP_DIR / f"task-{task_id or 'manual'}"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{digest}_{source.name}"
    try:
        shutil.copy2(source, target)
        return str(target)
    except Exception:
        return None


def _update_db(track_id, meta):
    with connect() as conn:
        fields = list(TEXT_FIELDS) + ["duration", "bitrate", "sample_rate", "channels"]
        conn.execute(
            "UPDATE tracks SET " + ", ".join(f"{f}=?" for f in fields) + ", updated_at=? WHERE id=?",
            [meta.get(f, "") if f in TEXT_FIELDS else meta.get(f) for f in fields] + [now(), track_id],
        )


def _apply_rules(base, rules, track):
    values = dict(base)
    for rule in rules or []:
        kind = rule.get("type")
        field = rule.get("field")
        if field not in TEXT_FIELDS:
            continue
        value = str(values.get(field) or "")
        if kind == "replace":
            find = str(rule.get("find") or "")
            if find:
                if rule.get("regex"):
                    try:
                        value = re.sub(find, str(rule.get("replace") or ""), value)
                    except re.error:
                        pass
                else:
                    value = value.replace(find, str(rule.get("replace") or ""))
        elif kind == "case":
            if rule.get("mode") == "upper":
                value = value.upper()
            elif rule.get("mode") == "lower":
                value = value.lower()
        elif kind == "trim":
            value = value.strip()
        elif kind == "convert":
            if zh_convert and rule.get("mode") in ("zh-cn", "zh-tw"):
                value = zh_convert(value, rule["mode"])
        elif kind == "filename":
            pattern = rule.get("pattern") or ""
            if pattern:
                try:
                    match = re.match(pattern, Path(track.get("path", "")).stem)
                    if match:
                        for key, val in match.groupdict().items():
                            if key in TEXT_FIELDS and val:
                                values[key] = val
                except re.error:
                    pass
        values[field] = value
    return values


def apply_edits(track_ids, updates, options=None, task_id=None, report=None, cancelled=None):
    """Write tag fields to audio files with backup, diff log and index refresh."""
    options = options or {}
    settings = get_settings()
    base_updates = {k: str(v) for k, v in updates.items() if k in TEXT_FIELDS}
    cover_bytes = None
    cover_mime = None
    if options.get("cover_bytes"):
        try:
            cover_bytes = base64.b64decode(options["cover_bytes"])
            cover_mime = "image/png" if cover_bytes[:4] == b"\x89PNG" else "image/jpeg"
        except Exception:
            cover_bytes = None
    if not cover_bytes and options.get("cover_url") and settings.get("cover_download", "1") == "1":
        provider = options.get("provider") or settings.get("scraper_provider", "netease")
        try:
            cover_bytes = get_scraper(provider).fetch_bytes(options["cover_url"])
        except Exception:
            cover_bytes = None

    errors = []
    done = 0
    total = len(track_ids)
    for track_id in track_ids:
        if cancelled and cancelled():
            break
        track = get_track(track_id)
        if not track:
            errors.append(f"曲目 {track_id} 不存在")
            continue
        path = Path(track["path"])
        if not path.exists():
            errors.append(f"文件不存在：{path}")
            continue
        try:
            before_meta = read_metadata(str(path))
            before = field_snapshot(before_meta)
            rules = options.get("rules") or []
            resolved = _apply_rules(before, rules, track) if rules else {**before, **base_updates}
            allowed = {k: str(v) for k, v in resolved.items() if k in TEXT_FIELDS}
            # Scraping re-fetches metadata from the provider and doesn't touch
            # audio streams, so a full-file backup would just duplicate GBs of
            # FLAC data for a few tag changes. Manual edits keep their backup.
            backup = None if options.get("skip_backup") else _backup(path, task_id)
            after_meta = write_metadata(
                str(path), allowed,
                cover_bytes=cover_bytes,
                remove_cover=bool(options.get("remove_cover")),
            )
            after = field_snapshot(after_meta)
            _update_db(track_id, after_meta)
            cover_path = _save_cover(str(path), after_meta) if after_meta.get("cover") else None
            with connect() as conn:
                conn.execute(
                    "UPDATE tracks SET has_cover=?, cover_path=? WHERE id=?",
                    (1 if cover_path else 0, cover_path, track_id),
                )
            log_operation("edit", str(path), before, after, backup, task_id)
            done += 1
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
        if report:
            report(done=done, message=f"写入 {done}/{total}")

    return {"done": done, "errors": errors, "message": f"已更新 {done} 个文件"}


LRC_TIMESTAMP = re.compile(r"\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]")
LRC_META_LINE = re.compile(r"^\[?[A-Za-z]{2,10}:", re.I)


def read_local_lyrics(audio_path):
    """Read a same-name .lrc file beside the audio and return plain lyrics.

    Metadata lines ([ar:], [ti:], ...) and timing stamps are stripped so the
    result can be written to the lyrics tag and shown in Emby.
    """
    lrc = Path(audio_path).with_suffix(".lrc")
    if not lrc.is_file():
        return ""
    try:
        text = lrc.read_text(encoding="utf-8-sig", errors="ignore")
    except OSError:
        return ""
    lines = []
    for raw in text.splitlines():
        line = LRC_TIMESTAMP.sub("", raw).strip()
        if not line or LRC_META_LINE.match(line):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _want_lyrics(options):
    """Resolve lyric fetching: explicit per-call option wins, else global setting."""
    if "fetch_lyrics" in options:
        return str(options["fetch_lyrics"]) not in ("0", "False", "false", False)
    return str(get_settings().get("lyrics_download", "1")) == "1"


def apply_scrape(track_id, candidate, detail, matched, options=None):
    """Apply one scraper candidate (or one of its tracks) to a local file."""
    options = options or {}
    updates = {
        "title": matched.get("title", ""),
        "artist": matched.get("artist", ""),
        "album": matched.get("album", ""),
        "album_artist": matched.get("album_artist", ""),
        "year": matched.get("year", ""),
        "track": matched.get("track", ""),
        "disc": matched.get("disc", ""),
    }
    updates = {k: v for k, v in updates.items() if v}
    # Optional field whitelist and "fill blanks only" mode keep existing correct
    # metadata intact during unattended batch runs.
    allowed = options.get("fields")
    if allowed:
        updates = {k: v for k, v in updates.items() if k in set(allowed)}
    if options.get("only_empty"):
        try:
            current = get_track(track_id) or {}
            current_tags = current.get("current_tags") or {}
            updates = {
                k: v for k, v in updates.items()
                if not str(current_tags.get(k) or "").strip()
            }
        except Exception:
            pass
    if _want_lyrics(options):
        # 本地同名 .lrc 优先：整理时已随音频搬到位，比在线歌词更贴近用户手里的版本。
        local = ""
        try:
            track_path = (get_track(track_id) or {}).get("path")
            if track_path:
                local = read_local_lyrics(track_path)
        except Exception:
            pass
        if local:
            updates["lyrics"] = local
        elif matched.get("song_id"):
            try:
                lyrics = get_scraper(candidate.get("provider", "netease")).fetch_lyrics(matched["song_id"])
                if lyrics:
                    updates["lyrics"] = lyrics
            except Exception:
                pass
    result = apply_edits(
        [track_id], updates,
        options={
            "cover_url": detail.get("cover_url") or candidate.get("cover_url"),
            "provider": candidate.get("provider"),
            "skip_backup": True,
        },
        task_id=options.get("task_id"),
    )
    # Mark as scraped only when the write succeeded AND the resulting record has
    # complete core metadata. Degraded results (e.g. album-only fallback) stay
    # unmarked so a later run can still retry them.
    if result.get("done", 0):
        try:
            current = get_track(track_id)
            if current and is_complete_track(current):
                set_scraped([track_id], 1)
                result["scraped_marked"] = True
        except Exception:
            pass
    if str(options.get("artist_artwork", "0")) in ("1", "True", "true", True):
        art = save_artist_artwork(
            [track_id],
            {"provider": candidate.get("provider"), "overwrite": options.get("artwork_overwrite", "0")},
        )
        result["artist_artwork"] = art
    return result


def execute_organize(plans, task_id=None, report=None, cancelled=None):
    errors = []
    done = 0
    total = len([p for p in plans if p["action"] in ("move", "overwrite")])
    with connect() as conn:
        roots = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM sources").fetchall()}
    for index, plan in enumerate(plans, 1):
        if cancelled and cancelled():
            break
        if plan["action"] not in ("move", "overwrite"):
            continue
        source = Path(plan["source"])
        target = Path(plan["target"])
        if not source.exists():
            errors.append(f"源文件不存在：{source}")
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            backup = None
            if plan["action"] == "overwrite" and target.exists():
                backup = _backup(target, task_id)
                target.unlink()
            shutil.move(str(source), str(target))
            track = get_track(plan["track_id"])
            rel = str(target)
            if track:
                root = roots.get(track.get("source_id"))
                if root and target.is_relative_to(root):
                    rel = str(target.relative_to(root))
            with connect() as conn:
                conn.execute(
                    "UPDATE tracks SET path=?, rel_path=?, mtime=?, updated_at=? WHERE id=?",
                    (str(target), rel, target.stat().st_mtime, now(), plan["track_id"]),
                )
            log_operation(
                "move", str(target), {"path": str(source)}, {"path": str(target)},
                backup, task_id,
            )
            done += 1
        except Exception as exc:
            errors.append(f"{source.name}: {exc}")
        if report:
            report(done=done, message=f"整理 {done}/{total}")
    return {"done": done, "errors": errors, "message": f"已整理 {done} 个文件"}


def apply_scrape_batch(track_ids, candidate, detail, options=None, report=None, cancelled=None):
    """Match each selected local track to the best scraped track and apply it."""
    from difflib import SequenceMatcher

    options = options or {}
    tracks = detail.get("tracks") or []
    errors = []
    done = 0
    total = len(track_ids)
    for track_id in track_ids:
        if cancelled and cancelled():
            break
        local = get_track(track_id)
        if not local:
            errors.append(f"曲目 {track_id} 不在索引中")
            continue
        if not tracks:
            errors.append(f"{local.get('title', '')}: 刮削结果没有曲目信息")
            continue
        title = (local.get("title") or "").lower()
        best = max(
            tracks,
            key=lambda t: SequenceMatcher(None, title, (t.get("title") or "").lower()).ratio(),
        )
        result = apply_scrape(track_id, candidate, detail, best, options)
        done += result.get("done", 0)
        errors.extend(result.get("errors", []))
        if report:
            report(done=done, message=f"刮削写入 {done}/{total}")
    return {"done": done, "errors": errors, "message": f"已刮削写入 {done} 首"}


def cleanup_empty_dirs(dirs, report=None, cancelled=None):
    """Move empty directories to the OS trash (recoverable) and log each one."""
    errors = []
    done = 0
    # 先删最深的目录，父目录才会在随后变空并被删除
    dirs = sorted(set(dirs), key=lambda p: Path(p).parts.__len__(), reverse=True)
    total = len(dirs)
    for index, dirpath in enumerate(dirs, 1):
        if cancelled and cancelled():
            break
        path = Path(dirpath)
        if not path.is_dir() or any(path.iterdir()):
            # Skip paths that are no longer empty (guard against races/changed state)
            continue
        try:
            send2trash(str(path))
            log_operation("delete", str(path), {}, {}, None, None)
            done += 1
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
        if report:
            report(done=index, message=f"清理空文件夹 {index}/{total}")
    return {"done": done, "errors": errors, "message": f"已清理 {done} 个空文件夹（已移入废纸篓）"}


def _artist_names(value):
    """Split a possibly multi-artist tag into individual names (Emby uses '; ')."""
    if not value:
        return []
    parts = re.split(r"[;；,，、/]| & ", str(value))
    return [p.strip() for p in parts if p.strip()]


def _artist_folder_for(track, source_root):
    """Return the existing artist folder for a track, or None.

    Prefers the first path segment of rel_path when it matches the artist name
    (standard Artist/Album/Song layout); otherwise looks for a directory named
    after the artist directly under existing parents. Never creates folders here.
    """
    root = Path(source_root)
    rel = Path(track.get("rel_path") or "")
    names = _artist_names(track.get("album_artist") or track.get("artist"))
    if not names:
        return None
    def norm(v):
        return re.sub(r"\s+", "", str(v)).lower()
    target = norm(names[0])
    # 1) standard layout: <root>/<artist>/<album>/song -> first segment
    if len(rel.parts) >= 2:
        first = root / rel.parts[0]
        if first.is_dir() and norm(first.name) == target:
            return first
    # 2) walk parents of the actual file looking for a matching directory
    path = root / rel
    for parent in list(path.parents)[:4]:
        if parent == root:
            break
        if parent.is_dir() and norm(parent.name) == target:
            return parent
    return None


def save_artist_artwork(track_ids, options=None, report=None, cancelled=None):
    """Fetch each track's artist photo and save it into the artist folder as folder.jpg.

    options:
      provider     preferred scraper id; falls back to others (netease preferred)
      overwrite    '1' to replace an existing folder.jpg (default skip)
      names        'all' to save every listed artist, 'primary' (default) for first only
    Returns {"done", "skipped", "failed", "results", "errors", "message"}.
    """
    options = options or {}
    settings = get_settings()
    preferred = options.get("provider") or settings.get("scraper_provider", "netease")
    overwrite = str(options.get("overwrite", "0")) in ("1", "True", "true", True)
    all_names = options.get("names", "primary") == "all"

    from scrapers import list_providers
    order = [preferred] + [p for p in ("netease", "qq", "migu") if p != preferred and p in list_providers()]

    results, errors = [], []
    done = skipped = failed = 0
    total = len(track_ids)
    # cache by (artist name) so a 100-song library fetches each face once
    fetched = {}
    written_dirs = set()

    for index, track_id in enumerate(track_ids, 1):
        if cancelled and cancelled():
            break
        track = get_track(track_id)
        if not track:
            failed += 1
            results.append({"id": track_id, "status": "failed", "reason": "曲目不在索引中"})
            continue
        with connect() as conn:
            src = conn.execute("SELECT path FROM sources WHERE id=?", (track["source_id"],)).fetchone()
        if not src:
            failed += 1
            results.append({"id": track_id, "status": "failed", "reason": "数据源不存在"})
            continue

        folder = _artist_folder_for(track, src["path"])
        if not folder:
            skipped += 1
            reason = f"{track.get('title', '')}: 未找到对应艺人文件夹（需先整理为 艺人/专辑/歌曲 结构）"
            results.append({"id": track_id, "status": "skipped", "reason": reason})
            continue

        names = _artist_names(track.get("album_artist") or track.get("artist"))
        if not all_names:
            names = names[:1]
        saved_for_track = 0
        for name in names:
            target_dir = folder if not all_names else _artist_folder_for({**track, "artist": name, "album_artist": name}, src["path"]) or folder
            key = (name, str(target_dir))
            if key in written_dirs and not overwrite:
                continue
            if name not in fetched:
                image = None
                used = ""
                for pid in order:
                    try:
                        image = get_scraper(pid).artist_image(name)
                        if image and image.get("bytes"):
                            used = pid
                            break
                    except Exception:
                        continue
                fetched[name] = (image, used)
            image, used = fetched[name]
            if not image:
                continue
            dest = target_dir / "folder.jpg"
            if dest.exists() and not overwrite:
                written_dirs.add(key)
                continue
            try:
                dest.write_bytes(image["bytes"])
                written_dirs.add(key)
                saved_for_track += 1
                results.append({
                    "id": track_id, "status": "ok", "artist": name,
                    "provider": used, "path": str(dest), "bytes": len(image["bytes"]),
                })
            except Exception as exc:
                errors.append(f"{name}: 写入失败 {exc}")
        if saved_for_track:
            done += 1
        else:
            skipped += 1
        if report:
            report(done=done + skipped + failed, message=f"补全艺人头像 {index}/{total}（成功 {done}）")

    return {
        "done": done, "skipped": skipped, "failed": failed,
        "results": results, "errors": errors,
        "message": f"艺人头像补全完成：成功 {done}，跳过 {skipped}，失败 {failed}",
    }


def _normalize_title(value):
    """Normalize a title for duplicate comparison: lowercase, strip punctuation/space."""
    import unicodedata
    value = (value or "").lower()
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r"[^\w\u4e00-\u9fff]+", "", value)
    return value.strip()


def _match_score(local_title, local_artist, cand_title, cand_artist):
    """Similarity score 0..1 for a search candidate against a local track.

    Title similarity dominates; artist agreement acts as a boost/penalty so that
    e.g. a cover by a different artist does not outrank the original.
    """
    from difflib import SequenceMatcher
    lt = _normalize_title(local_title)
    ct = _normalize_title(cand_title)
    if not lt or not ct:
        title_score = 0.0
    elif lt == ct:
        title_score = 1.0
    else:
        title_score = SequenceMatcher(None, lt, ct).ratio()
        if lt in ct or ct in lt:
            title_score = max(title_score, 0.9 if min(len(lt), len(ct)) >= 3 else title_score)
    la, ca = _normalize_title(local_artist), _normalize_title(cand_artist)
    artist_bonus = 0.0
    if la and ca:
        if la == ca:
            artist_bonus = 0.15
        elif la in ca or ca in la:
            artist_bonus = 0.08
        elif not SequenceMatcher(None, la, ca).ratio() >= 0.8:
            artist_bonus = -0.15
    return round(min(1.0, max(0.0, title_score + artist_bonus)), 3)


def _scrape_one_with_provider(local, provider, options=None):
    """Search, match, detail and write one local track using one provider.

    Returns (status, info). status is 'ok' when metadata was written,
    'skipped' when no candidate met the threshold or nothing needed writing,
    'failed' only for unexpected provider errors (the caller decides).
    """
    from scrapers import get_scraper

    options = options or {}
    kind = options.get("kind", "song")
    try:
        min_score = float(options.get("min_score", 0.6))
    except (TypeError, ValueError):
        min_score = 0.6
    only_empty = str(options.get("only_empty", "0")) in ("1", "True", "true", True)
    fetch_lyrics = _want_lyrics(options)
    allowed_fields = set(options.get("fields") or [
        "title", "artist", "album", "album_artist", "year", "track", "disc",
    ])

    local_title = local.get("title") or ""
    local_artist = local.get("artist") or ""
    query = (local.get("album") or "") if kind == "album" else " ".join(
        part for part in (local_artist, local_title) if part
    )
    query = query or local_title
    scraper = get_scraper(provider)

    search = scraper.search(query, kind, limit=10)
    candidates = search.get("candidates") or []
    if not candidates:
        return "skipped", {"reason": "未找到候选（%s）" % str(search.get("error", "无结果"))[:60]}

    scored = [
        (_match_score(local_title, local_artist, c.get("name") or "", c.get("artist") or ""), c)
        for c in candidates
    ]
    best_score, best = max(scored, key=lambda pair: pair[0])
    if best_score < min_score:
        return "skipped", {
            "score": best_score, "candidate": best.get("name", ""),
            "reason": "最佳匹配 %s 仅 %.0f%%，低于阈值" % (best.get("name", ""), best_score * 100),
        }

    detail = scraper.detail(best)
    tracks = detail.get("tracks") or []
    if kind == "album" and tracks:
        ranked = [
            (_match_score(local_title, local_artist, t.get("title"), t.get("artist")), t)
            for t in tracks
        ]
        matched_score, matched = max(ranked, key=lambda pair: pair[0])
        if matched_score < min_score:
            return "skipped", {
                "score": matched_score,
                "reason": "专辑内无足够匹配的曲目（%.0f%%）" % (matched_score * 100),
            }
    else:
        matched = tracks[0] if tracks else {
            "title": local_title, "artist": local_artist,
            "album": detail.get("album", ""), "album_artist": detail.get("album_artist", ""),
            "year": detail.get("year", ""), "song_id": "",
        }

    result = apply_scrape(local["id"], best, detail, matched, {
        "task_id": None,
        "fetch_lyrics": fetch_lyrics,
        "cover_url": detail.get("cover_url") or best.get("cover_url") or "",
        "provider": provider,
        "only_empty": only_empty,
        "fields": sorted(allowed_fields),
    })
    if not result.get("done", 0):
        return "skipped", {"reason": "没有需要写入的字段"}
    return "ok", {
        "score": best_score,
        "candidate": best.get("name", ""),
        "album": detail.get("album", ""),
        "year": detail.get("year", ""),
        "scraped": bool(result.get("scraped_marked")),
    }


def batch_scrape(track_ids, options=None, report=None, cancelled=None):
    """Auto-scrape each selected track: search -> best match -> detail -> write.

    options:
      provider       scraper id (default settings.scraper_provider)
      kind           'song' (per-track) or 'album' (search by album name)
      min_score      threshold 0..1 to accept a candidate (default 0.6)
      only_empty     only write fields that are currently blank
      fetch_lyrics   fetch embedded lyrics (default True)
      fields         optional list of field names to write
      artist_artwork also fetch & save the artist photo into the artist folder
      skip_scraped  skip tracks already marked as fully scraped (default True)
    Returns {"done", "skipped", "failed", "results", "errors", "message"}.
    """
    from scrapers import get_scraper

    options = options or {}
    settings = get_settings()
    provider = options.get("provider") or settings.get("scraper_provider", "netease")
    kind = options.get("kind", "song")
    try:
        min_score = float(options.get("min_score", 0.6))
    except (TypeError, ValueError):
        min_score = 0.6
    only_empty = str(options.get("only_empty", "0")) in ("1", "True", "true", True)
    fetch_lyrics = _want_lyrics(options)
    allowed_fields = set(options.get("fields") or [
        "title", "artist", "album", "album_artist", "year", "track", "disc",
    ])

    scraper = get_scraper(provider)
    want_artwork = str(options.get("artist_artwork", "0")) in ("1", "True", "true", True)
    skip_scraped = str(options.get("skip_scraped", "1")) not in ("0", "False", "false", False)
    artwork_ids = []
    results, errors = [], []
    done = skipped = failed = 0
    total = len(track_ids)

    for index, track_id in enumerate(track_ids, 1):
        if cancelled and cancelled():
            break
        local = get_track(track_id)
        if not local:
            failed += 1
            msg = f"曲目 {track_id} 不在索引中"
            errors.append(msg)
            results.append({"id": track_id, "title": "", "status": "failed", "reason": msg})
            continue

        local_title = local.get("title") or ""
        if skip_scraped and local.get("scraped"):
            skipped += 1
            results.append({
                "id": track_id, "title": local_title, "status": "skipped",
                "reason": "已刮削完整，跳过（可在批量刮削弹窗关闭跳过开关强制重刮）",
            })
            if report:
                report(done=done + skipped + failed, message=f"批量刮削 {index}/{total}（跳过已刮削）")
            continue

        try:
            status, info = _scrape_one_with_provider(local, provider, options)
        except Exception as exc:
            status, info = "failed", {"reason": str(exc)}
        if status == "ok":
            done += 1
            if want_artwork:
                artwork_ids.append(track_id)
            results.append({"id": track_id, "title": local_title, "status": "ok", **info})
        elif status == "skipped":
            skipped += 1
            reason = f"{local_title}: {info.get('reason', '跳过')}"
            results.append({
                "id": track_id, "title": local_title, "status": "skipped",
                **info, "reason": reason,
            })
            if info.get("reason", "").startswith("未找到候选"):
                errors.append(reason)
        else:
            failed += 1
            reason = f"{local_title}: {info.get('reason', '失败')}"
            errors.append(reason)
            results.append({"id": track_id, "title": local_title, "status": "failed", **info, "reason": reason})

        if report:
            report(done=done + skipped + failed, message=f"批量刮削 {index}/{total}（成功 {done}）")

    artist_artwork_result = None
    if want_artwork and artwork_ids:
        if report:
            report(done=done + skipped + failed, message="正在补全艺人头像…")
        artist_artwork_result = save_artist_artwork(
            artwork_ids, {"provider": provider, "overwrite": options.get("artwork_overwrite", "0")},
            report, cancelled,
        )
        if artist_artwork_result.get("errors"):
            errors.extend(artist_artwork_result["errors"])

    if artist_artwork_result:
        results.append({
            "id": -1, "title": "艺人头像", "status": "artwork",
            "_kind": "artwork_summary", "done": artist_artwork_result["done"],
            "detail": artist_artwork_result["message"],
        })
    return {
        "done": done, "skipped": skipped, "failed": failed,
        "results": results, "errors": errors,
        "artist_artwork": artist_artwork_result,
        "message": f"批量刮削完成：成功 {done}，跳过 {skipped}，失败 {failed}"
                   + (f"，艺人头像 {artist_artwork_result['done']} 首" if artist_artwork_result else ""),
    }


# 自动刮削的默认数据源优先级：先网易云，匹配不到再依次尝试其他源
AUTO_SCRAPE_PROVIDERS = ["netease", "qq", "migu"]


def auto_scrape(options=None, report=None, cancelled=None):
    """Scrape every unscraped track, trying providers in priority order.

    For each track the providers are tried in order (netease -> qq -> migu by
    default). The first provider that yields a match above the threshold AND
    writes metadata wins; the remaining providers are skipped for that track.
    Artist artwork is fetched for every successfully scraped track.
    """
    options = options or {}
    providers = options.get("providers") or AUTO_SCRAPE_PROVIDERS
    if isinstance(providers, str):
        providers = [p.strip() for p in providers.split(",") if p.strip()]
    from scrapers import PROVIDERS
    providers = [p for p in providers if p in PROVIDERS] or AUTO_SCRAPE_PROVIDERS

    want_artwork = str(options.get("artist_artwork", "1")) in ("1", "True", "true", True)

    # 只处理未刮削曲目；可选按数据源限定
    where, params = "WHERE scraped=0", []
    if options.get("source_id"):
        where += " AND source_id=?"
        params.append(int(options["source_id"]))
    tracks = get_tracks(where=where, params=tuple(params), limit=10 ** 9)

    results, errors, attempts_summary = [], [], {p: 0 for p in providers}
    artwork_by_provider = {p: [] for p in providers}
    done = skipped = failed = 0
    total = len(tracks)
    if report:
        report(total=total, done=0, message=f"自动刮削启动：共 {total} 首未刮削曲目")

    for index, local in enumerate(tracks, 1):
        if cancelled and cancelled():
            break
        local_title = local.get("title") or ""
        attempts = []
        status = "skipped"
        info = {"reason": "所有数据源均未找到可用匹配"}
        for provider in providers:
            if cancelled and cancelled():
                break
            try:
                attempt_status, attempt_info = _scrape_one_with_provider(local, provider, options)
            except Exception as exc:
                attempt_status, attempt_info = "failed", {"reason": str(exc)}
            attempts.append({
                "provider": provider, "status": attempt_status,
                "score": attempt_info.get("score"),
                "reason": attempt_info.get("reason", ""),
            })
            if attempt_status == "ok":
                status, info = "ok", attempt_info
                break
            # 保留最后一次尝试的失败细节，便于界面展示
            info = attempt_info

        if status == "ok":
            done += 1
            attempts_summary[provider] += 1
            if want_artwork and local.get("id"):
                artwork_by_provider[provider].append(local["id"])
            results.append({
                "id": local["id"], "title": local_title, "status": "ok",
                "provider": provider, "attempts": attempts, **info,
            })
        else:
            if attempts and all(a["status"] == "failed" for a in attempts):
                failed += 1
                status = "failed"
            else:
                skipped += 1
            reason = f"{local_title}: {info.get('reason', '未匹配')}"
            if status == "failed":
                errors.append(reason)
            results.append({
                "id": local["id"], "title": local_title, "status": status,
                "reason": reason, "attempts": attempts,
            })
        if report:
            report(done=done + skipped + failed, message=f"自动刮削 {index}/{total}（成功 {done}）")

    artwork_summary = None
    if want_artwork:
        artwork_ids = {i for ids in artwork_by_provider.values() for i in ids}
        if artwork_ids:
            if report:
                report(done=done + skipped + failed, message="正在补全艺人头像…")
            artwork_summary = save_artist_artwork(
                sorted(artwork_ids), {"overwrite": options.get("artwork_overwrite", "0")},
                report, cancelled,
            )
            if artwork_summary.get("errors"):
                errors.extend(artwork_summary["errors"])
            results.append({
                "id": -1, "title": "艺人头像", "status": "artwork",
                "_kind": "artwork_summary", "done": artwork_summary["done"],
                "detail": artwork_summary["message"],
            })

    source_breakdown = "，".join(f"{p} {n} 首" for p, n in attempts_summary.items() if n)
    return {
        "done": done, "skipped": skipped, "failed": failed,
        "total": total, "results": results, "errors": errors,
        "providers": providers, "source_breakdown": source_breakdown,
        "artist_artwork": artwork_summary,
        "message": f"自动刮削完成：共 {total} 首未刮削，成功 {done}，跳过 {skipped}，失败 {failed}"
                   + (f"（{source_breakdown}）" if source_breakdown else "")
                   + (f"，艺人头像 {artwork_summary['done']} 首" if artwork_summary else ""),
    }


def _md5_file(path, chunk=1024 * 1024):
    digest = hashlib.md5()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


# 音质排序用的格式等级：DSD > 无损 > 有损
_LOSSLESS_DSD = {"DSF", "DFF"}
_LOSSLESS_PCM = {"FLAC", "APE", "WAV", "WV", "TTA", "AIFF", "AIF", "ALAC"}


def quality_info(track):
    """Return a quality score and a short human-readable label for a track.

    Ranking priority: lossless tier > bitrate > sample rate > channels >
    cover/lyrics completeness. Used by duplicate detection to recommend the
    highest-quality copy to keep.
    """
    fmt = (track.get("format") or "").upper()
    tier = 3 if fmt in _LOSSLESS_DSD else (2 if fmt in _LOSSLESS_PCM else 1)
    bitrate = track.get("bitrate") or 0
    if not bitrate and track.get("duration") and track.get("size"):
        try:
            bitrate = int(track["size"] * 8 / track["duration"] / 1000)
        except (TypeError, ZeroDivisionError):
            bitrate = 0
    sample_rate = track.get("sample_rate") or 0
    channels = track.get("channels") or 0
    cover = 1 if track.get("has_cover") else 0
    lyrics = 1 if track.get("lyrics") else 0
    score = (tier, int(bitrate), int(sample_rate), int(channels), cover, lyrics)
    parts = [fmt or "未知"]
    if bitrate:
        parts.append(f"{bitrate} kbps")
    if sample_rate:
        parts.append(f"{(sample_rate / 1000):.1f} kHz")
    return {"score": score, "tier": tier, "bitrate": bitrate, "label": " · ".join(parts)}


def find_duplicates(mode="meta"):
    """Find duplicate tracks.

    mode='meta': group by normalized (title, artist[, album]) from the index.
    mode='file': group by file size then full-file MD5 (exact content duplicates).
    Returns a list of groups: {"key": str, "tracks": [track dict, ...]}.
    """
    with connect() as conn:
        rows = [row_to_dict(r) for r in conn.execute("SELECT * FROM tracks").fetchall()]

    groups = {}
    if mode == "file":
        by_size = {}
        for t in rows:
            by_size.setdefault(t.get("size"), []).append(t)
        for size, items in by_size.items():
            if len(items) < 2:
                continue
            by_hash = {}
            for t in items:
                path = Path(t["path"])
                if not path.exists():
                    continue
                try:
                    h = _md5_file(path)
                except Exception:
                    continue
                by_hash.setdefault(h, []).append(t)
            for h, group in by_hash.items():
                if len(group) > 1:
                    groups[f"md5:{h[:12]}"] = group
    else:
        by_key = {}
        for t in rows:
            title = _normalize_title(t.get("title"))
            artist = _normalize_title(t.get("artist"))
            if not title:
                continue
            key = f"{title}|{artist}"
            by_key.setdefault(key, []).append(t)
        for key, group in by_key.items():
            if len(group) > 1:
                groups[key] = group

    result = []
    for key, group in groups.items():
        # 音质最高的排在最前，作为「建议保留」的那首；相同质量时按 id 保证稳定
        ranked = sorted(group, key=lambda t: (quality_info(t)["score"], -t["id"]), reverse=True)
        tracks = []
        for index, t in enumerate(ranked):
            info = quality_info(t)
            tracks.append({
                **t,
                "quality_label": info["label"],
                "quality_tier": info["tier"],
                "quality_bitrate": info["bitrate"],
                "recommended": index == 0,
            })
        result.append({"key": key, "count": len(tracks), "tracks": tracks, "keep_id": tracks[0]["id"]})
    result.sort(key=lambda g: (-g["count"], g["key"]))
    return result


def delete_tracks(track_ids, task_id=None, report=None, cancelled=None):
    """Move selected audio files to the OS trash, then remove them from the index."""
    errors = []
    done = 0
    total = len(track_ids)
    for track_id in track_ids:
        if cancelled and cancelled():
            break
        track = get_track(track_id)
        if not track:
            errors.append(f"曲目 {track_id} 不在索引中")
            continue
        path = Path(track["path"])
        if not path.exists():
            errors.append(f"文件不存在：{path}")
            continue
        try:
            send2trash(str(path))
            cover = track.get("cover_path")
            if cover and Path(cover).exists():
                try:
                    Path(cover).unlink()
                except Exception:
                    pass
            with connect() as conn:
                conn.execute("DELETE FROM tracks WHERE id=?", (track_id,))
            log_operation(
                "delete", str(path),
                {"path": str(path), "title": track.get("title", ""), "artist": track.get("artist", "")},
                {}, None, task_id,
            )
            done += 1
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
        if report:
            report(done=done, message=f"移入废纸篓 {done}/{total}")
    return {"done": done, "errors": errors, "message": f"已将 {done} 个文件移入废纸篓"}


def rollback(operation_id):
    with connect() as conn:
        op = row_to_dict(conn.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone())
    if not op:
        raise ValueError("操作记录不存在")
    if op.get("rolled_back_at"):
        raise ValueError("该操作已回滚")
    raw_before = op.get("before_json") or {}
    before = json.loads(raw_before) if isinstance(raw_before, str) else raw_before
    target = Path(before.get("path") if op["kind"] == "move" else op["target_path"])
    target.parent.mkdir(parents=True, exist_ok=True)
    track_id = None
    if op["kind"] == "move":
        current = Path(op["target_path"])
        if not current.exists():
            raise ValueError("目标文件不存在，无法回滚移动")
        if target.exists():
            raise ValueError("原路径已存在同名文件，无法安全回滚")
        shutil.move(str(current), str(target))
    else:
        backup = op.get("backup_path")
        if not backup or not Path(backup).exists():
            raise ValueError("备份文件不存在，无法回滚")
        shutil.copy2(backup, target)
    with connect() as conn:
        row = conn.execute("SELECT id FROM tracks WHERE path=?", (op["target_path"],)).fetchone()
        if row:
            track_id = row["id"]
        if op["kind"] == "move":
            conn.execute("UPDATE tracks SET path=? WHERE path=?", (str(target), op["target_path"]))
            conn.execute("UPDATE tracks SET rel_path=? WHERE path=?", (target.name, str(target)))
        conn.execute("UPDATE operations SET rolled_back_at=? WHERE id=?", (now(), operation_id))
    if track_id:
        meta = read_metadata(str(target))
        _update_db(track_id, meta)
    return {"target": str(target), "kind": op["kind"]}
