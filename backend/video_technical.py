"""技术字段补齐。

背景：扫描时若本机没有 ffprobe，分辨率/编码只能按文件名猜，HDR、帧率、码率、
音频编码、位深基本为空。本模块用 ffprobe 重扫「库里已有」的文件，只回填技术列，
不动标题、刮削状态、命名信息，也不新增/删除条目。

两个入口：
- coverage()  统计各技术字段的覆盖率，供前端显示进度。
- backfill()  后台任务：逐个文件探测并更新，进度写 tasks 表。
"""
from pathlib import Path

from db import connect, get_settings, now
from video_scanner import find_ffprobe, probe_video, remote_fs_type

# 只回填这些列；与 movie_files / tv_episodes 共有
TECH_FIELDS = (
    "resolution", "codec", "hdr", "frame_rate", "bitrate",
    "audio_codec", "audio_channels", "bit_depth", "stream_subtitle_count",
    "duration",
)
# 前端展示用：字段 -> 中文名
FIELD_LABELS = {
    "resolution": "分辨率",
    "codec": "视频编码",
    "hdr": "HDR",
    "frame_rate": "帧率",
    "bitrate": "码率",
    "audio_codec": "音频编码",
    "audio_channels": "声道数",
    "bit_depth": "位深",
    "stream_subtitle_count": "内置字幕",
    "duration": "时长",
}
_TABLES = ("movie_files", "tv_episodes")


def _filled_expr(field):
    return f"SUM(CASE WHEN coalesce({field},0)>0 THEN 1 ELSE 0 END)" if field in ("bitrate", "bit_depth", "stream_subtitle_count", "duration") \
        else f"SUM(CASE WHEN coalesce({field},'')<>'' THEN 1 ELSE 0 END)"


def coverage():
    """各技术字段的覆盖情况 + ffprobe 可用性。"""
    exe = find_ffprobe()
    per_table = {}
    totals = {f: 0 for f in TECH_FIELDS}
    total_files = 0
    with connect() as conn:
        for table in _TABLES:
            cols = ", ".join(f"{_filled_expr(f)} AS {f}" for f in TECH_FIELDS)
            row = conn.execute(f"SELECT COUNT(*) AS total, {cols} FROM {table}").fetchone()
            item = {"total": row["total"] or 0}
            for f in TECH_FIELDS:
                item[f] = row[f] or 0
                totals[f] += row[f] or 0
            total_files += item["total"]
            per_table[table] = item
    fields = []
    for f in TECH_FIELDS:
        filled = totals[f]
        fields.append({
            "key": f,
            "label": FIELD_LABELS[f],
            "filled": filled,
            "missing": total_files - filled,
            "percent": round(filled * 100 / total_files, 1) if total_files else 0,
        })
    # 「完整」= 除 HDR 外的 7 个技术字段全部有值。
    # HDR 不计入：SDR 片源本来就没有 HDR 标记，计入会让完整度恒为个位数（实测 1.3%）。
    REQUIRED_FIELDS = tuple(f for f in TECH_FIELDS if f != "hdr")
    complete = 0
    with connect() as conn:
        for table in _TABLES:
            cond = " AND ".join(
                ["coalesce(bitrate,0)>0", "coalesce(bit_depth,0)>0"] +
                [f"coalesce({f},'')<>''" for f in REQUIRED_FIELDS if f not in ("bitrate", "bit_depth")]
            )
            complete += conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {cond}").fetchone()[0]
    return {
        "ffprobe": {
            "available": bool(exe),
            "path": exe or "",
            "version": _probe_version(exe) if exe else "",
        },
        "total_files": total_files,
        "complete_files": complete,
        "complete_percent": round(complete * 100 / total_files, 1) if total_files else 0,
        "fields": fields,
        "tables": per_table,
    }


def _probe_version(exe):
    import subprocess
    try:
        out = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=10)
        first = (out.stdout or "").splitlines()[0] if out.stdout else ""
        return first.replace("ffprobe version ", "").split(" Copyright")[0].strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _remote_prefixes():
    """缓存各数据源根的远端属性，避免对每个文件单独 stat 挂载点。"""
    roots = []
    with connect() as conn:
        for row in conn.execute("SELECT path FROM sources"):
            roots.append(str(row["path"]))
    return [(r, bool(remote_fs_type(r))) for r in roots]


def _is_remote(path, prefixes):
    for root, is_remote in prefixes:
        if path.startswith(root):
            return is_remote
    return False


def backfill(report=None, cancelled=None, limit=0):
    """用 ffprobe 回填技术字段（配合 tasks.manager.run 使用）。

    report(**kwargs) 汇报进度；cancelled() 返回 True 时提前结束。
    远端源默认跳过（同扫描逻辑），除非设置里 probe_remote=1。
    """
    executable = find_ffprobe()
    if not executable:
        msg = "未找到 ffprobe：请安装 ffmpeg，或把 ffprobe 放到 ~/.emby-media-manager/bin/ffprobe"
        if report:
            report(status="failed", message=msg)
        return {"message": msg, "result": {"ok": False, "error": msg}, "done": 0}

    settings = get_settings()
    probe_remote = str(settings.get("probe_remote") or "0") == "1"
    prefixes = _remote_prefixes()

    # 只挑技术字段尚缺的行：探测一个 4K 文件动辄数秒，全库重探要好几小时，
    # 而已有完整技术信息的文件没有任何收益。stream_info 为空说明还没探过音轨/
    # 字幕轨明细，同样需要补。
    missing_where = ("coalesce(resolution,'')='' OR coalesce(codec,'')='' "
                     "OR coalesce(bitrate,0)=0 OR coalesce(duration,0)=0 OR coalesce(stream_info,'')=''")
    rows = []
    with connect() as conn:
        for table in _TABLES:
            for row in conn.execute(
                f"SELECT id, path FROM {table} WHERE {missing_where} ORDER BY id"
            ):
                rows.append((table, row["id"], row["path"]))
    if limit > 0:
        rows = rows[:limit]

    total = len(rows)
    if report:
        report(total=total, done=0, message=f"共 {total} 个文件待探测")

    done = updated = skipped_remote = missing = failed = 0
    for table, row_id, path in rows:
        if cancelled and cancelled():
            break
        done += 1
        if not _remote_allowed(path, prefixes, probe_remote):
            skipped_remote += 1
        elif not Path(path).exists():
            missing += 1
        else:
            probe = probe_video(path)
            values = {k: probe[k] for k in TECH_FIELDS if probe.get(k)} if probe else {}
            if probe:
                # 音轨/字幕轨明细：探测成功即落库（无轨道时写 "{}" 作已探测标记）
                values["stream_info"] = probe.get("stream_info") or "{}"
            if values:
                sets = ", ".join(f"{k}=?" for k in values)
                with connect() as conn:
                    conn.execute(
                        f"UPDATE {table} SET {sets}, updated_at=? WHERE id=?",
                        (*values.values(), now(), row_id),
                    )
                updated += 1
            else:
                failed += 1
        if report and (done % 20 == 0 or done == total):
            report(done=done, message=f"已探测 {done}/{total}，回填 {updated}")

    msg = (f"回填 {updated}/{total} 个文件"
           f"（跳过远端 {skipped_remote}、文件缺失 {missing}、探测失败 {failed}）")
    return {
        "message": msg,
        "done": done,
        "result": {
            "ok": True, "total": total, "updated": updated,
            "skipped_remote": skipped_remote, "missing": missing, "failed": failed,
        },
    }


def _remote_allowed(path, prefixes, probe_remote):
    if probe_remote:
        return True
    return not _is_remote(path, prefixes)
