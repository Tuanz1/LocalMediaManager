"""刮削写入统一坐标系：TMDB (季, 集) → 本地 (季, 集)。

背景
----
同一个节目，TMDB 与本地文件的季集编号经常不是一一对应的：

* 本地压成单季并整季绝对编号（``episode_order='absolute'``，海贼王类）；
* TMDB 本身用全剧绝对编号（S23E1178），本地却按官方季内编号（S23E23）；
* TMDB 只有一季且集号全局连续（香格里拉边境 S1E01–E51），本地被资源方
  按播出间隔拆成 Season 01(E01–25) + Season 02(E26–50)——第二季首集不是 1，
  是「续季」，季归属应以刮削到的 TMDB 季数为准，不能只看文件夹叫 Season 02。

把这套换算集中在这里，供 video_write / video_artwork / nfo 三处写入共用，
避免各自硬编码偏移导致「标题写不进 S02E26」这类问题。
"""
from __future__ import annotations

import json
import re
from datetime import date
from difflib import SequenceMatcher


_PUNCT = re.compile(r"[\s\-_.、·:：()\[\]{}'\"!?！？，,]+")


def _norm_title(text):
    return _PUNCT.sub("", str(text or "")).lower()


def _date_value(value):
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def episode_evidence(tmdb_ep, local_row):
    """给一条 TMDB 分集 ↔ 本地分集打分，返回 (confidence, evidence dict)。

    证据强度：集标题 > 播出日期 > 时长 > 集号一致。全部缺失时分数很低，
    调用方应把低置信度条目展示给用户确认，而不是默默写错元数据。
    """
    tmdb_ep = tmdb_ep or {}
    local_row = local_row or {}
    if isinstance(local_row, (tuple, list)):
        local_row = {"season_number": local_row[0], "episode_number": local_row[1]}

    a, b = _norm_title(tmdb_ep.get("name")), _norm_title(
        local_row.get("title") or local_row.get("filename_title")
    )
    title_score = SequenceMatcher(None, a, b).ratio() if a and b else 0.0

    da, db = _date_value(tmdb_ep.get("air_date")), _date_value(local_row.get("air_date"))
    date_score = 0.0
    if da and db:
        date_score = 1.0 if da == db else max(0.0, 1.0 - abs((da - db).days) / 30.0)

    ta = int(tmdb_ep.get("runtime") or 0)
    tb = int(local_row.get("runtime") or local_row.get("duration") or 0)
    runtime_score = 0.0
    if ta and tb:
        diff = abs(ta - tb)
        runtime_score = 1.0 if diff <= 3 else max(0.0, 1.0 - (diff - 3) / 27.0)

    number_score = 1.0 if (
        tmdb_ep.get("episode_number") and
        int(tmdb_ep["episode_number"]) == int(local_row.get("episode_number") or 0)
    ) else 0.0

    confidence = (
        0.45 * title_score + 0.25 * date_score +
        0.20 * runtime_score + 0.10 * number_score
    )
    evidence = {
        "title_similarity": round(title_score, 2),
        "date_match": round(date_score, 2),
        "runtime_match": round(runtime_score, 2),
        "episode_number": round(number_score, 2),
    }
    return round(confidence, 2), evidence


def _overrides(conn, media_id):
    if not conn or not media_id:
        return {}
    try:
        rows = conn.execute(
            "SELECT tmdb_season,tmdb_episode,local_season,local_episode,status,confidence,evidence "
            "FROM episode_mapping_overrides WHERE media_id=?", (media_id,)
        ).fetchall()
    except Exception:
        return {}
    result = {}
    for r in rows:
        result[(int(r["tmdb_season"]), int(r["tmdb_episode"]))] = {
            "local": (int(r["local_season"]), int(r["local_episode"]))
            if r["local_season"] and r["local_episode"] else None,
            "status": r["status"],
            "confidence": r["confidence"],
            "evidence": r["evidence"],
        }
    return result


def build_mapping(detail, local_episodes, episode_order="", media_id=None, conn=None):
    """带人工确认的映射：算法结果先生成，再套用持久化确认/否决。"""
    mapping = local_key_map(detail, local_episodes, episode_order)
    overrides = _overrides(conn, media_id)
    local_pairs = set(_local_index(local_episodes))
    for key, item in overrides.items():
        if item["status"] == "rejected":
            mapping.pop(key, None)
        elif item["status"] == "confirmed" and item["local"] in local_pairs:
            mapping[key] = item["local"]
    return mapping


