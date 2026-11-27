"""Auto-scrape every unscraped video title (design §7.2, §3.4)."""
from db import connect, get_settings, row_to_dict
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

    where = "WHERE mt.media_type IN ('movie','tv') AND mt.scraped=0"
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
        report(total=total, message=f"待刮削 {total} 条")
    if total == 0:
        return {"done": 0, "message": "没有未刮削的影视条目", "results": {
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

    for media in rows:
        if cancelled and cancelled():
            break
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
            if report:
                report(done=done, message=f"{done}/{total} {media['title'][:16]} ✓ {top['score']:.0f}分")
        except Exception as exc:
            failed += 1
            failed_items.append({"id": media["id"], "title": media["title"], "reason": str(exc)[:80]})
            if report:
                report(done=done, message=f"{done}/{total} {media['title'][:16]} 失败")

    results = {
        "scraped": scraped, "low_score": low_score, "failed": failed,
        "total": total, "provider": provider.name,
        "low_items": low_items[:50], "failed_items": failed_items[:50],
    }
    return {
        "done": done,
        "message": f"完成 {done}/{total}：成功 {scraped}，低分跳过 {low_score}，失败 {failed}",
        "results": results,
    }
