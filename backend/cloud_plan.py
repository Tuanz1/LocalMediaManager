"""todo1-B · 云端整理方案的纯数据核心（不发起任何网络/云端操作）。

应用内的命名检查（``video_naming.check_media``）给出 current -> target 的改名计划，
但网盘挂载目录改名会报 Input/output error。这里只把「移动/改名」步骤导出成一份
与 Agent / 夸克 Skill 约定好的 JSON 方案；删除类步骤一律不导出，实际执行仍由
用户在 WorkBuddy 里确认。本模块不读写数据库、不调 HTTP，便于独立测试。
"""
from datetime import datetime
import os
import posixpath

SCHEMA_VERSION = "emmm-cloud-organize/v1"

# 只导出「有源、有目标」的改名/移动；junk / empty_dir 是删除，dedup 是本地同内容清理。
EXPORTABLE_KINDS = {"folder", "new_folder", "season", "file", "move", "sidecar", "stray"}
SKIP_REASON_DELETE = "删除类操作不导出，需人工在网盘端确认"
SKIP_REASON_OUTSIDE = "路径位于数据源之外，已跳过以防误操作"
SKIP_REASON_INVALID = "缺少有效的 from / to 路径"
MAX_OPERATIONS = 500


def _relative(path, source_root):
    """统一成正斜杠相对路径；无 source_root 时保留原值。"""
    raw = str(path or "").strip()
    if not raw:
        return ""
    root = str(source_root or "").strip()
    if root:
        try:
            raw = os.path.relpath(raw, root)
        except ValueError:
            pass  # 跨平台盘符不一致时保留原路径，由 warnings 提示
    return posixpath.normpath(raw.replace("\\", "/"))


def _outside(rel_path):
    return rel_path == ".." or rel_path.startswith("../") or posixpath.isabs(rel_path)


def build_agent_plan(items, source_root="", title="", max_operations=MAX_OPERATIONS):
    """把命名检查项转成 Agent 可执行的方案 JSON（纯函数）。"""
    operations, excluded, warnings = [], [], []
    for item in items or []:
        item = item or {}
        kind = str(item.get("kind") or "")
        current = _relative(item.get("current"), source_root)
        target = _relative(item.get("target"), source_root)
        if kind not in EXPORTABLE_KINDS:
            excluded.append({"kind": kind, "from": current, "to": target, "reason": SKIP_REASON_DELETE})
            continue
        if not current or not target or current == target:
            excluded.append({"kind": kind, "from": current, "to": target, "reason": SKIP_REASON_INVALID})
            continue
        if _outside(current) or _outside(target):
            excluded.append({"kind": kind, "from": current, "to": target, "reason": SKIP_REASON_OUTSIDE})
            warnings.append(f"跳过 {kind}: {current} -> {target}（位于数据源之外）")
            continue
        if len(operations) >= max_operations:
            warnings.append(f"本次最多导出 {max_operations} 步，其余步骤请分批执行")
            break
        operations.append({
            "seq": len(operations) + 1,
            "action": "move",
            "kind": kind,
            "label": item.get("label") or "",
            "from": current,
            "to": target,
            "reason": item.get("reason") or "",
        })

    return {
        "version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "title": title or "",
        "source_root": str(source_root or ""),
        "instruction": (
            "按 operations 顺序在网盘端执行移动/改名，保留原文件；"
            "不要执行任何删除操作，也不要处理 excluded 中的步骤。"
        ),
        "operations": operations,
        "excluded": excluded,
        "warnings": warnings,
        "counts": {"exported": len(operations), "excluded": len(excluded)},
    }
