"""Write scraped / edited metadata to video titles (M2-3 + M2-5 write path)."""
import json
from pathlib import Path

from db import connect, now, row_to_dict, log_operation
from video_providers import get_provider, enrich_imdb, cache_get, cache_set
import video_artwork
import nfo as nfo_mod

# Fields allowed to be written into media_titles by the scrape/apply layer.
TITLE_FIELDS = (
    "title", "original_title", "sort_title", "year", "release_date", "overview",
    "tagline", "rating", "votes", "imdb_rating", "imdb_votes",
    "rotten_tomatoes", "metacritic",
    "certification", "genres", "countries",
    "languages", "studios", "networks", "status", "runtime", "tmdb_id",
    "imdb_id", "tvdb_id", "collection_name", "franchise_id",
    "tmdb_collection_id", "franchise_order", "franchise_phase",
)


def _load_locks(media):
    try:
        return set(json.loads((media or {}).get("field_locks") or "[]"))
    except Exception:
        return set()


def _filter_by_locks(incoming, locks, force_keys=None):
    """Drop locked fields unless explicitly forced by the user."""
    force = set(force_keys or [])
    return {k: v for k, v in (incoming or {}).items() if k not in locks or k in force}


def _apply_collection(conn, media_id, detail):
    """Backfill movie_franchises from TMDB belongs_to_collection (design §7.3)."""
    collection = (detail or {}).get("collection") or {}
    cid = str(collection.get("id") or "")
    if not cid:
        return {}
    row = conn.execute(
        "SELECT id FROM movie_franchises WHERE tmdb_collection_id=?", (cid,)
    ).fetchone()
    if row:
        franchise_id = row["id"]
    else:
        cur = conn.execute(
            "INSERT INTO movie_franchises(name, original_name, tmdb_collection_id, overview, "
            "first_release_year, created_at) VALUES(?,?,?,?,?,?)",
            (
                collection.get("name") or "",
                collection.get("original_title") or "",
                cid,
                collection.get("overview") or "",
                (collection.get("parts") or [{}])[0].get("release_date", "")[:4],
                now(),
            ),
        )
        franchise_id = cur.lastrowid
    parts = collection.get("parts") or []
    ordered = sorted([p for p in parts if p.get("release_date")], key=lambda p: p["release_date"])
    order = 0
    for idx, part in enumerate(ordered, 1):
        if str(part.get("id")) == str((detail or {}).get("external_id")) or str(part.get("id")) == str(detail.get("tmdb_id", "")):
            order = idx
            break
    return {
        "collection_name": collection.get("name") or "",
        "tmdb_collection_id": cid,
        "franchise_id": franchise_id,
        "franchise_order": order,
    }


def _absolute_offsets(detail):
    """绝对集号映射：{季号: 偏移}，绝对集号 = 偏移 + 该季集号。

    两种情况都要兼容：
    * 每季从 E01 重新编号（多数剧集）→ 偏移是该季之前的集数累计；
    * TMDB 本身就用全剧绝对编号（《海贼王》S02 直接从 E62 开始）→ 偏移为 0，
      否则会二次累加，把第 62 集写成第 123 集。
    """
    seasons = sorted(
        (s for s in (detail or {}).get("seasons") or []
         if int(s.get("season_number") or 0) > 0),
        key=lambda s: int(s["season_number"]),
    )
    already_absolute = False
    for season in seasons:
        numbers = [int(e.get("episode_number") or 0) for e in (season.get("episodes") or [])]
        numbers = [n for n in numbers if n]
        if int(season["season_number"]) > 1 and numbers and min(numbers) > 1:
            already_absolute = True
            break

    offsets, running = {}, 0
    for season in seasons:
        number = int(season["season_number"])
        offsets[number] = 0 if already_absolute else running
        episodes = season.get("episodes") or []
        running += len(episodes) or int(season.get("episode_count") or 0)
    return offsets


