"""Auto-scrape every unscraped video title (design §7.2, §3.4)."""
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from db import connect, get_settings, row_to_dict
import video_naming
import video_providers as vp
import video_scrape as vs
import video_write
from video_scanner import normalize_title


# 搜索候选短缓存：同一任务里多个条目常共用常见查询词（如「第 1 季」），
# 进程内复用可显著减少 TMDB 请求。provider.detail 已有自己的 7 天磁盘缓存。
_SEARCH_CACHE = {}
_SEARCH_LOCK = threading.Lock()
_SEARCH_LIMIT = 500


def _cached_search(provider, query, media_type, limit=10):
    key = (provider.name, media_type, query, limit)
    with _SEARCH_LOCK:
        hit = _SEARCH_CACHE.get(key)
    if hit is not None:
        return hit
    result = provider.search(query, media_type, limit=limit)
    with _SEARCH_LOCK:
        if len(_SEARCH_CACHE) >= _SEARCH_LIMIT:
            _SEARCH_CACHE.clear()
        _SEARCH_CACHE[key] = result
    return result


def _scrape_candidate(media, provider, low_threshold, settings):
    """只做网络阶段：搜索、排序、取详情。写盘阶段仍按原顺序串行执行。"""
    import video_scrape as vs
    import video_providers as vp

    local = vs.build_query(media)
    local["media_type"] = media.get("media_type")
    local["tmdb_language"] = settings.get("tmdb_language")
    candidates = []
    for q in vs.search_query_variants(local, media):
        candidates = _cached_search(provider, q, media.get("media_type"), 10)
        if candidates:
            break
    ranked = vs.ranked_candidates(local, candidates)
    if not ranked:
        return {"status": "failed", "reason": "无候选"}
    top = ranked[0]
    original = vs.clean_search_title(media.get("original_title") or "")
    if top["score"] < low_threshold and original and original != local["clean_title"]:
        try:
            alt = dict(local)
            alt["clean_title"] = original
            alt["query"] = original
            alt_ranked = vs.ranked_candidates(
                alt, _cached_search(provider, original, media.get("media_type"), 10)
            )
            if alt_ranked and alt_ranked[0]["score"] > top["score"]:
                top = alt_ranked[0]
                local["query"] = original
        except Exception:
            pass
    if top["score"] < low_threshold:
        return {"status": "low", "score": top["score"], "local": local}
    detail = provider.detail(top["external_id"], media.get("media_type"))
    detail = vp.enrich_imdb(detail, settings)
    return {"status": "ok", "top": top, "local": local, "detail": detail}


