"""P2-1 · 全库缺集总览。

复用 ``video_scrape.tv_compare`` 的单剧集比较逻辑，串行调度上限 3 个并发，
把最近一次结果落到 ``episode_audit`` 表。网络失败时保留上次成功快照，只更新
error 字段，避免离线打开弹窗时把历史结果清空。
"""
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import video_scrape
from db import connect, get_settings, row_to_dict

MAX_WORKERS = 3
PROVIDER = "tmdb"


def _now():
    return datetime.now().isoformat(timespec="seconds")


def summarize(compare, title=None):
    """把 tv_compare 的详细结果压成一行审计记录（纯函数，便于测试）。"""
    rows = (compare or {}).get("rows") or []
    stats = (compare or {}).get("stats") or {}
    title = title or {}
    missing = []
    for row in rows:
        if not row.get("remote_only"):
            continue
        try:
            season_no = int(row.get("season") or 0)
        except (TypeError, ValueError):
            season_no = 0
        if season_no <= 0:  # 第 0 季特典不算缺集（双保险）
            continue
        # TMDB 偶发把 DVD 附赠/未播出的占位条目挂进正片季（无播出日期），
        # 不能算缺集；仅对 tmdb 源启用该过滤，其他源 air_date 可能整体缺失。
        if (compare or {}).get("provider") == "tmdb" and not (row.get("air_date") or "").strip():
            continue
        missing.append({
            "season": int(row.get("season") or 0),
            "episode": int(row.get("episode") or 0),
            "title": row.get("remote_title") or row.get("title") or "",
            "air_date": row.get("air_date") or "",
        })
    missing.sort(key=lambda x: (x["season"], x["episode"]))
    return {
        "title": title.get("title") or (compare or {}).get("show_title") or "",
        "year": str(title.get("year") or ""),
        "tmdb_id": str(title.get("tmdb_id") or (compare or {}).get("external_id") or ""),
        "provider": (compare or {}).get("provider") or PROVIDER,
        "remote_total": int(stats.get("remote") or 0),
        "local_total": int(stats.get("local") or 0),
        "matched": int(stats.get("matched") or 0),
        "local_only": int(stats.get("local_only") or 0),
        "missing_count": len(missing),
        "missing_json": json.dumps(missing, ensure_ascii=False),
        "error": "",
        "checked_at": _now(),
    }


def latest():
    """读取最近一次审计快照；缺集多的排前面。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM episode_audit ORDER BY missing_count DESC, title COLLATE NOCASE"
        ).fetchall()
    items = []
    for row in rows:
        item = row_to_dict(row)
        item["missing"] = json.loads(item.pop("missing_json", "") or "[]")
        items.append(item)
    return {
        "items": items,
        "shows": len(items),
        "missing_total": sum(int(i.get("missing_count") or 0) for i in items),
        "checked_at": max([i.get("checked_at") or "" for i in items] or [""]),
    }


def _compare_one(show):
    try:
        compare = video_scrape.tv_compare(show["id"], PROVIDER, "")
        return summarize(compare, show), ""
    except Exception as exc:  # 单条失败不影响整库
        return None, str(exc)[:200]


def audit_tv_episodes(report=None, cancelled=None):
    """后台任务入口：返回给 TaskManager 的 result 字典。"""
    settings = get_settings()
    if not (settings.get("tmdb_api_key") or "").strip():
        return {
            "done": 0,
            "message": "未配置 TMDB API Key，缺集检测未执行（保留上次结果）",
            "results": {"blocked": True},
        }

    with connect() as conn:
        shows = [row_to_dict(r) for r in conn.execute(
            "SELECT id, title, year, tmdb_id FROM media_titles "
            "WHERE media_type='tv' ORDER BY id"
        ).fetchall()]
    targets = [s for s in shows if (s.get("tmdb_id") or "").strip()]
    skipped = len(shows) - len(targets)
    total = len(targets)
    if report:
        report(total=total, message=f"待检测 {total} 部剧集" + (f"（{skipped} 部无 TMDB ID 跳过）" if skipped else ""))
    if not total:
        return {"done": 0, "message": "没有可检测的剧集", "results": {"total": 0}}

    done = failed = 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(_compare_one, s): s for s in targets}
        for future in as_completed(futures):
            if cancelled and cancelled():
                for pending in futures:
                    if not pending.done():
                        pending.cancel()
                break
            show = futures[future]
            try:
                summary, error = future.result()
            except Exception as exc:
                summary, error = None, str(exc)[:200]
            with connect() as conn:
                if summary:
                    conn.execute(
                        "INSERT INTO episode_audit "
                        "(title_id, title, year, tmdb_id, provider, remote_total, local_total, "
                        " matched, local_only, missing_count, missing_json, error, checked_at) "
                        "VALUES (:title_id, :title, :year, :tmdb_id, :provider, :remote_total, "
                        ":local_total, :matched, :local_only, :missing_count, :missing_json, "
                        ":error, :checked_at) "
                        "ON CONFLICT(title_id) DO UPDATE SET "
                        "title=excluded.title, year=excluded.year, tmdb_id=excluded.tmdb_id, "
                        "provider=excluded.provider, remote_total=excluded.remote_total, "
                        "local_total=excluded.local_total, matched=excluded.matched, "
                        "local_only=excluded.local_only, missing_count=excluded.missing_count, "
                        "missing_json=excluded.missing_json, error='', checked_at=excluded.checked_at",
                        {"title_id": show["id"], **summary},
                    )
                else:
                    failed += 1
                    # 失败不覆盖上次成功快照，只记错误；旧库没有记录时补一条空壳。
                    conn.execute(
                        "INSERT INTO episode_audit (title_id, title, year, tmdb_id, error) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(title_id) DO UPDATE SET error=excluded.error",
                        (show["id"], show.get("title") or "", str(show.get("year") or ""),
                         show.get("tmdb_id") or "", error),
                    )
            done += 1
            if report:
                note = f"缺集 {summary['missing_count']}" if summary else f"失败：{error[:24]}"
                report(done=done, message=f"{done}/{total} {show['title'][:14]} {note}")

    message = f"检测完成 {done}/{total}，失败 {failed}"
    if skipped:
        message += f"，跳过 {skipped} 部（无 TMDB ID）"
    return {"done": done, "message": message, "results": {"total": total, "failed": failed}}