def _write_tv_details(conn, media_id, detail, locks, force_keys, settings):
    """Write season + episode fields for TV titles.

    季集坐标统一走 episode_mapping.local_key_map：TMDB 单季本地拆季、TMDB
    绝对编号、本地压单季等情况都折回本地 (季, 集)，不再各自硬编码偏移。
    """
    from episode_mapping import build_mapping

    updated_seasons = updated_episodes = 0
    row = conn.execute("SELECT episode_order FROM media_titles WHERE id=?", (media_id,)).fetchone()
    episode_order = (row["episode_order"] or "") if row else ""
    local_episodes = [
        {
            "season_number": r["season_number"], "episode_number": r["episode_number"],
            "title": r["title"], "air_date": r["air_date"],
            "runtime": r["runtime"], "duration": r["duration"],
        }
        for r in conn.execute(
            "SELECT season_number,episode_number,title,air_date,runtime,duration FROM tv_episodes "
            "WHERE title_id=? AND season_number>0 AND episode_number>0",
            (media_id,),
        ).fetchall()
    ]
    key_map = build_mapping(detail, local_episodes, episode_order, media_id, conn)
    for season in (detail or {}).get("seasons") or []:
        num = season.get("season_number")
        if num is None:
            continue
        srow = conn.execute(
            "SELECT * FROM tv_seasons WHERE title_id=? AND season_number=?", (media_id, num)
        ).fetchone()
        if srow:
            season_fields = {
                "title": season.get("name") or "",
                "overview": season.get("overview") or "",
                "air_date": season.get("air_date") or "",
            }
            # Season-level locks stored as JSON in a dedicated key would need schema;
            # for M2 we apply all season fields (episode titles are filename-derived).
            conn.execute(
                "UPDATE tv_seasons SET title=?,overview=?,air_date=?,scraped=1,updated_at=? WHERE id=?",
                (season_fields["title"], season_fields["overview"], season_fields["air_date"], now(), srow["id"]),
            )
            updated_seasons += 1
        # 不再因为本地没有同名季就跳过分集：续季场景分集可能落在别的本地季
        # （TMDB 只有 S1、本地 S02 装的是 E26–E50），映射会给出正确的本地坐标。
        for ep in season.get("episodes") or []:
            en = ep.get("episode_number")
            if not en:
                continue
            target = key_map.get((int(num), int(en)))
            if not target:
                continue  # 本地无对应集，保留文件名推导的数据
            db_season, db_episode = target
            erow = conn.execute(
                "SELECT id FROM tv_episodes WHERE title_id=? AND season_number=? AND episode_number=?",
                (media_id, db_season, db_episode),
            ).fetchone()
            if not erow:
                continue  # keep M1 filename-derived data for unmatched episodes
            conn.execute(
                "UPDATE tv_episodes SET title=?,overview=?,air_date=?,runtime=?,imdb_id=?,"
                "tmdb_id=?,still_path=?,scraped=1,updated_at=? WHERE id=?",
                (
                    ep.get("name") or "", ep.get("overview") or "", ep.get("air_date") or "",
                    int(ep.get("runtime") or 0), ep.get("imdb_id") or "",
                    str(ep.get("id") or ""), ep.get("still_path") or "", now(), erow["id"],
                ),
            )
            updated_episodes += 1
    return updated_seasons, updated_episodes


def _report_progress(options, done, message):
    """Forward phase progress to the task queue when running as a task."""
    callback = (options or {}).get("progress")
    if callable(callback):
        try:
            callback(done=done, message=message)
        except Exception:
            pass  # progress reporting must never break a write