def mapping_report(detail, local_episodes, episode_order="", media_id=None, conn=None):
    """列出每个 TMDB 分集的匹配目标、置信度、证据与人工状态，供界面确认。"""
    rows = {}
    for row in local_episodes or []:
        if isinstance(row, dict):
            key = (int(row.get("season_number") or 0), int(row.get("episode_number") or 0))
            rows[key] = row
    mapping = build_mapping(detail, local_episodes, episode_order, media_id, conn)
    overrides = _overrides(conn, media_id)
    report = []
    for season in _positive_seasons(detail):
        sn = int(season["season_number"])
        for tmdb_ep in season.get("episodes") or []:
            en = int(tmdb_ep.get("episode_number") or 0)
            if not en:
                continue
            key = (sn, en)
            local = mapping.get(key)
            confidence, evidence = episode_evidence(tmdb_ep, rows.get(local) if local else None)
            override = overrides.get(key, {})
            report.append({
                "tmdb_season": sn,
                "tmdb_episode": en,
                "tmdb_title": tmdb_ep.get("name") or "",
                "tmdb_air_date": tmdb_ep.get("air_date") or "",
                "tmdb_runtime": int(tmdb_ep.get("runtime") or 0),
                "local_season": local[0] if local else None,
                "local_episode": local[1] if local else None,
                "local_title": (rows.get(local) or {}).get("title", "") if local else "",
                "confidence": override.get("confidence") or confidence,
                "evidence": override.get("evidence") or json.dumps(evidence, ensure_ascii=False),
                "status": override.get("status") or "auto",
            })
    return report


def absolute_offsets(detail):
    """``episode_order='absolute'`` 时每个 TMDB 季的绝对集号偏移。

    兼容两种情况：TMDB 每季从 E01 重编号（偏移累计），以及 TMDB 自身已用
    全剧绝对编号（偏移为 0，否则会二次累加）。
    """
    seasons = sorted(
        (s for s in (detail or {}).get("seasons") or []
         if int(s.get("season_number") or 0) > 0),
        key=lambda s: int(s["season_number"]),
    )
    already_absolute = False
    for season in seasons:
        numbers = [int(e.get("episode_number") or 0)
                   for e in (season.get("episodes") or [])]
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


def _local_index(local_episodes):
    """归一化本地分集到 [(季, 集)]，兼容 dict 行与二元组。"""
    rows = []
    for r in local_episodes or []:
        if isinstance(r, dict):
            s = int(r.get("season_number") or 0)
            e = int(r.get("episode_number") or 0)
        else:
            s, e = int(r[0] or 0), int(r[1] or 0)
        if s > 0 and e > 0:
            rows.append((s, e))
    return rows


def _positive_seasons(detail):
    return sorted(
        (s for s in (detail or {}).get("seasons") or []
         if int(s.get("season_number") or 0) > 0),
        key=lambda s: int(s["season_number"]),
    )


def restarted_local_index(local_episodes):
    """本地多季且每季都从 E01 重新编号时，返回 ``{全局集号: (季, 集)}``。

    资源方常把一部只有一季的长篇拆成 ``Season 01``(E01-E28) +
    ``Season 02``(E01-E10)，而 TMDB 上却是单季 E01-E38。此时既不是
    ``global_continuous``（续季没有接着编号），也不是「本地压单季绝对编号」，
    旧逻辑会把 S02 的十集全判成 local_only、TMDB E29-E38 全判成缺集。

    判定条件刻意保守：至少两季；每季集号必须从 1 开始且连续不缺号；
    不同季的集号重叠是这种布局的正常特征，因此不去重。
    返回 None 表示不属于该场景。
    """
    by_season = {}
    for s, e in _local_index(local_episodes):
        by_season.setdefault(s, set()).add(e)
    if len(by_season) < 2:
        return None
    by_global, running = {}, 1
    for s in sorted(by_season):
        eps = sorted(by_season[s])
        if eps[0] != 1 or eps != list(range(1, max(eps) + 1)):
            return None
        for e in eps:
            by_global[running] = (s, e)
            running += 1
    return by_global


def _season_starts(seasons):
    """每个 TMDB 季的首个绝对集号（按该季最大集号累计）。"""
    starts, running = {}, 1
    for s in seasons:
        starts[s["season"]] = running
        nums = s["episodes"]
        count = max(nums) if nums else int(s.get("episode_count") or 0)
        running += count
    return starts


