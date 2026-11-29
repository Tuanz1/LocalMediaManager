"""Auto-scrape every unscraped video title (design §7.2, §3.4)."""
from db import connect, get_settings, row_to_dict
import video_naming
import video_providers as vp
import video_scrape as vs
import video_write
from video_scanner import normalize_title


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
        where = f"WHERE mt.media_type IN ('movie','tv') AND mt.id IN ({placeholders})"
        params = list(ids)
    else:
        where = "WHERE mt.media_type IN ('movie','tv')"
        if not organize_existing:
            where += " AND mt.scraped=0"
        params = []
        if media_type in ("movie", "tv"):
            where += " AND mt.media_type=?"
            params.append(media_type)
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
    scraped = low_score = failed = 0
    failed_items = []
    low_items = []
    done = 0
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

    for media in rows:
        if cancelled and cancelled():
            break
        # 已刮削条目：不重刮，只按 Emby 规则整理归位（整理全库的存量部分）
        if media.get("scraped") == 1 and not ids:
            done += 1
            note = _organize_one(media) if auto_organize else ""
            if report:
                report(done=done, message=f"{done}/{total} {media['title'][:16]} 已刮削{note or ' · 就位'}")
            continue
        done += 1
        try:
            local = vs.build_query(media)
            local["media_type"] = media.get("media_type")
            local["tmdb_language"] = settings.get("tmdb_language")
            candidates = []
            for q in vs.search_query_variants(local, media):
                candidates = provider.search(q, media.get("media_type"), limit=10)
                if candidates:
                    break
            ranked = vs.ranked_candidates(local, candidates)
            if not ranked:
                failed += 1
                failed_items.append({"id": media["id"], "title": media["title"], "reason": "无候选"})
                if report:
                    report(done=done, message=f"{done}/{total} {media['title'][:16]} 无候选")
                continue
            top = ranked[0]
            # Fallback: when the local title is a translation, try the original
            # title stored in the library before giving up on this item.
            original = vs.clean_search_title(media.get("original_title") or "")
            if top["score"] < low_threshold and original and original != local["clean_title"]:
                try:
                    alt = dict(local)
                    alt["clean_title"] = original
                    alt["query"] = original
                    alt_ranked = vs.ranked_candidates(
                        alt, provider.search(original, media.get("media_type"), limit=10)
                    )
                    if alt_ranked and alt_ranked[0]["score"] > top["score"]:
                        top = alt_ranked[0]
                        local["query"] = original
                except Exception:
                    pass
            if top["score"] < low_threshold:
                low_score += 1
                low_items.append({"id": media["id"], "title": media["title"], "score": top["score"]})
                if report:
                    report(done=done, message=f"{done}/{total} {media['title'][:16]} 低分 {top['score']:.0f} 跳过")
                continue
            detail = provider.detail(top["external_id"], media.get("media_type"))
            detail = vp.enrich_imdb(detail, settings)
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
        "organized": organized,
        "organize_existing": organize_only,
        "organize_deferred": organize_deferred,
        "organize_failed": organize_failed[:50],
    }
    message = f"完成 {done}/{total}：成功 {scraped}，低分跳过 {low_score}，失败 {failed}"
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