def apply_scrape(media_id, incoming, detail=None, options=None):
    """Apply a scraped detail to a title. Returns a result summary.

    ``incoming`` is the normalized field dict from media_detail_diff.
    ``options`` may include:
      - ``selected_fields``: list of field keys to write (others ignored)
      - ``force_fields``: list of locked keys the user chose to overwrite
      - ``images``: dict of image type -> {selected}
      - ``download_images``, ``generate_nfo``: bool overrides
      - ``provider``, ``external_id``: for artwork URLs / cache
    """
    options = options or {}
    from db import get_settings
    settings = get_settings()
    # P0: mock provider returns fabricated sample metadata. Never let it touch
    # a real media library (DB fields, artwork or NFOs) without an explicit key.
    _report_progress(options, 0, "正在准备写入…")
    provider_name = options.get("provider") or ""
    provider_obj = get_provider(provider_name, settings) if provider_name else None
    if provider_obj and getattr(provider_obj, "is_mock", False):
        raise RuntimeError(
            "未配置真实刮削源（TMDB API Key 为空），已阻止写入示例数据。"
            "请先在设置中填入 TMDB API Key 后再刮削；媒体库未被修改。"
        )
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
        if not row:
            raise ValueError("影视条目不存在")
        media = row_to_dict(row)
    media_type = media["media_type"]
    locks = _load_locks(media)

    selected = options.get("selected_fields")
    force = set(options.get("force_fields") or [])
    fields = dict(incoming or {})
    # Normalize provider detail keys into local field names (auto path passes
    # the raw detail; manual path passes an already-normalized dict).
    if fields.get("vote_average") and not fields.get("rating"):
        fields["rating"] = fields["vote_average"]
    if fields.get("vote_count") and not fields.get("votes"):
        fields["votes"] = fields["vote_count"]
    if "collection" in fields and "tmdb_collection_id" not in fields:
        collection = fields.get("collection") or {}
        fields["tmdb_collection_id"] = str(collection.get("id") or "") if isinstance(collection, dict) else ""
        fields["collection_name"] = collection.get("name", "") if isinstance(collection, dict) else ""
    if selected is not None:
        fields = {k: v for k, v in fields.items() if k in selected}
    fields = _filter_by_locks(fields, locks, force)

    # External IDs are not part of the visible diff fields, so persist them
    # from the incoming payload / provider detail on every real scrape.
    detail = detail or {}
    ext_values = {
        "tmdb_id": (incoming or {}).get("tmdb_id")
        or (detail.get("external_id") if (options.get("provider") == "tmdb" or detail.get("provider") == "tmdb") else ""),
        "imdb_id": (incoming or {}).get("imdb_id") or detail.get("imdb_id"),
        "tvdb_id": (incoming or {}).get("tvdb_id") or detail.get("tvdb_id"),
    }
    for key, value in ext_values.items():
        if value and key not in locks:
            fields[key] = str(value)

    # Normalize list values for storage.
    for key in ("genres", "countries", "languages", "studios", "networks"):
        if key in fields and isinstance(fields[key], list):
            fields[key] = "|".join(
                x.get("name", "") if isinstance(x, dict) else str(x) for x in fields[key] if x
            )

    # Collection backfill (unlocked only).
    collection_update = {}
    if media_type == "movie" and detail and "collection_name" not in locks:
        with connect() as conn:
            collection_update = _apply_collection(conn, media_id, detail)

    write_fields = {k: v for k, v in fields.items() if k in TITLE_FIELDS}
    write_fields.update(collection_update)

    with connect() as conn:
        # Capture before snapshot for operation log (no full-file backup for scrape).
        before = {k: media.get(k) for k in write_fields}
        if write_fields:
            cols = ", ".join(f"{k}=?" for k in write_fields)
            conn.execute(
                f"UPDATE media_titles SET {cols}, scraped=1, last_scrape_at=?, "
                f"scrape_provider=?, updated_at=? WHERE id=?",
                tuple(write_fields.values())
                + (now(), options.get("provider") or "", now(), media_id),
            )
        else:
            conn.execute(
                "UPDATE media_titles SET scraped=1, last_scrape_at=?, scrape_provider=?, updated_at=? WHERE id=?",
                (now(), options.get("provider") or "", now(), media_id),
            )
        us = ue = 0
        if media_type == "tv" and detail:
            us, ue = _write_tv_details(conn, media_id, detail, locks, force, settings)
    _report_progress(options, 1, "元数据已写入，正在写演职员…")

    # Write credits.
    credits_written = 0
    if detail and (detail.get("credits") or {}):
        credits_written = _write_credits(media_id, detail)
    _report_progress(options, 2, f"已写入 {credits_written} 位演职员，正在处理图片…")

    # Artwork + NFO.
    art_result = {"written": [], "bytes": 0, "people": 0}
    nfo_written = []
    want_images = str(options.get("download_images", settings.get("cover_download", "1"))) not in ("0", "False", "false", False)
    want_nfo = str(options.get("generate_nfo", settings.get("generate_nfo", "1"))) not in ("0", "False", "false", False)
    provider = get_provider(options.get("provider") or "tmdb", settings)
    # 手动重新刮削默认覆盖已有海报：否则「重新刮削」会被 overwrite_artwork=0
    # 静默跳过写入，磁盘上那张错的海报永远换不掉（用户侧表现就是刮削无效）。
    _overwrite_raw = options.get("overwrite_artwork",
                                 settings.get("overwrite_artwork", "0"))
    overwrite = str(_overwrite_raw) not in ("0", "False", "false", "None", "")
    if want_images:
        art_result = video_artwork.save_artwork(
            media_id, media_type, detail, options.get("images"), overwrite, provider
        )
        cover_updates = {}
        for written in art_result.get("written") or []:
            name = Path(written).name
            if name == "poster.jpg":
                cover_updates["poster_path"] = written
            elif name == "fanart.jpg":
                cover_updates["fanart_path"] = written
            elif name == "banner.jpg":
                cover_updates["banner_path"] = written
        # The artwork file may already exist from tMM/Emby and was skipped;
        # still point the DB at it so the UI can show a poster.
        art_root, _ = video_artwork._media_root(media_type, media_id)
        if art_root:
            for field, filename in (("poster_path", "poster.jpg"),
                                    ("fanart_path", "fanart.jpg"),
                                    ("banner_path", "banner.jpg")):
                candidate = art_root / filename
                if field not in cover_updates and candidate.is_file():
                    cover_updates[field] = str(candidate)
        if cover_updates:
            with connect() as conn:
                cols = ", ".join(f"{k}=?" for k in cover_updates)
                conn.execute(
                    f"UPDATE media_titles SET {cols} WHERE id=?",
                    tuple(cover_updates.values()) + (media_id,),
                )
    _report_progress(options, 3, "图片已处理，正在生成 NFO…")
    if want_nfo:
        meta = dict(media)
        meta.update(write_fields)
        nfo_written = nfo_mod.generate_nfo(
            media_id, media_type, meta, detail, manual=False, overwrite=overwrite
        )
        # generate_nfo 默认保留已存在 NFO；只把新片名同步进它的 <title>，
        # 让 Emby 扫描磁盘时读到刮削后的名称（其余字段不动）。
        if write_fields.get("title"):
            nfo_mod.sync_existing_nfo_title(media_id, media_type, write_fields["title"])
    _report_progress(options, 4, "NFO 已写入，正在记录结果…")

    # Match log.
    with connect() as conn:
        conn.execute(
            "INSERT INTO media_match_logs(owner_type,owner_id,provider,query,candidate_id,score,result,created_at) "
            "VALUES('title',?,?,?,?,?,?,?)",
            (
                media_id, options.get("provider") or "",
                options.get("query") or "", str(options.get("external_id") or ""),
                float(options.get("score") or 0), "applied", now(),
            ),
        )
    # log_operation opens its own connection; call it outside the write transaction.
    log_operation(
        "scrape_video", f"media:{media_id}", before, write_fields, None,
    )

    # 刮削完成后立即复检完整性：满足条件即加锁，后续扫描/整理/去重跳过。
    try:
        from media_lock import refresh_lock
        refresh_lock(media_id)
    except Exception:  # noqa: BLE001 加锁失败不影响刮削结果
        pass

    # 主题曲 best-effort：写在字段/图片/NFO 之后，失败不影响整体成功状态。
    theme_notes = []
    try:
        if media_type in ("tv", "movie") and str(settings.get("video_theme_scrape", "1")) == "1":
            with connect() as conn:
                existing = conn.execute(
                    "SELECT id FROM media_themes WHERE title_id=?", (media_id,)
                ).fetchall()
            if not existing or options.get("overwrite_themes"):
                import video_themes
                fetched = video_themes.fetch_themes(media, settings)
                if fetched.get("matched"):
                    video_themes.store_themes(
                        media_id, fetched.get("items") or [],
                        fetched.get("source") or "", fetched.get("external_id") or "",
                    )
                    theme_notes.append(f"主题曲 {len(fetched.get('items') or [])} 首")
                else:
                    theme_notes.append(f"主题曲未获取：{fetched.get('message') or '无数据'}")
    except Exception as exc:  # noqa: BLE001 主题曲失败不影响主刮削
        theme_notes.append(f"主题曲抓取失败：{exc}")

    # 主题曲音频 best-effort：仅当用户开启「刮削后自动下载」时执行。
    try:
        if (media_type in ("tv", "movie")
                and str(settings.get("video_theme_audio_auto", "0")) == "1"):
            import video_theme_audio
            audio = video_theme_audio.download_theme_audio(media_id, settings, force=False)
            if audio.get("downloaded"):
                theme_notes.append(f"主题曲音频 {audio.get('downloaded')} 首")
            else:
                theme_notes.append(f"主题曲音频未下载：{audio.get('message') or '无数据'}")
    except Exception as exc:  # noqa: BLE001 音频下载失败不影响刮削结果
        theme_notes.append(f"主题曲音频下载失败：{exc}")

    return {
        "ok": True,
        "media_id": media_id,
        "fields_written": sorted(write_fields.keys()),
        "locked_skipped": sorted(locks - force),
        "seasons_updated": us,
        "episodes_updated": ue,
        "credits_written": credits_written,
        "artwork": art_result,
        "nfo": nfo_written,
        "notes": theme_notes,
    }