def local_key_map(detail, local_episodes, episode_order=""):
    """构造 ``(tmdb季, tmdb集) -> (本地季, 本地集)`` 映射。

    只在本地确实存在对应集时才给出映射；没有对应集时不放入结果，调用方
    按「没找到本地行」处理即可（保持原有跳过行为，不写元数据/剧照/NFO）。

    :param detail: provider.detail 返回的详情字典
    :param local_episodes: 本地分集，元素为 dict(season_number, episode_number)
                           或 (season, episode) 二元组
    :param episode_order: media_titles.episode_order，'absolute' 表示本地压单季
    """
    local_rows = _local_index(local_episodes)
    if not local_rows:
        return {}
    local_pairs = set(local_rows)
    local_seasons = {s for s, _ in local_rows}

    by_ep = {}
    for s, e in local_rows:
        by_ep.setdefault(e, []).append((s, e))
    # 本地「全局连续集号」：多季、每集号唯一，且各季集号区间首尾相接从 1 排起
    # （S01=1..25、S02=26..50）。这是「一季被拆成多个 Season NN 目录」的特征。
    # 正常多季各自从 E01 起（S01=1..5、S02=1..5）不能算，否则 TMDB 绝对编号
    # 会被错误地按全局集号换算。
    global_continuous = len(local_seasons) > 1 and len(local_pairs) == len(local_rows)
    if global_continuous:
        intervals = {}
        for s, e in local_rows:
            lo, hi = intervals.get(s, (e, e))
            intervals[s] = (min(lo, e), max(hi, e))
        counts = {s: 0 for s in local_seasons}
        for s, _ in local_rows:
            counts[s] += 1
        expected = 1
        for season_no, (lo, hi) in sorted(intervals.items(), key=lambda kv: kv[1][0]):
            if lo != expected or hi - lo + 1 != counts[season_no]:
                global_continuous = False
                break
            expected = hi + 1

    tmdb_seasons = []
    for s in _positive_seasons(detail):
        nums = [int(e.get("episode_number") or 0)
                for e in (s.get("episodes") or [])]
        nums = [n for n in nums if n]
        tmdb_seasons.append({
            "season": int(s["season_number"]),
            "episodes": nums,
            "episode_count": s.get("episode_count") or 0,
        })
    if not tmdb_seasons:
        return {}
    # TMDB 自身是否用全剧绝对编号（海贼王 S02 从 E62 开始）
    tmdb_absolute = any(
        s["season"] > 1 and s["episodes"] and min(s["episodes"]) > 1
        for s in tmdb_seasons
    )
    absolute = str(episode_order or "").lower() == "absolute"
    offsets = absolute_offsets(detail) if absolute else {}
    starts = _season_starts(tmdb_seasons)

    # TMDB 只有一季、本地拆成多个 Season NN 且每季都从 E01 重编号（芙莉莲式）。
    # 先把本地各季按季号顺序串成全局集号，再按 TMDB 季内集号直接取。
    restarted = None
    if len(tmdb_seasons) == 1 and not absolute and not global_continuous:
        restarted = restarted_local_index(local_rows)
        max_remote = max(tmdb_seasons[0]["episodes"] or [0])
        if not restarted or max_remote < len(restarted):
            restarted = None

    mapping = {}
    for s in tmdb_seasons:
        sn = s["season"]
        for en in s["episodes"]:
            target = None
            if absolute:
                # 本地压成单季绝对编号：沿用既有偏移换算。
                if sn in offsets:
                    target = (1, offsets[sn] + en)
            elif restarted:
                # 本地每季从 E01 重编号：按季顺序拼成单季的全局集号。
                target = restarted.get(en)
            elif global_continuous:
                # 本地按全局集号拆季：先把 TMDB 季内集号折成全局集号，
                # 再按集号找本地行（续季的季归属由此自动落在 Season 02）。
                abs_no = en if tmdb_absolute else starts[sn] + en - 1
                matches = by_ep.get(abs_no) or []
                if len(matches) == 1:
                    target = matches[0]
                elif (sn, en) in local_pairs:
                    target = (sn, en)
            elif tmdb_absolute:
                if not any(x > 1 for x in local_seasons):
                    target = (1, en)
                else:
                    # TMDB 绝对编号 → 本地季内编号（按 TMDB 季起点折回）
                    for start_sn, start in sorted(
                            starts.items(), key=lambda kv: kv[1], reverse=True):
                        if en >= start:
                            target = (start_sn, en - start + 1)
                            break
                    if target not in local_pairs:
                        target = None
            else:
                if (sn, en) in local_pairs:
                    target = (sn, en)
            if target is not None and target in local_pairs:
                mapping[(sn, en)] = target
    return mapping