def auto_scrape_video(media_type=None, options=None, report=None, cancelled=None):
    """Scrape all unscraped movie/tv titles with multi-provider fallback.

    Decision 3B: candidates scoring < 80 are NOT written; they are counted as
    ``low_score`` and kept for manual confirmation.
    Decision 2B: OMDb enrichment is applied when configured.
    Decision 4A: field_locks protect manually edited fields (handled by apply).
    """
    options = options or {}
    settings = get_settings()
    low_threshold = float(
        options.get("min_score")
        or settings.get("video_match_threshold")
        or 80
    )
    # organize='1'：整理全库时强制整理（不再受设置里「刮削完成后自动整理」开关限制）；
    # organize_existing='1'：已刮削条目也纳入本次任务——不重刮，只按 Emby 规则
    # 改名归位（check 为空计划的条目秒过）。这是「整理全库」按钮的默认行为。
    force_organize = str(options.get("organize") or "") == "1"
    organize_existing = str(options.get("organize_existing") or "") == "1"

    # 显式传入 ids 时只处理选中条目；批量重刮不受 scraped=1 限制。
    ids = [int(i) for i in (options.get("ids") or [])]
    if ids:
        placeholders = ",".join("?" for _ in ids)
        where = f"WHERE mt.media_type IN ('movie','tv') AND mt.locked=0 AND mt.id IN ({placeholders})"
        params = list(ids)
    else:
        where = "WHERE mt.media_type IN ('movie','tv') AND mt.locked=0"
        if not organize_existing:
            where += " AND mt.scraped=0"
        params = []
        if media_type in ("movie", "tv"):
            where += " AND mt.media_type=?"
            params.append(media_type)
        # Automation passes the just-scanned source so a directory scan does not
        # trigger a scrape of the entire library.
        if options.get("source_id"):
            where += " AND mt.source_id=?"
            params.append(int(options["source_id"]))
    with connect() as conn:
        rows = [row_to_dict(r) for r in conn.execute(
            f"SELECT mt.*, "
            f"(SELECT rel_path FROM movie_files WHERE title_id=mt.id ORDER BY id LIMIT 1) AS sample_path, "
            f"(SELECT rel_path FROM tv_episodes WHERE title_id=mt.id ORDER BY id LIMIT 1) AS episode_path "
            f"FROM media_titles mt {where} ORDER BY mt.id",
            tuple(params),
        ).fetchall()]

    total = len(rows)
    if report:
        report(total=total, message=f"待处理 {total} 条")
    if total == 0:
        msg = "选中的条目已被移除" if ids else "没有需要处理的影视条目"
        return {"done": 0, "message": msg, "results": {
            "scraped": 0, "low_score": 0, "failed": 0, "total": 0,
        }}

    provider = vp.active_provider(settings)
    # P0: never let the offline mock provider write fabricated metadata,
    # artwork or NFOs into a real media library.
    if getattr(provider, "is_mock", False):
        msg = "未配置 TMDB API Key，已阻止自动刮削写入示例数据（媒体库未被修改）"
        if report:
            report(total=total, done=0, message=msg)
        return {
            "done": 0, "message": msg,
            "results": {
                "scraped": 0, "low_score": 0, "failed": 0,
                "total": total, "blocked": total, "provider": provider.name,
            },
        }
    scraped = low_score = failed = skipped_cloud = 0
    failed_items = []
    low_items = []
    cloud_items = []
    done = 0
    # 云盘/网络挂载（Quark/FUSE/NFS）写端不可靠：整理全库只处理本地盘条目。
    # 以 sources.is_cloud 标记为准（用户可在数据源上手动确认），不依赖 mount 探测。
    with connect() as conn:
        cloud_ids = {
            int(r[0]) for r in conn.execute(
                "SELECT id FROM sources WHERE is_cloud=1"
            ).fetchall()
        }
    # 设置里开启「刮削完成后自动整理」或本次任务强制整理时，按 Emby 规则改名归位。
    auto_organize = force_organize or video_naming.auto_organize_enabled(settings)
    organized = 0
    organize_only = 0
    organize_deferred = 0
    organize_failed = []

    def _organize_one(media):
        """对单条执行 auto_organize，返回展示用备注。异常只记数不中断。"""
        nonlocal organized, organize_only, organize_deferred
        note = ""
        org = video_naming.auto_organize(media["id"], settings)
        if org.get("applied"):
            organized += org["applied"]
            organize_only += 1
            note = f" 整理{org['applied']}项"
        if org.get("deferred_deletes"):
            organize_deferred += org["deferred_deletes"]
        if org.get("errors"):
            organize_failed.append({
                "id": media["id"], "title": media["title"],
                "reason": str(org["errors"][0])[:80],
            })
        return note

    # 网络阶段并行、写盘阶段串行：搜索/取详情是纯远端 IO，并发不会造成
    # 文件冲突；DB/NFO/图片写入仍按原顺序逐条执行，保留任务进度与取消语义。
    pending = []
    for index, media in enumerate(rows):
        cloud = int(media.get("source_id") or 0) in cloud_ids
        already = media.get("scraped") == 1 and not ids
        if not cloud and not already:
            pending.append((index, media))
    prepared = {}
    if pending and not (cancelled and cancelled()):
        workers = min(3, len(pending))  # 与缺集审计一致，QPS 由 provider 限流器兜底
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_scrape_candidate, media, provider, low_threshold, settings): index
                for index, media in pending
            }
            for future in as_completed(futures):
                index = futures[future]
                try:
                    prepared[index] = future.result()
                except Exception as exc:
                    prepared[index] = {"status": "failed", "reason": str(exc)[:80]}

    for index, media in enumerate(rows):
        if cancelled and cancelled():
            break
        # 云盘源：整条跳过，不做刮削写入、图片/NFO 或改名归位。
        if int(media.get("source_id") or 0) in cloud_ids:
            skipped_cloud += 1
            done += 1
            cloud_items.append({"id": media["id"], "title": media["title"]})
            if report:
                report(done=done, message=f"{done}/{total} {media['title'][:16]} 云盘源，跳过写入")
            continue
        # 已刮削条目：不重刮，只按 Emby 规则整理归位（整理全库的存量部分）
        if media.get("scraped") == 1 and not ids:
            done += 1
            note = _organize_one(media) if auto_organize else ""
            if report:
                report(done=done, message=f"{done}/{total} {media['title'][:16]} 已刮削{note or ' · 就位'}")
            continue
        done += 1
        outcome = prepared.get(index) or {"status": "failed", "reason": "未执行"}
        if outcome["status"] == "failed":
            failed += 1
            failed_items.append({
                "id": media["id"], "title": media["title"], "reason": outcome.get("reason", "无候选")
            })
            if report:
                report(done=done, message=f"{done}/{total} {media['title'][:16]} 失败")
            continue
        if outcome["status"] == "low":
            low_score += 1
            low_items.append({
                "id": media["id"], "title": media["title"], "score": outcome.get("score", 0)
            })
            if report:
                report(done=done, message=f"{done}/{total} {media['title'][:16]} 低分 {outcome['score']:.0f} 跳过")
            continue
        top, local, detail = outcome["top"], outcome["local"], outcome["detail"]
        try:
            video_write.apply_scrape(
                media["id"], detail, detail,
                {
                    "provider": provider.name,
                    "external_id": top["external_id"],
                    "query": local["query"],
                    "score": top["score"],
                    # selected_fields=None -> write all incoming fields
                },
            )
            scraped += 1
            organize_note = _organize_one(media) if auto_organize else ""
            if report:
                report(done=done,
                       message=f"{done}/{total} {media['title'][:16]} ✓ {top['score']:.0f}分{organize_note}")
        except Exception as exc:
            failed += 1
            failed_items.append({"id": media["id"], "title": media["title"], "reason": str(exc)[:80]})
            if report:
                report(done=done, message=f"{done}/{total} {media['title'][:16]} 失败")

    results = {
        "scraped": scraped, "low_score": low_score, "failed": failed,
        "total": total, "provider": provider.name,
        "low_items": low_items[:50], "failed_items": failed_items[:50],
        "skipped_cloud": skipped_cloud, "cloud_items": cloud_items[:50],
        "organized": organized,
        "organize_existing": organize_only,
        "organize_deferred": organize_deferred,
        "organize_failed": organize_failed[:50],
    }
    message = f"完成 {done}/{total}：成功 {scraped}，低分跳过 {low_score}，失败 {failed}"
    if skipped_cloud:
        message += f"；云盘源跳过 {skipped_cloud} 条"
    if auto_organize:
        if organized:
            message += f"；自动整理 {organized} 项（存量 {organize_only}）"
        if organize_failed:
            message += f"，{len(organize_failed)} 条整理失败"
        if organize_deferred:
            message += f"，{organize_deferred} 项删除待确认"
    return {
        "done": done,
        "message": message,
        "results": results,
    }