def _write_credits(media_id, detail):
    credits = (detail or {}).get("credits") or {}
    rows = []
    for i, person in enumerate((credits.get("cast") or [])[:30]):
        rows.append(("cast", person.get("name", ""), person.get("character", ""), i, person.get("_local_profile", "")))
    order = 30
    job_map = {"director": "director", "writer": "writer", "producer": "producer"}
    for person in credits.get("crew") or []:
        role = job_map.get((person.get("job") or "").lower())
        if role:
            rows.append((role, person.get("name", ""), "", order, person.get("_local_profile", "")))
            order += 1
    if not rows:
        return 0
    with connect() as conn:
        conn.execute("DELETE FROM media_credits WHERE owner_type='title' AND owner_id=?", (media_id,))
        conn.executemany(
            "INSERT INTO media_credits(owner_type,owner_id,person_name,role_type,character_name,order_index,profile_path) "
            "VALUES('title',?,?,?,?,?,?)",
            # Column order is person_name, role_type, character_name, ...
            [(media_id, name, role, character, idx, profile) for role, name, character, idx, profile in rows],
        )
    return len(rows)


def edit_media(media_id, updates, force=False):
    """Manual edit. Writes fields and records them in field_locks."""
    allowed = set(TITLE_FIELDS)
    clean = {k: v for k, v in (updates or {}).items() if k in allowed}
    if not clean:
        raise ValueError("没有可编辑的字段")
    with connect() as conn:
        row = conn.execute("SELECT * FROM media_titles WHERE id=?", (media_id,)).fetchone()
        if not row:
            raise ValueError("影视条目不存在")
        media = row_to_dict(row)
        locks = _load_locks(media)
        locks.update(clean.keys())
        before = {k: media.get(k) for k in clean}
        cols = ", ".join(f"{k}=?" for k in clean)
        conn.execute(
            f"UPDATE media_titles SET {cols}, field_locks=?, updated_at=? WHERE id=?",
            tuple(clean.values()) + (json.dumps(sorted(locks), ensure_ascii=False), now(), media_id),
        )
    log_operation("edit_video", f"media:{media_id}", before, clean, None)
    return {"ok": True, "media_id": media_id, "updated": sorted(clean.keys()), "field_locks": sorted(locks)}
